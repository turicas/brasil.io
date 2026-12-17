from datetime import timedelta
from zoneinfo import ZoneInfo

from django.utils import timezone

from falae.models import EventoTelegram, Pergunta, Sugestao, VinculoTelegram
from falae.models.lembrete import BRASILIA

from .fuso import fusos_disponiveis

LIMITE_DIARIO = 3
ESPERA_ENVIO = timedelta(seconds=5)


def adiar_se_pendente(evento: EventoTelegram) -> bool:
    # A recuperação pode marcar um envio interrompido como incerto sem travar a conversa.
    # Verifique a reserva antes da cota para não perder a transição entre as duas leituras.
    if (
        Sugestao.objects.filter(
            evento__id_usuario_telegram=evento.id_usuario_telegram,
            evento__resultado__in=[
                EventoTelegram.Resultado.ENVIANDO,
                EventoTelegram.Resultado.REPETIR,
                EventoTelegram.Resultado.PENDENTE,
                EventoTelegram.Resultado.FILA,
            ],
        )
        .exclude(evento=evento)
        .exists()
    ):
        evento.resultado = EventoTelegram.Resultado.REPETIR
        evento.proxima_tentativa_em = timezone.now() + ESPERA_ENVIO
        evento.save(update_fields=["resultado", "proxima_tentativa_em"])
        return True
    return False


def atingiu_limite(vinculo: VinculoTelegram) -> bool:
    """Reserva uma vaga por envio incerto até o fim do dia local da tentativa."""
    preferencia = getattr(vinculo.participante, "preferencia", None)
    fuso = preferencia.fuso_horario if preferencia and preferencia.fuso_horario in fusos_disponiveis() else BRASILIA
    inicio = timezone.now().astimezone(ZoneInfo(fuso)).replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
    fim = inicio + timedelta(days=1)
    historico = Sugestao.objects.filter(evento__id_usuario_telegram=vinculo.id_usuario_telegram)
    entregas = historico.filter(
        evento__resultado=EventoTelegram.Resultado.ENVIADO,
        evento__enviado_em__gte=inicio,
        evento__enviado_em__lt=fim,
    )
    mensagens = entregas.order_by().values(
        "evento__robo", "evento__id_conversa_telegram", "evento__id_mensagem_telegram"
    )
    # Sem confirmação não há ID de mensagem para deduplicar. Cada reserva é uma entrega possível.
    incertas = historico.filter(
        evento__resultado=EventoTelegram.Resultado.INCERTO, evento__alterado_em__gte=inicio, evento__alterado_em__lt=fim
    )
    return mensagens.distinct().count() + incertas.count() >= LIMITE_DIARIO


def sortear(evento: EventoTelegram, vinculo: VinculoTelegram) -> str | None:
    """Reserva uma frase sob a trava da conversa. Só entregas confirmadas consomem a rodada."""
    if hasattr(evento, "sugestao"):
        return evento.sugestao.texto if evento.sugestao.pergunta.ativa else None

    historico = Sugestao.objects.filter(evento__id_usuario_telegram=vinculo.id_usuario_telegram)
    enviadas = historico.filter(
        evento__robo=evento.robo,
        evento__id_conversa_telegram=vinculo.id_conversa_telegram,
        evento__resultado=EventoTelegram.Resultado.ENVIADO,
    )
    ultima = enviadas.order_by("-evento__enviado_em", "-evento__id_mensagem_telegram").first()
    ciclo = ultima.ciclo if ultima else 1
    ativas = Pergunta.objects.filter(ativa=True)
    disponiveis = ativas.exclude(pk__in=enviadas.filter(ciclo=ciclo).values("pergunta_id"))
    pergunta = disponiveis.order_by("?").first()
    if not pergunta and ultima:
        ciclo += 1
        pergunta = ativas.exclude(pk=ultima.pergunta_id).order_by("?").first() or ativas.first()
    if not pergunta:
        return None
    Sugestao.objects.create(evento=evento, pergunta=pergunta, ciclo=ciclo, texto=pergunta.texto)
    return pergunta.texto
