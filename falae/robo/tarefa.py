from datetime import timedelta
from functools import partial
from subprocess import TimeoutExpired

from botocore.exceptions import (
    ClientError,
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)
from cryptography.fernet import InvalidToken
from django.db import OperationalError, transaction
from django.db.models import Q
from django.utils import timezone
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from falae import robo
from falae.audio.armazenamento import ErroPrivacidade, diagnostico_s3
from falae.fila import LIMITE as MAX_FILA
from falae.fila import FalhaDeFila, capacidade, saturada
from falae.models import ConversaTelegram, EventoTelegram, SolicitacaoVinculo
from falae.models.conversa import Tipo
from project.contrib.telegram import TelegramAPIError, TelegramRateLimited, TelegramTransientError
from project.utils.errors import report_error

Resultado = EventoTelegram.Resultado
LIMITE = 8
LOTE = 50
ABANDONO = timedelta(minutes=12)
VALIDADE_BOTAO = timedelta(minutes=1)
VALIDADE_SAIDA = timedelta(days=1)
VALIDADE_VOZ = timedelta(days=7)


def _destino(evento: EventoTelegram) -> str:
    return "falae" if evento.direcao == EventoTelegram.Direcao.ENTRADA and evento.tipo == Tipo.VOZ else "telegram"


def _publicar(fila, pk: int) -> None:
    fila.enqueue(processar, pk, result_ttl=0)
    EventoTelegram.objects.filter(pk=pk, resultado=Resultado.PENDENTE).update(
        resultado=Resultado.FILA, alterado_em=timezone.now()
    )


def enfileirar(pk: int) -> bool:
    evento = EventoTelegram.objects.filter(pk=pk, resultado=Resultado.PENDENTE).first()
    if not evento:
        return True
    try:
        nome = _destino(evento)
        fila = robo.fila(nome)
        if (ocupacao := fila.count) >= MAX_FILA:
            saturada(nome, ocupacao)
            return False
        _publicar(fila, pk)
    except (ConnectionError, TimeoutError, RedisConnectionError, RedisTimeoutError):
        # Pode ter havido confirmação parcial no Redis; uma repetição disputa a mesma entrada.
        return False
    except Exception as erro:
        avisar(pk, "enfileirar", tipo_erro(erro))
        return False
    return True


def tipo_erro(erro: Exception) -> str:
    nome = type(erro).__name__
    return nome if nome.isascii() and nome.isidentifier() and len(nome) <= 80 else "Exception"


def transitoria(erro: Exception) -> bool:
    if isinstance(erro, ErroPrivacidade):
        erro = erro.__cause__
    if isinstance(erro, ClientError):
        status = erro.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        return status in (408, 429, 500, 502, 503, 504)
    return isinstance(
        erro,
        (
            TelegramRateLimited,
            TelegramTransientError,
            OperationalError,
            ConnectionError,
            TimeoutError,
            TimeoutExpired,
            ConnectionClosedError,
            ConnectTimeoutError,
            EndpointConnectionError,
            ReadTimeoutError,
        ),
    )


def avisar(pk: int, operacao: str, tipo: str = "", **detalhes):
    contexto = {"evento": pk, "operacao": operacao, **detalhes}
    if tipo:
        contexto["erro"] = tipo
    report_error("Falaê: verificar tarefa do Telegram", contexto, "error")


def falha_inesperada(
    evento: EventoTelegram, erro: Exception, operacao: str, resultado: Resultado = Resultado.FALHA
) -> EventoTelegram | None:
    return encerrar_com_falha(evento, tipo_erro(erro), operacao, erro, resultado)


def finalizar(evento: EventoTelegram, resultado: Resultado, motivo: str = ""):
    evento.resultado = resultado
    evento.motivo = motivo[:250]
    evento.conteudo_temporario_cifrado = evento.id_arquivo_cifrado = ""
    evento.proxima_tentativa_em = None
    evento.save()


