from datetime import datetime, time, timedelta
from random import choice
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.db.models import CharField, Exists, F, OuterRef, Q, Subquery, Value
from django.db.models.functions import Concat
from django.utils import timezone

from falae.models import Audio, EventoTelegram, Lembrete, Piloto, PreferenciaLembrete, VinculoTelegram
from project.contrib.telegram import TelegramDeliveryUncertain, TelegramRateLimited, TelegramTransientError
from project.utils.errors import report_error

from .fuso import fusos_disponiveis

MAX_TENTATIVAS = 6
Estado = Lembrete.Estado
Periodo = Lembrete.Periodo
PREFIXO = "lembrete:"


def chave_evento(vinculo: VinculoTelegram, chave: str) -> str:
    return f"{PREFIXO}{vinculo.pk}:{chave}"


def chave_agendada() -> Concat:
    return Concat(
        Value(PREFIXO), F("participante__vinculo__pk"), Value(f":{PREFIXO}"), F("pk"), output_field=CharField()
    )


def contexto_audio(evento: EventoTelegram, vinculo: VinculoTelegram) -> tuple[Lembrete | None, str]:
    """O contexto é o último lembrete antes do áudio, independentemente da mensagem citada."""
    instante = evento.enviado_em.replace(microsecond=0)
    # O Telegram só informa segundos inteiros. Na mesma conversa, o ID desempata.
    anteriores = Q(enviado_em__lt=instante)
    if evento.id_mensagem_telegram is not None:
        anteriores |= Q(
            enviado_em__lt=instante + timedelta(seconds=1), id_mensagem_telegram__lt=evento.id_mensagem_telegram
        )
    envios = EventoTelegram.objects.filter(
        anteriores,
        robo=evento.robo,
        id_conversa_telegram=evento.id_conversa_telegram,
        id_usuario_telegram=evento.id_usuario_telegram,
        direcao=EventoTelegram.Direcao.SAIDA,
        resultado=EventoTelegram.Resultado.ENVIADO,
    ).order_by("-enviado_em", "-id_mensagem_telegram")
    ultimo = (
        envios.filter(tipo=EventoTelegram.Tipo.LEMBRETE)
        .only("chave_idempotencia", "id_mensagem_telegram", "enviado_em")
        .first()
    )
    if not ultimo:
        return None, ""
    lembrete = (
        Lembrete.objects.filter(participante_id=vinculo.participante_id)
        .alias(intencao=chave_agendada())
        .filter(intencao=ultimo.chave_idempotencia)
        .only("participante_id")
        .first()
    )
    if not lembrete:
        return None, ""
    depois = Q(enviado_em__gt=ultimo.enviado_em)
    if ultimo.id_mensagem_telegram is not None:
        depois |= Q(enviado_em=ultimo.enviado_em, id_mensagem_telegram__gt=ultimo.id_mensagem_telegram)
    sugestao = (
        envios.filter(depois, tipo=EventoTelegram.Tipo.SUGESTAO).values_list("sugestao__texto", flat=True).first()
    )
    return lembrete, sugestao or ""


def origem_confirmada(entrada: EventoTelegram, vinculo: VinculoTelegram) -> bool:
    """A chave distingue vínculos sucessivos, mesmo quando o Telegram só informa segundos inteiros."""
    return EventoTelegram.objects.filter(
        robo=entrada.robo,
        id_usuario_telegram=entrada.id_usuario_telegram,
        id_conversa_telegram=entrada.id_conversa_telegram,
        id_mensagem_telegram=entrada.id_mensagem_telegram,
        tipo=EventoTelegram.Tipo.LEMBRETE,
        direcao=EventoTelegram.Direcao.SAIDA,
        resultado=EventoTelegram.Resultado.ENVIADO,
        chave_idempotencia__startswith=chave_evento(vinculo, ""),
        enviado_em__gte=vinculo.criado_em.replace(microsecond=0),
    ).exists()


