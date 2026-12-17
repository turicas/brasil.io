from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.core.management.base import CommandError
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from falae import lembrete
from falae.acesso import GRUPO
from falae.audio.exclusao import excluir_tudo
from falae.models import (
    Audio,
    ConversaTelegram,
    EventoTelegram,
    Lembrete,
    Marco,
    Participante,
    PreferenciaLembrete,
    SolicitacaoVinculo,
    VinculoTelegram,
)
from falae.robo.bloqueio import reservar_expurgo
from falae.robo.resposta import suspender

Resultado = EventoTelegram.Resultado


@dataclass(frozen=True)
class Resumo:
    gravacoes: int
    arquivos: int
    eventos: int
    em_curso: int
    convite: bool
    participante: bool


def _travar(registros) -> None:
    """Trava só os registros selecionados. Uma disputa aborta antes de revogar o convite."""
    ids = registros.order_by("pk").select_for_update(of=("self",), nowait=True).values_list("pk", flat=True)
    list(ids)


def _travar_titular(pessoa: Participante | None, telegram: int | None) -> ConversaTelegram | None:
    """Após a conta e o participante, siga a ordem da vinculação: pedido, conversa e vínculo."""
    pedidos = SolicitacaoVinculo.objects.none()
    if pessoa:
        pedidos = SolicitacaoVinculo.objects.filter(participante=pessoa)
    if telegram is not None:
        if not reservar_expurgo(telegram):
            raise CommandError("Há uma entrega em andamento para este titular. Repita a simulação.")
        pedidos = pedidos | SolicitacaoVinculo.objects.filter(id_usuario_telegram=telegram)
    _travar(pedidos)
    conversa = None
    if telegram is not None:
        conversa = ConversaTelegram.objects.select_for_update(nowait=True).filter(id_usuario_telegram=telegram).first()
        _travar(VinculoTelegram.objects.filter(id_usuario_telegram=telegram))
    if pessoa:
        _travar(PreferenciaLembrete.objects.filter(participante=pessoa))
        _travar(pessoa.lembretes.all())
    return conversa


def _verificar_escopo(pessoa, telegram, eventos):
    if telegram is not None:
        divergente = Q(id_usuario_telegram=telegram) ^ Q(id_conversa_telegram=telegram)
        # Eventos arquivados podem vir de grupos, canais ou não ter uma conversa.
        privados = EventoTelegram.objects.exclude(
            direcao=EventoTelegram.Direcao.ENTRADA,
            resultado__in=[Resultado.SUPRIMIDO, Resultado.PREVIA],
            evento_origem__isnull=True,
            solicitacao_vinculo__isnull=True,
        )
        if privados.filter(divergente).exists() or any(
            modelo.objects.filter(divergente).exists()
            for modelo in (VinculoTelegram, ConversaTelegram, SolicitacaoVinculo)
        ):
            raise CommandError("Dados inconsistentes na conversa privada. Confira os IDs do Telegram.")
        if (
            SolicitacaoVinculo.objects.filter(id_usuario_telegram=telegram, concluida_em__isnull=False)
            .exclude(participante=pessoa)
            .exists()
        ):
            raise CommandError("Há outra solicitação concluída. Verifique a titularidade.")
    if EventoTelegram.objects.filter(evento_origem__in=eventos).exclude(id_usuario_telegram=telegram).exists():
        raise CommandError("Há respostas de outra conversa. Verifique a origem antes de excluir.")
    if Audio.objects.filter(evento__in=eventos).exclude(participante=pessoa).exists():
        raise CommandError("Há gravações de outra pessoa nessa conversa. Verifique a titularidade.")
    if pessoa and pessoa.audios.exclude(evento__in=eventos).exists():
        raise CommandError("Há gravações fora da conversa vinculada. Verifique a titularidade.")


def _interromper(usuario, pessoa, vinculo, conversa, tarefas):
    agora = timezone.now()
    if usuario:
        usuario.groups.remove(*usuario.groups.filter(name=GRUPO))
    if pessoa:
        SolicitacaoVinculo.objects.filter(participante=pessoa, invalidada_em=None, concluida_em=None).update(
            invalidada_em=agora, hmac_codigo="", token_cifrado=""
        )
        pessoa.lembretes.filter(estado__in=[Lembrete.Estado.RESERVADO, Lembrete.Estado.AGUARDANDO]).update(
            estado=Lembrete.Estado.ENCERRADO, proxima_tentativa_em=None
        )
        if vinculo:
            lembrete.pausar(vinculo)
        excluir_tudo(pessoa)
    tarefas.filter(resultado__in=[Resultado.PENDENTE, Resultado.FILA, Resultado.REPETIR, Resultado.RECUPERAVEL]).update(
        resultado=Resultado.SUPRIMIDO, proxima_tentativa_em=None, id_arquivo_cifrado="", conteudo_temporario_cifrado=""
    )
    if not conversa:
        return
    telegram = conversa.id_usuario_telegram
    conversa.expurgo_pendente = True
    suspender(conversa, agora)
    # Uma conta pode ter reservado o link de outra pessoa. Desfazer a reserva sem
    # apagar o histórico da conta que gerou o link ou permitir o reuso do código.
    SolicitacaoVinculo.objects.filter(id_usuario_telegram=telegram).exclude(participante=pessoa).update(
        id_usuario_telegram=None, id_conversa_telegram=None, invalidada_em=agora, hmac_codigo="", token_cifrado=""
    )


