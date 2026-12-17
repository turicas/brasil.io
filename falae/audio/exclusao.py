from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from falae import robo
from falae.audio import armazenamento
from falae.fila import FalhaDeFila, capacidade
from falae.models import Audio, EventoTelegram, Participante
from project.utils.errors import report_error

from .bloqueio import transferencia

LOTE = 50
MAX_TENTATIVAS = 8
ABANDONO = timedelta(minutes=30)


def _pendentes(agora):
    resultado = EventoTelegram.Resultado
    retomavel = Q(
        evento__resultado__in=(
            resultado.PENDENTE,
            resultado.FILA,
            resultado.PROCESSANDO,
            resultado.REPETIR,
            resultado.RECUPERAVEL,
        )
    ) & ~Q(evento__id_arquivo_cifrado="")
    return Audio.objects.filter(
        (Q(estado=Audio.Estado.RESERVADO, reservado_em__lt=agora - ABANDONO) & ~retomavel)
        | Q(
            estado=Audio.Estado.EXCLUSAO_PENDENTE,
            proxima_tentativa_exclusao_em__lte=agora,
            tentativas_exclusao__lt=MAX_TENTATIVAS,
        )
    )


def _enfileirar(pendentes):
    enviados = 0
    try:
        fila = robo.fila("falae")
        limite, cheia = capacidade("falae", fila.count, LOTE, pendentes)
        for codigo in pendentes.order_by("pk").values_list("pk", flat=True)[:limite]:
            fila.enqueue(remover, codigo, result_ttl=0)
            enviados += 1
    except Exception as erro:
        raise FalhaDeFila(enviados) from erro
    if cheia:
        raise FalhaDeFila(enviados)
    return enviados


def _agendar_exclusoes(participante_id: int):
    try:
        _enfileirar(_pendentes(timezone.now()).filter(participante_id=participante_id))
    except FalhaDeFila as erro:
        report_error("Falaê: falha ao enfileirar exclusões.", {"enfileiradas": erro.enfileiradas}, "error")


def recuperar() -> int:
    """Reenvia exclusões devidas e encaminha reservas antigas para reconciliação."""
    agora = timezone.now()
    esgotadas = Audio.objects.filter(
        estado=Audio.Estado.EXCLUSAO_PENDENTE,
        tentativas_exclusao__gte=MAX_TENTATIVAS,
        proxima_tentativa_exclusao_em__lte=agora,
    )
    for codigo, evento_id in esgotadas.order_by("pk").values_list("pk", "evento_id")[:LOTE]:
        with transferencia(evento_id) as adquirido:
            if adquirido and esgotadas.filter(pk=codigo).update(proxima_tentativa_exclusao_em=None):
                report_error("Falaê: última remoção interrompida.", {"audio_id": codigo}, "error")
    return _enfileirar(_pendentes(agora))


def _marcar(gravacoes):
    agora = timezone.now()
    return gravacoes.update(
        estado=Audio.Estado.EXCLUSAO_PENDENTE, exclusao_solicitada_em=agora, proxima_tentativa_exclusao_em=agora
    )


@transaction.atomic
def solicitar(participante: Participante, pk: int | None = None, *, reservas: bool = False) -> int:
    """Revoga o acesso no banco antes de agendar a remoção física."""
    Participante.objects.select_for_update().get(pk=participante.pk)
    estados = [Audio.Estado.DISPONIVEL]
    if reservas:
        estados.append(Audio.Estado.RESERVADO)
    gravacoes = Audio.objects.filter(participante=participante, estado__in=estados)
    if pk is not None:
        gravacoes = gravacoes.filter(pk=pk)
    if reservas:
        EventoTelegram.objects.filter(
            pk__in=gravacoes.values("evento_id"), resultado=EventoTelegram.Resultado.RECUPERAVEL
        ).update(resultado=EventoTelegram.Resultado.SUPRIMIDO, id_arquivo_cifrado="", proxima_tentativa_em=None)
    quantidade = _marcar(gravacoes)
    if quantidade:
        transaction.on_commit(lambda: _agendar_exclusoes(participante.pk))
    return quantidade


def excluir_tudo(participante: Participante) -> int:
    """Inclui transferências em curso no pedido integral, depois de suspensa a coleta."""
    return solicitar(participante, reservas=True)


def _sem_arquivos(valor):
    if isinstance(valor, dict):
        return {
            chave: _sem_arquivos(item)
            for chave, item in valor.items()
            if chave not in {"file_id", "file_path", "file_unique_id"}
        }
    if isinstance(valor, list):
        return [_sem_arquivos(item) for item in valor]
    return valor


@transaction.atomic
def _concluir(gravacao, pendente):
    # Também cobre citações e edições que tenham precedido a limpeza na entrada.
    relacionados = EventoTelegram.objects.filter(
        id_conversa_telegram=gravacao.evento.id_conversa_telegram, dados__regex=r'"file_(id|path|unique_id)"\s*:'
    )
    for evento in relacionados.select_for_update().only("dados").order_by("pk").iterator():
        EventoTelegram.objects.filter(pk=evento.pk).update(dados=_sem_arquivos(evento.dados))
    pendente.update(
        estado=Audio.Estado.EXCLUIDO,
        chave_arquivo="",
        excluido_em=timezone.now(),
        proxima_tentativa_exclusao_em=None,
        tentativas_exclusao=gravacao.tentativas_exclusao,
    )


def remover(codigo: int) -> None:
    evento_id = Audio.objects.filter(pk=codigo).values_list("evento_id", flat=True).first()
    if evento_id is None:
        return
    with transferencia(evento_id) as adquirido:
        if not adquirido:
            return
        gravacao = _pendentes(timezone.now()).filter(pk=codigo).first()
        if not gravacao:
            return
        if gravacao.estado == Audio.Estado.RESERVADO:
            _marcar(Audio.objects.filter(pk=codigo, estado=Audio.Estado.RESERVADO))
        pendente = Audio.objects.filter(pk=codigo, estado=Audio.Estado.EXCLUSAO_PENDENTE)
        # Contar antes do I/O: o processo pode morrer sem executar o tratamento de erro.
        tentativas = gravacao.tentativas_exclusao + 1
        pendente.update(tentativas_exclusao=tentativas, proxima_tentativa_exclusao_em=timezone.now() + ABANDONO)
        try:
            armazenamento.remover(gravacao.chave_arquivo)
            _concluir(gravacao, pendente)
        except Exception as erro:
            if tentativas >= MAX_TENTATIVAS:
                pendente.update(proxima_tentativa_exclusao_em=None)
                report_error(
                    "Falaê: falha ao remover a gravação.",
                    {"audio_id": codigo, **armazenamento.diagnostico_s3(erro)},
                    "error",
                )
            else:
                espera = timedelta(seconds=min(3600, 60 * 2 ** (tentativas - 1)))
                pendente.update(proxima_tentativa_exclusao_em=timezone.now() + espera)
