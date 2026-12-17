from datetime import UTC, datetime, timedelta
from functools import partial
from math import ceil

import django_rq
from cryptography.fernet import InvalidToken
from django.db import transaction
from django.utils import timezone

from falae import robo
from falae.lembrete.envio import chave_evento, origem_confirmada, vigente
from falae.lembrete.sugestao import adiar_se_pendente, atingiu_limite, sortear
from falae.models import ConversaTelegram, EventoTelegram, Participante, Pergunta, Piloto, VinculoTelegram
from falae.models.conversa import Tipo
from project.contrib.telegram import (
    TelegramAPIError,
    TelegramBotBlocked,
    TelegramDeliveryUncertain,
    TelegramRateLimited,
    TelegramReplyNotFound,
    TelegramTransientError,
)

from . import limite, texto
from .protecao import cifrar, decifrar, id_robo, limpar, resposta_segura
from .resposta import cabe_aviso, saida, suspender
from .tarefa import (
    ABANDONO,
    VALIDADE_BOTAO,
    VALIDADE_SAIDA,
    Resultado,
    adiar,
    avisar,
    falha_inesperada,
    finalizar,
    processar,
    tipo_erro,
)

SEM_ACESSO = "Você não tem acesso à coleta do Falaê. Confira sua participação no painel."


def data_envio(resposta: dict, agora: datetime) -> datetime:
    data = resposta.get("date")
    if type(data) is not int or data <= 0:
        return agora
    try:
        return datetime.fromtimestamp(data, UTC)
    except (OverflowError, OSError, ValueError):
        return agora


def limite_orientacao(evento: EventoTelegram) -> str:
    """Verifica a cota da mensagem de origem sob a trava da conversa, antes de iniciar o envio."""
    if not evento.eh_orientacao:
        return ""
    # A janela local não pode depender da diferença entre os relógios do Telegram e do servidor.
    anteriores = EventoTelegram.objects.filter(
        id_usuario_telegram=evento.id_usuario_telegram,
        eh_orientacao=True,
        direcao=EventoTelegram.Direcao.SAIDA,
        resultado__in=[Resultado.ENVIADO, Resultado.ENVIANDO, Resultado.INCERTO],
        alterado_em__gt=timezone.now() - timedelta(hours=1),
    )
    tipos_voz = (Tipo.VOZ, Tipo.ENCAMINHADA)
    if evento.evento_origem_id and evento.evento_origem.tipo in tipos_voz:
        if anteriores.filter(evento_origem__tipo__in=tipos_voz).count() >= 10:
            return "Limite de dez avisos sobre mensagens de voz por hora"
    elif anteriores.exclude(evento_origem__tipo__in=tipos_voz).count() >= 3:
        return "Limite de três orientações gerais por hora"
    return ""


def recusa_ideia(evento: EventoTelegram, conversa: ConversaTelegram, vinculo: VinculoTelegram | None) -> str:
    if not vinculo or conversa.expurgo_pendente:
        return SEM_ACESSO
    entrada = evento.evento_origem
    if (
        not entrada
        or entrada.tipo != Tipo.PEDIR_IDEIA
        or not entrada.id_mensagem_telegram
        or entrada.robo != id_robo()
        or evento.robo != entrada.robo
        or entrada.id_usuario_telegram != vinculo.id_usuario_telegram
        or entrada.id_conversa_telegram != vinculo.id_conversa_telegram
        or evento.id_conversa_telegram != vinculo.id_conversa_telegram
        or conversa.id_conversa_telegram != vinculo.id_conversa_telegram
        or entrada.recebido_em < vinculo.criado_em
        or not origem_confirmada(entrada, vinculo)
    ):
        return "Botão inválido. Use o botão de um lembrete do Falaê."
    if not vinculo.participante.pode_contribuir():
        if Piloto.atual().pausado:
            return "A coleta do Falaê está pausada."
        if not vinculo.participante.aceite_valido():
            return "Para receber ideias, aceite os combinados no painel do Falaê."
        return SEM_ACESSO
    return ""