@transaction.atomic
def expurgar(tipo: str, identificador: int, *, confirmar: bool) -> Resumo:
    """Só apaga a cadeia de referências depois da confirmação física e do fim dos envios."""
    if confirmar:
        # A unicidade e as FKs também podem esperar por uma transação ainda não visível.
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '2s'")
    usuario = pessoa = vinculo = None
    if tipo == "usuario":
        contas = get_user_model().objects
        participantes = Participante.objects
        if confirmar:
            contas = contas.select_for_update(nowait=True)
            participantes = participantes.select_for_update(nowait=True)
        usuario = contas.filter(pk=identificador).first()
        if not usuario:
            raise CommandError("Conta do Brasil.IO não encontrada.")
        pessoa = participantes.filter(usuario=usuario).first()
        vinculo = VinculoTelegram.objects.filter(participante=pessoa).first() if pessoa else None
        telegram = vinculo.id_usuario_telegram if vinculo else None
    elif tipo == "telegram":
        telegram = identificador
    else:
        raise CommandError("Tipo de identificador inválido.")

    conversa = _travar_titular(pessoa, telegram) if confirmar else None
    if (
        tipo == "telegram"
        and VinculoTelegram.objects.filter(Q(id_usuario_telegram=telegram) | Q(id_conversa_telegram=telegram)).exists()
    ):
        raise CommandError("Telegram vinculado. Verifique a conta do Brasil.IO e use o modo usuario.")

    eventos = (
        EventoTelegram.objects.filter(id_usuario_telegram=telegram)
        if telegram is not None
        else EventoTelegram.objects.none()
    )
    gravacoes = pessoa.audios.all() if pessoa else Audio.objects.none()
    arquivos = gravacoes.exclude(estado=Audio.Estado.EXCLUIDO, chave_arquivo="", excluido_em__isnull=False)
    # O link pode ter sido aberto em outra conversa. Cancelar apenas o processamento
    # do pedido e o envio do código, sem incluir esse histórico no expurgo.
    tarefas = eventos
    if pessoa:
        tarefas = eventos | EventoTelegram.objects.filter(
            solicitacao_vinculo__participante=pessoa,
            tipo__in=[EventoTelegram.Tipo.CODIGO, EventoTelegram.Tipo.VINCULAR],
        )
    if confirmar:
        # Um executor pode passar de FILA a PROCESSANDO sem carregar a conversa.
        _travar(
            tarefas.filter(
                resultado__in=[
                    Resultado.PENDENTE,
                    Resultado.FILA,
                    Resultado.REPETIR,
                    Resultado.RECUPERAVEL,
                    Resultado.PROCESSANDO,
                    Resultado.ENVIANDO,
                ]
            )
        )
    _verificar_escopo(pessoa, telegram, eventos)
    em_curso = tarefas.filter(resultado__in=[Resultado.PROCESSANDO, Resultado.ENVIANDO]).count()
    if pessoa:
        em_curso += pessoa.lembretes.filter(estado=Lembrete.Estado.ENVIANDO).count()
    resumo = Resumo(
        gravacoes.count(),
        arquivos.count(),
        eventos.count(),
        em_curso,
        bool(usuario and usuario.groups.filter(name=GRUPO).exists()),
        pessoa is not None,
    )
    if not confirmar:
        return resumo
    if telegram is not None and conversa is None:
        conversa = ConversaTelegram(id_usuario_telegram=telegram, id_conversa_telegram=telegram)
    _interromper(usuario, pessoa, vinculo, conversa, tarefas)
    if resumo.arquivos or resumo.em_curso:
        return resumo

    if pessoa:
        gravacoes.delete()
        Marco.objects.filter(participante=pessoa).delete()
        SolicitacaoVinculo.objects.filter(participante=pessoa).delete()
        VinculoTelegram.objects.filter(participante=pessoa).delete()
        pessoa.delete()
    if telegram is not None:
        eventos.delete()
        ConversaTelegram.objects.filter(id_usuario_telegram=telegram).delete()
    return resumo