def vigente(vinculo: VinculoTelegram, chave: str | None) -> bool:
    """Serializa o início do envio agendado com as edições da preferência."""
    prefixo = chave_evento(vinculo, "")
    if not chave or not chave.startswith(prefixo):
        return False
    intencao = chave.removeprefix(prefixo)
    if not intencao.startswith(PREFIXO):
        return True  # Envios avulsos não têm uma reserva na agenda.
    identificador = intencao.removeprefix(PREFIXO)
    if not identificador.isdecimal():
        return False
    agenda = PreferenciaLembrete.objects.select_for_update().filter(participante_id=vinculo.participante_id).first()
    item = Lembrete.objects.filter(
        pk=identificador, participante_id=vinculo.participante_id, estado=Estado.ENVIANDO
    ).first()
    return bool(item and agenda and situacao(item, agenda, vinculo, timezone.now()) == Estado.ENVIANDO)


SAUDACOES = (
    "Oi!",
    "Olá!",
    "Oi, tudo bem?",
    "Olá, como vai?",
    "Oi, como você está?",
    "Oi! Tudo certo?",
    "Olá! Tudo tranquilo?",
    "Oi! Como vão as coisas?",
    "Oi! Tudo bem por aí?",
    "E aí, tudo bem?",
    "E aí, tudo certo?",
    "Opa! Tudo bem?",
    "Oi! Como estão as coisas por aí?",
    "Olá! Tudo em paz?",
    "Oi! Tudo tranquilo por aí?",
)
MAIS_UM_AUDIO = "Que tal mais um áudio pro Falaê?"
CONVITES = (
    "Que tal mandar um áudio pro Falaê?",
    "Tem um minutinho (literalmente) pra colaborar com o Falaê?",
    "Que tal gravar um áudio pra gente?",
    "Bora mandar um áudio pro Falaê?",
    "Tem um tempinho pra contribuir com o Falaê?",
    "Vamos gravar um áudio?",
    MAIS_UM_AUDIO,
    "Topa gravar um áudio pra gente?",
    "Se tiver um tempinho, manda um áudio pra gente!",
    "Tá a fim de gravar um áudio pro Falaê?",
)


def saudacoes_do_periodo(periodo: Periodo) -> tuple[str, ...]:
    saudacao = {Periodo.MANHA: "Bom dia", Periodo.TARDE: "Boa tarde", Periodo.NOITE: "Boa noite"}[periodo]
    return (
        f"{saudacao}!",
        f"Oi, {saudacao.lower()}!",
        f"Olá, {saudacao.lower()}!",
        f"{saudacao}! Tudo bem?",
        f"{saudacao}! Como vai?",
        f"{saudacao}! Como você está?",
        f"{saudacao}! Tudo certo por aí?",
        f"{saudacao}! Como estão as coisas?",
    )


def mensagem(periodo: Periodo, contribuiu: bool, anterior: str | None) -> str:
    grupo = choice((saudacoes_do_periodo(periodo), SAUDACOES))
    saudacao = choice(grupo)
    ultima_abertura = (anterior or "").partition("\n")[0]
    opcoes = [
        frase
        for frase in CONVITES
        if (contribuiu or frase != MAIS_UM_AUDIO) and f"{saudacao} {frase}" != ultima_abertura
    ]
    convite = (
        f"{saudacao} {choice(opcoes)}\n\n"
        "Vale qualquer assunto. Pode contar como foi seu dia ou ensinar algo que você sabe. "
        "Fale como se estivesse conversando com um amigo."
    )
    endereco = f"{settings.FALAE_URL.rstrip('/')}/lembretes/"
    return f"{convite}\n\nAlterar horários ou desativar lembretes no Brasil.IO: {endereco}"


def situacao(item: Lembrete, agenda: PreferenciaLembrete, vinculo: VinculoTelegram, agora: datetime) -> Estado:
    if agenda.fuso_horario not in fusos_disponiveis():
        return Estado.ENCERRADO
    local = agora.astimezone(ZoneInfo(agenda.fuso_horario))
    if not agenda.ativa or local.date() != item.data_local or local.isoweekday() not in agenda.dias_semana:
        return Estado.ENCERRADO
    if local.hour < 12:
        periodo, inicio, horario = Periodo.MANHA, time(0), agenda.manha
    elif local.hour < 18:
        periodo, inicio, horario = Periodo.TARDE, time(12), agenda.tarde
    else:
        periodo, inicio, horario = Periodo.NOITE, time(18), agenda.noite
    if periodo != item.periodo or not horario:
        return Estado.ENCERRADO
    vigente_desde = max(agenda.alterada_em, vinculo.criado_em).astimezone(local.tzinfo)
    # Uma nova edição ainda pode escolher um horário futuro no mesmo período.
    if local.time() < horario or datetime.combine(item.data_local, horario, local.tzinfo) < vigente_desde:
        return Estado.AGUARDANDO
    if (
        Audio.objects.armazenadas()
        .filter(
            participante_id=item.participante_id,
            enviado_em__gte=datetime.combine(item.data_local, inicio, local.tzinfo),
            enviado_em__lte=agora,
        )
        .exists()
    ):
        return Estado.ENCERRADO
    return Estado.ENVIANDO