def agendar_sugestao(pk: int, quando: datetime, vence_em: datetime) -> None:
    agora = timezone.now()
    # O rq-scheduler trunca frações de segundo. Não antecipar a liberação da cota.
    if quando.microsecond:
        quando = quando.replace(microsecond=0) + timedelta(seconds=1)
    if agora >= vence_em or quando >= vence_em:
        return
    try:
        fila = robo.fila("telegram")
        agenda = django_rq.get_scheduler("telegram", queue=fila, connection=fila.connection)
        agenda.enqueue_in(
            max(quando - agora, timedelta()),
            retomar_sugestao,
            pk,
            job_ttl=ceil((vence_em - agora).total_seconds()),
            job_result_ttl=0,
        )
    except Exception as erro:
        avisar(pk, "agendar sugestão", tipo_erro(erro))


def retomar_sugestao(pk: int):
    # Disputa com a recuperação periódica sem reabrir uma entrega já iniciada.
    retomada = EventoTelegram.objects.filter(
        pk=pk,
        tipo=Tipo.SUGESTAO,
        resultado=Resultado.REPETIR,
        proxima_tentativa_em__lte=timezone.now(),
    ).update(resultado=Resultado.PENDENTE, proxima_tentativa_em=None)
    if retomada:
        processar(pk)


def responder_botao(identificador: str, motivo: str, vence_em: datetime):
    if timezone.now() >= vence_em:
        return
    try:
        toque = decifrar(identificador)
        if not toque:
            return
        with limite.envio("answerCallbackQuery"):
            if motivo:
                robo.bot().answer_callback_query(toque, text=motivo)
            else:
                robo.bot().answer_callback_query(toque)
    except (InvalidToken, TelegramAPIError):
        # O recibo é opcional. A pausa do robô por HTTP 429 já foi registrada em limite.envio().
        return


def preparar(evento: EventoTelegram, conversa: ConversaTelegram) -> tuple[str, dict | None] | None:
    if evento.recebido_em + VALIDADE_SAIDA <= timezone.now():
        finalizar(evento, Resultado.SUPRIMIDO, "Mensagem vencida")
        return None
    vinculo = VinculoTelegram.objects.filter(id_usuario_telegram=evento.id_usuario_telegram).first()
    if (
        conversa.bloqueado
        or (vinculo and vinculo.bloqueado)
        or (conversa.bloqueada_em and evento.recebido_em <= conversa.bloqueada_em)
    ):
        finalizar(evento, Resultado.BLOQUEADO, SEM_ACESSO if evento.tipo == Tipo.SUGESTAO else "")
        return None
    if evento.tipo in (Tipo.BOAS_VINDAS, Tipo.LEMBRETE) and (not vinculo or not vinculo.participante.pode_contribuir()):
        finalizar(evento, Resultado.SUPRIMIDO, "Participação suspensa")
        return None
    if evento.tipo == Tipo.FALHA_AUDIO and not cabe_aviso(evento.evento_origem, conversa):
        finalizar(evento, Resultado.SUPRIMIDO, "Aviso de falha não se aplica mais")
        return None
    if evento.tipo == Tipo.LEMBRETE and not vigente(vinculo, evento.chave_idempotencia):
        finalizar(evento, Resultado.SUPRIMIDO, "Lembrete fora da agenda")
        return None
    if evento.tipo == Tipo.CODIGO and (
        vinculo
        or not evento.solicitacao_vinculo
        or not evento.solicitacao_vinculo.vigente()
        or not evento.solicitacao_vinculo.participante.pode_contribuir()
    ):
        finalizar(evento, Resultado.SUPRIMIDO, "Solicitação encerrada")
        return None
    if motivo := limite_orientacao(evento):
        finalizar(evento, Resultado.SUPRIMIDO, motivo)
        return None
    if evento.tipo == Tipo.SUGESTAO:
        if motivo := recusa_ideia(evento, conversa, vinculo):
            finalizar(evento, Resultado.SUPRIMIDO, motivo)
            return None
        if adiar_se_pendente(evento):
            if evento.conteudo_temporario_cifrado:
                vence_em = evento.evento_origem.recebido_em + VALIDADE_BOTAO
                transaction.on_commit(partial(agendar_sugestao, evento.pk, evento.proxima_tentativa_em, vence_em))
            return None
        if atingiu_limite(vinculo):
            finalizar(
                evento,
                Resultado.SUPRIMIDO,
                "Você atingiu o limite de três ideias por dia. Pode continuar enviando áudios.",
            )
            return None
        mensagem = sortear(evento, vinculo)
        if not mensagem:
            finalizar(evento, Resultado.SUPRIMIDO, "Não há perguntas ativas no momento.")
            return None
        evento.conteudo_temporario_cifrado = ""
    else:
        try:
            mensagem = decifrar(evento.conteudo_temporario_cifrado)
        except InvalidToken:
            finalizar(evento, Resultado.FALHA, "Dados temporários ilegíveis")
            transaction.on_commit(lambda: avisar(evento.pk, "abrir envio"))
            return None
    botoes = None
    if evento.tipo == Tipo.LEMBRETE and Pergunta.objects.filter(ativa=True).exists():
        botoes = texto.botao_ideia()
    if not conversa.aviso_em and evento.tipo != Tipo.SUGESTAO:
        evento.inclui_aviso_privacidade = True
        mensagem += "\n\n" + texto.privacidade()
    evento.tentativas += 1
    evento.resultado = Resultado.ENVIANDO
    evento.alterado_em = timezone.now()
    evento.dados = {"texto": limpar(mensagem)}
    if botoes:
        evento.dados["botoes"] = limpar(botoes)
    evento.save()
    return mensagem, botoes