def encerrar_com_falha(
    evento: EventoTelegram,
    motivo: str,
    operacao: str,
    erro: Exception | None = None,
    resultado: Resultado = Resultado.FALHA,
) -> EventoTelegram | None:
    from .resposta import avisar_falha_audio

    voz = (
        evento.direcao == EventoTelegram.Direcao.ENTRADA
        and evento.tipo == Tipo.VOZ
        and evento.id_arquivo_cifrado
        and not evento.edicao
    )
    if (
        voz
        and resultado == Resultado.FALHA
        and evento.recebido_em + VALIDADE_VOZ > timezone.now()
        and not isinstance(erro, InvalidToken)
        and not (isinstance(erro, TelegramAPIError) and not transitoria(erro))
    ):
        # O ID cifrado é necessário para baixar a voz de novo. A espera não renova o prazo original.
        evento.resultado = Resultado.RECUPERAVEL
        evento.motivo = motivo[:250]
        evento.proxima_tentativa_em = (
            timezone.now() + timedelta(seconds=erro.retry_after) if isinstance(erro, TelegramRateLimited) else None
        )
        evento.conteudo_temporario_cifrado = ""
        evento.save()
    else:
        finalizar(evento, resultado, motivo)
    transaction.on_commit(partial(avisar, evento.pk, operacao, tipo_erro(erro) if erro else "", **diagnostico_s3(erro)))
    if voz:
        return avisar_falha_audio(evento)
    return None


def adiar(evento: EventoTelegram, erro: Exception) -> EventoTelegram | None:
    if evento.tentativas >= LIMITE:
        aviso = encerrar_com_falha(
            evento, "Tentativas esgotadas", EventoTelegram.Direcao(evento.direcao).name.lower(), erro
        )
        if aviso and isinstance(erro, TelegramRateLimited):
            aviso.resultado = Resultado.REPETIR
            aviso.proxima_tentativa_em = timezone.now() + timedelta(seconds=erro.retry_after)
            aviso.save()
            return None
        return aviso
    espera = erro.retry_after if isinstance(erro, TelegramRateLimited) else min(30 * 2 ** (evento.tentativas - 1), 900)
    evento.proxima_tentativa_em = timezone.now() + timedelta(seconds=espera)
    if evento.tipo == Tipo.CODIGO and (
        not evento.solicitacao_vinculo or evento.proxima_tentativa_em >= evento.solicitacao_vinculo.expira_em
    ):
        finalizar(evento, Resultado.SUPRIMIDO, "A nova tentativa ocorreria depois do vencimento do código")
        return None
    if (
        evento.direcao == EventoTelegram.Direcao.SAIDA
        and evento.proxima_tentativa_em >= evento.recebido_em + VALIDADE_SAIDA
    ):
        finalizar(evento, Resultado.SUPRIMIDO, "A mensagem venceria antes da nova tentativa")
        return None
    evento.resultado = Resultado.REPETIR
    evento.motivo = "Limite da API" if isinstance(erro, TelegramRateLimited) else "Falha temporária"
    evento.save()
    return None


def processar_entrada(evento: EventoTelegram) -> EventoTelegram | None:
    from .resposta import responder

    try:
        return responder(evento)
    except Exception as erro:
        with transaction.atomic():
            atual = (
                EventoTelegram.objects.select_for_update()
                .filter(pk=evento.pk, resultado=Resultado.PROCESSANDO, tentativas=evento.tentativas)
                .first()
            )
            if not atual:
                if not transitoria(erro):
                    transaction.on_commit(
                        partial(avisar, evento.pk, "responder", tipo_erro(erro), **diagnostico_s3(erro))
                    )
            elif (
                atual.tipo == Tipo.VOZ
                and ConversaTelegram.objects.filter(
                    id_usuario_telegram=atual.id_usuario_telegram, expurgo_pendente=True
                ).exists()
            ):
                finalizar(atual, Resultado.SUPRIMIDO, "Exclusão integral pendente.")
            elif transitoria(erro):
                return adiar(atual, erro)
            else:
                return falha_inesperada(atual, erro, "responder")
        return None