@transaction.atomic
def preparar(identificador: int) -> tuple[Lembrete, VinculoTelegram] | None:
    participante = OuterRef("participante_id")
    anteriores = Lembrete.objects.filter(participante_id=participante, estado=Estado.ENVIADO).order_by(
        "-enviado_em", "-pk"
    )
    item = (
        Lembrete.objects.select_for_update(of=("self",))
        .annotate(
            contribuiu=Exists(Audio.objects.filter(participante_id=participante, disponibilizado_em__isnull=False)),
            texto_anterior=Subquery(anteriores.values("texto")[:1]),
        )
        .select_related("participante__usuario", "participante__preferencia", "participante__vinculo")
        .filter(pk=identificador, estado=Estado.RESERVADO)
        .first()
    )
    if not item:
        return None
    agora = timezone.now()
    agenda = getattr(item.participante, "preferencia", None)
    vinculo = getattr(item.participante, "vinculo", None)
    corte = Piloto.atual().aberto_desde
    if (
        not agenda
        or not vinculo
        or vinculo.bloqueado
        or vinculo.criado_em > item.criado_em
        or (corte and item.criado_em < corte)
        or not item.participante.pode_contribuir()
    ):
        item.estado = Estado.ENCERRADO
    else:
        item.estado = situacao(item, agenda, vinculo, agora)
    item.proxima_tentativa_em = agora if item.estado == Estado.AGUARDANDO else None
    if item.estado != Estado.ENVIANDO:
        item.save(update_fields=["estado", "proxima_tentativa_em"])
        return None
    if not item.texto:
        item.texto = mensagem(item.periodo, item.contribuiu, item.texto_anterior)
    item.ultima_tentativa_em = agora
    item.tentativas += 1
    item.save()
    # Sem a intenção na mesma transação, uma queda antes do envio pareceria uma entrega incerta.
    from falae.robo.envio import reservar_lembrete

    reservar_lembrete(vinculo, item.texto, f"{PREFIXO}{item.pk}")
    return item, vinculo


def enviar(identificador: int) -> None:
    from falae import robo
    from falae.robo.limite import CotaEsgotada

    preparado = preparar(identificador)
    if not preparado:
        return
    item, vinculo = preparado
    tentativas = item.tentativas
    try:
        entregue = robo.enviar_lembrete(vinculo, item.texto, f"{PREFIXO}{item.pk}")
    except (TelegramRateLimited, TelegramTransientError) as erro:
        if isinstance(erro, CotaEsgotada):
            item.tentativas -= 1
        if item.tentativas >= MAX_TENTATIVAS:
            item.estado = Estado.ESGOTADO
            report_error(
                "Falha ao enviar lembrete do Falaê.", {"operacao": "enviar_lembrete", "lembrete_id": item.pk}, "error"
            )
        else:
            item.estado = Estado.AGUARDANDO
            espera = (
                erro.retry_after if isinstance(erro, TelegramRateLimited) else min(60 * 2 ** (item.tentativas - 1), 900)
            )
            item.proxima_tentativa_em = timezone.now() + timedelta(seconds=espera)
    except TelegramDeliveryUncertain:
        item.estado = Estado.INCERTO
    else:
        item.estado = Estado.ENVIADO if entregue else Estado.ENCERRADO
        if entregue:
            item.enviado_em = (
                EventoTelegram.objects.filter(
                    chave_idempotencia=chave_evento(vinculo, f"{PREFIXO}{item.pk}"),
                    resultado=EventoTelegram.Resultado.ENVIADO,
                )
                .values_list("enviado_em", flat=True)
                .first()
                or timezone.now()
            )
    Lembrete.objects.filter(pk=item.pk, estado=Estado.ENVIANDO, tentativas=tentativas).update(
        estado=item.estado,
        proxima_tentativa_em=item.proxima_tentativa_em,
        enviado_em=item.enviado_em,
        tentativas=item.tentativas,
    )