@transaction.atomic
def iniciar(pk: int) -> tuple[EventoTelegram | None, tuple[str, dict | None] | None]:
    registro = EventoTelegram.objects.filter(pk=pk).first()
    if not registro:
        return None, None
    conversa = (
        ConversaTelegram.objects.select_for_update().filter(id_usuario_telegram=registro.id_usuario_telegram).first()
    )
    if not conversa:
        return None, None
    evento = (
        EventoTelegram.objects.select_for_update(of=("self",)).select_related("evento_origem").filter(pk=pk).first()
    )
    if not evento:
        return None, None
    if evento.resultado == Resultado.ENVIANDO and evento.alterado_em < timezone.now() - ABANDONO:
        finalizar(evento, Resultado.INCERTO, "Envio interrompido")
        transaction.on_commit(lambda: avisar(pk, "retomada"))
    if evento.tipo == Tipo.LEMBRETE:
        if evento.resultado == Resultado.ENVIANDO:
            raise TelegramTransientError("sendMessage")
        if evento.resultado == Resultado.REPETIR:
            if evento.proxima_tentativa_em > timezone.now():
                raise TelegramRateLimited(
                    "sendMessage", int((evento.proxima_tentativa_em - timezone.now()).total_seconds()) + 1
                )
            evento.resultado = Resultado.PENDENTE
    if evento.resultado not in (Resultado.PENDENTE, Resultado.FILA):
        return evento, None
    # Enquanto outra entrega aguarda confirmação, a próxima tentativa ainda precisa do ID do botão.
    botao = evento.conteudo_temporario_cifrado if evento.tipo == Tipo.SUGESTAO and evento.evento_origem else ""
    if botao:
        vence_em = evento.evento_origem.recebido_em + VALIDADE_BOTAO
        if timezone.now() >= vence_em:
            botao = evento.conteudo_temporario_cifrado = ""
            evento.save(update_fields=["conteudo_temporario_cifrado"])
    preparado = preparar(evento, conversa)
    if botao and evento.resultado != Resultado.REPETIR:
        motivo = "" if preparado else evento.motivo
        transaction.on_commit(partial(responder_botao, botao, motivo, vence_em))
    return evento, preparado