def processar(pk: int):
    from .envio import enviar

    with transaction.atomic():
        evento = (
            EventoTelegram.objects.select_for_update()
            .filter(pk=pk, resultado__in=[Resultado.PENDENTE, Resultado.FILA])
            .first()
        )
        if not evento:
            return
        if evento.direcao == EventoTelegram.Direcao.ENTRADA:
            if evento.id_arquivo_cifrado and evento.recebido_em + VALIDADE_VOZ <= timezone.now():
                encerrar_com_falha(evento, "Referência de voz vencida", "receber voz")
                return
            evento.tentativas += 1
            evento.alterado_em = timezone.now()
            evento.resultado = Resultado.PROCESSANDO
            evento.save()
    if evento.direcao == EventoTelegram.Direcao.ENTRADA:
        voz = _destino(evento) == "falae"
        evento = processar_entrada(evento)
        if not evento:
            return
        if voz:
            # A intenção de saída já está no banco. Uma queda aqui não exige baixar a voz outra vez.
            enfileirar(evento.pk)
            return
    try:
        enviar(evento.pk)
    except Exception as erro:
        with transaction.atomic():
            atual = EventoTelegram.objects.select_for_update().filter(pk=evento.pk).first()
            if atual and atual.resultado in (Resultado.PENDENTE, Resultado.FILA):
                if transitoria(erro):
                    atual.tentativas += 1
                    adiar(atual, erro)
                else:
                    falha_inesperada(atual, erro, "enviar")
            elif atual and atual.resultado == Resultado.ENVIANDO:
                falha_inesperada(atual, erro, "enviar", Resultado.INCERTO)
            else:
                transaction.on_commit(partial(avisar, evento.pk, "enviar", tipo_erro(erro)))


def _invalidar_solicitacoes_vencidas(agora):
    expiradas = SolicitacaoVinculo.objects.filter(invalidada_em=None, concluida_em=None, expira_em__lte=agora)
    ids = expiradas.select_for_update(skip_locked=True).order_by("expira_em", "pk").values("pk")[:LOTE]
    expiradas.filter(pk__in=ids).update(invalidada_em=agora, token_cifrado="", hmac_codigo="")


_AGUARDANDO = (Resultado.PENDENTE, Resultado.FILA, Resultado.REPETIR)
_EM_CURSO = (Resultado.PROCESSANDO, Resultado.ENVIANDO)
_ATIVOS = _AGUARDANDO + _EM_CURSO


def _saidas_vencidas(agora) -> Q:
    codigo_encerrado = Q(tipo=Tipo.CODIGO) & (
        Q(solicitacao_vinculo=None)
        | Q(solicitacao_vinculo__expira_em__lte=agora)
        | Q(solicitacao_vinculo__invalidada_em__isnull=False)
        | Q(solicitacao_vinculo__concluida_em__isnull=False)
    )
    return Q(direcao=EventoTelegram.Direcao.SAIDA, resultado__in=_AGUARDANDO) & (
        codigo_encerrado | Q(recebido_em__lte=agora - VALIDADE_SAIDA)
    )


def _botoes_vencidos(agora) -> Q:
    """O prazo do identificador começa no clique, não na preparação da sugestão."""
    corte = agora - VALIDADE_BOTAO
    entrada = Q(direcao=EventoTelegram.Direcao.ENTRADA, recebido_em__lte=corte)
    sugestao = Q(direcao=EventoTelegram.Direcao.SAIDA, tipo=Tipo.SUGESTAO)
    origem_vencida = Q(evento_origem=None) | Q(evento_origem__recebido_em__lte=corte)
    return ~Q(conteudo_temporario_cifrado="") & (entrada | (sugestao & origem_vencida))


def _eventos_para_limpeza(agora):
    abandonado = Q(alterado_em__lte=agora - ABANDONO)
    interrompido = Q(resultado=Resultado.ENVIANDO) & abandonado
    saida = _saidas_vencidas(agora)
    botao = _botoes_vencidos(agora)
    voz = Q(direcao=EventoTelegram.Direcao.ENTRADA, recebido_em__lte=agora - VALIDADE_VOZ) & ~Q(id_arquivo_cifrado="")
    encerrado = ~Q(resultado__in=(*_ATIVOS, Resultado.RECUPERAVEL))
    com_segredo = ~Q(id_arquivo_cifrado="", conteudo_temporario_cifrado="")
    # A sugestão pode continuar pendente depois de descartado o ID do clique.
    sugestao = Q(direcao=EventoTelegram.Direcao.SAIDA, tipo=Tipo.SUGESTAO)
    return (
        EventoTelegram.objects.select_for_update(of=("self",), skip_locked=True)
        .filter(com_segredo | (sugestao & (saida | interrompido)))
        .filter(saida | botao | voz | interrompido | encerrado)
        .exclude(Q(resultado__in=_EM_CURSO) & ~abandonado & ~botao)[:LOTE]
    )