def entregue(evento: EventoTelegram) -> bool:
    if evento.tipo == Tipo.LEMBRETE and evento.resultado == Resultado.INCERTO:
        raise TelegramDeliveryUncertain("sendMessage")
    return evento.resultado == Resultado.ENVIADO


def enviar(pk: int) -> bool:
    evento, preparado = iniciar(pk)
    if not evento:
        return False
    if not preparado:
        return entregue(evento)
    mensagem, botoes = preparado
    falha = None
    try:
        with limite.envio("sendMessage"):
            resposta = robo.bot().send_message(
                evento.id_conversa_telegram, mensagem, reply_to=evento.id_mensagem_respondida, reply_markup=botoes
            )
    except Exception as erro:
        falha = erro
    with transaction.atomic():
        conversa = ConversaTelegram.objects.select_for_update().get(id_usuario_telegram=evento.id_usuario_telegram)
        evento = EventoTelegram.objects.select_for_update().get(pk=pk)
        if falha is None:
            evento.alterado_em = timezone.now()
            evento.enviado_em = data_envio(resposta, evento.alterado_em)
            evento.id_mensagem_telegram = resposta["message_id"]
            if evento.inclui_aviso_privacidade:
                conversa.aviso_em = evento.enviado_em
                conversa.save(update_fields=["aviso_em"])
            evento.dados["resposta"] = resposta_segura(resposta)
            finalizar(evento, Resultado.ENVIADO)
        elif isinstance(falha, TelegramBotBlocked):
            suspender(conversa, timezone.now())
            finalizar(evento, Resultado.BLOQUEADO)
        elif isinstance(falha, TelegramReplyNotFound):
            finalizar(evento, Resultado.AUSENTE, "A mensagem original não existe mais")
        elif isinstance(falha, (TelegramRateLimited, TelegramTransientError)):
            if isinstance(falha, limite.CotaEsgotada):
                evento.tentativas -= 1
            adiar(evento, falha)
        elif isinstance(falha, TelegramDeliveryUncertain):
            finalizar(evento, Resultado.INCERTO, "Sem confirmação de entrega")
            transaction.on_commit(lambda: avisar(pk, "entrega incerta"))
        elif isinstance(falha, TelegramAPIError):
            finalizar(evento, Resultado.FALHA, "Envio recusado")
            transaction.on_commit(lambda: avisar(pk, "envio recusado"))
        else:
            falha_inesperada(evento, falha, "enviar", Resultado.INCERTO)
    if evento.tipo == Tipo.LEMBRETE and evento.resultado == Resultado.REPETIR:
        raise falha
    return entregue(evento)


@transaction.atomic
def reservar_lembrete(vinculo: VinculoTelegram, conteudo: str, chave: str) -> int | None:
    # Uma tarefa pode ter guardado o vínculo em memória antes do expurgo.
    if (
        not Participante.objects.select_for_update(of=("self",))
        .filter(pk=vinculo.participante_id, vinculo__pk=vinculo.pk, vinculo__bloqueado=False)
        .exists()
    ):
        return None
    conversa, _ = ConversaTelegram.objects.select_for_update().get_or_create(
        id_usuario_telegram=vinculo.id_usuario_telegram,
        defaults={
            "id_conversa_telegram": vinculo.id_conversa_telegram,
            "aviso_em": vinculo.criado_em,
        },
    )
    chave = chave_evento(vinculo, chave)
    evento = EventoTelegram.objects.select_for_update().filter(chave_idempotencia=chave).first()
    if not evento:
        evento = saida(conversa, Tipo.LEMBRETE, conteudo, chave)
    elif evento.resultado == Resultado.REPETIR:
        evento.conteudo_temporario_cifrado = cifrar(conteudo)
        evento.save(update_fields=["conteudo_temporario_cifrado"])
    return evento.pk


def lembrar(vinculo: VinculoTelegram, conteudo: str, chave: str) -> bool:
    reservado = reservar_lembrete(vinculo, conteudo, chave)
    return reservado is not None and enviar(reservado)