@transaction.atomic
def expurgar_transitorios(agora):
    """Descarta referências vencidas mesmo sem espaço na fila ou acesso ao Redis."""
    from falae.audio.bloqueio import transferencia

    _invalidar_solicitacoes_vencidas(agora)
    for evento in _eventos_para_limpeza(agora):
        if evento.resultado == Resultado.ENVIANDO and evento.alterado_em <= agora - ABANDONO:
            finalizar(evento, Resultado.INCERTO, "Execução interrompida")
            transaction.on_commit(partial(avisar, evento.pk, "retomada"))
        elif evento.resultado == Resultado.RECUPERAVEL:
            finalizar(evento, Resultado.FALHA, "Prazo de reprocessamento encerrado")
        elif evento.resultado not in _ATIVOS:
            evento.conteudo_temporario_cifrado = evento.id_arquivo_cifrado = ""
            evento.proxima_tentativa_em = None
            evento.save(update_fields=["conteudo_temporario_cifrado", "id_arquivo_cifrado", "proxima_tentativa_em"])
        elif evento.direcao == EventoTelegram.Direcao.SAIDA and (
            evento.tipo != Tipo.SUGESTAO or evento.recebido_em + VALIDADE_SAIDA <= agora
        ):
            finalizar(evento, Resultado.SUPRIMIDO, "Mensagem vencida ou solicitação encerrada")
        elif evento.id_arquivo_cifrado:
            with transferencia(evento.pk) as adquirido:
                if adquirido:
                    encerrar_com_falha(evento, "Referência de voz vencida", "receber voz")
        else:
            # A escolha já foi registrada. Só o recibo do botão depende do identificador.
            evento.conteudo_temporario_cifrado = ""
            evento.save(update_fields=["conteudo_temporario_cifrado"])


def _retomar(eventos, limite: int) -> list[int]:
    from falae.audio.bloqueio import transferencia

    ids = []
    with transaction.atomic():
        for evento in eventos.select_for_update(skip_locked=True)[:limite]:
            if evento.resultado == Resultado.PROCESSANDO and evento.tipo == Tipo.VOZ:
                with transferencia(evento.pk) as adquirido:
                    if not adquirido:
                        continue
            if evento.resultado == Resultado.ENVIANDO:
                finalizar(evento, Resultado.INCERTO, "Execução interrompida")
                transaction.on_commit(partial(avisar, evento.pk, "retomada"))
            elif evento.tentativas >= LIMITE:
                aviso = encerrar_com_falha(evento, "Execução interrompida", "retomada")
                if aviso:
                    ids.append(aviso.pk)
            else:
                evento.resultado = Resultado.PENDENTE
                evento.proxima_tentativa_em = None
                evento.save()
                ids.append(evento.pk)
    return ids


def recuperar_pendencias() -> int:
    agora = timezone.now()
    expurgar_transitorios(agora)
    if not robo.configurado():
        return 0
    vencido = Q(
        alterado_em__lte=agora - ABANDONO, resultado__in=[Resultado.FILA, Resultado.PROCESSANDO, Resultado.ENVIANDO]
    )
    devido = Q(resultado=Resultado.REPETIR, proxima_tentativa_em__lte=agora)
    pendente = Q(resultado=Resultado.PENDENTE, recebido_em__lte=agora - timedelta(minutes=1))
    eventos = EventoTelegram.objects.exclude(tipo=Tipo.LEMBRETE)
    candidatos = eventos.filter(vencido | devido | pendente)
    finais = Q(resultado=Resultado.ENVIANDO) | Q(tentativas__gte=LIMITE)
    # Entregas incertas e falhas definitivas não dependem de vagas no Redis.
    avisos = _retomar(candidatos.filter(finais), LOTE)
    ativos = candidatos.exclude(finais)
    voz = Q(direcao=EventoTelegram.Direcao.ENTRADA, tipo=Tipo.VOZ)
    telegram = eventos.filter(Q(pk__in=avisos) | ((vencido | devido | pendente) & ~finais & ~voz))
    total = 0
    falhou = False
    for nome, lote in (("telegram", telegram), ("falae", ativos.filter(voz))):
        try:
            if not lote.exists():
                continue
            fila = robo.fila(nome)
            vagas, cheia = capacidade(nome, fila.count, LOTE, lote)
            falhou |= cheia
            for pk in _retomar(lote, vagas):
                _publicar(fila, pk)
                total += 1
        except Exception:
            falhou = True
    if falhou:
        raise FalhaDeFila(total)
    return total
