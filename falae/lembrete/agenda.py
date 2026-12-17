from datetime import datetime, time, timedelta

from django.db import transaction
from django.db.models import (
    Case,
    DateField,
    DateTimeField,
    Exists,
    ExpressionWrapper,
    F,
    Func,
    OuterRef,
    Q,
    SmallIntegerField,
    TimeField,
    Value,
    When,
)
from django.db.models.functions import Cast, ExtractIsoWeekDay, Greatest
from django.utils import timezone

from falae import robo
from falae.acesso import GRUPO
from falae.fila import FalhaDeFila, capacidade
from falae.models import EventoTelegram, Lembrete, Piloto, PreferenciaLembrete
from project.utils.errors import report_error

from .envio import MAX_TENTATIVAS, Estado, chave_agendada, enviar
from .fuso import fusos_disponiveis

LOTE = 100
RESERVA = timedelta(minutes=5)
Resultado = EventoTelegram.Resultado


def agendadas(agora: datetime):
    """Converte o instante para a hora local de cada agenda, sem depender do fuso da conexão."""
    # A ordem dos filtros no WHERE não garante que timezone() só receba nomes válidos.
    fuso = Case(When(fuso_horario__in=fusos_disponiveis(), then=F("fuso_horario")))
    local = Func(fuso, Value(agora), function="timezone", output_field=DateTimeField())
    inicio = Greatest("alterada_em", "participante__vinculo__criado_em")
    inicio_local = Func(fuso, inicio, function="timezone", output_field=DateTimeField())
    periodo = Case(
        When(hora__lt=time(12), then=Value(Lembrete.Periodo.MANHA)),
        When(hora__lt=time(18), then=Value(Lembrete.Periodo.TARDE)),
        default=Value(Lembrete.Periodo.NOITE),
        output_field=SmallIntegerField(),
    )
    horario = Case(
        When(hora__lt=time(12), then="manha"),
        When(hora__lt=time(18), then="tarde"),
        default="noite",
    )
    previsto = ExpressionWrapper(F("data_local") + horario, output_field=DateTimeField())
    impedimentos = Lembrete.objects.filter(
        participante_id=OuterRef("participante_id"), data_local=OuterRef("data_local"), periodo=OuterRef("periodo")
    ).exclude(estado__in=[Estado.RESERVADO, Estado.AGUARDANDO], proxima_tentativa_em__lte=agora)
    return (
        PreferenciaLembrete.objects.filter(
            ativa=True,
            participante__vinculo__bloqueado=False,
            participante__usuario__is_active=True,
            participante__usuario__groups__name=GRUPO,
        )
        .alias(hora=Cast(local, TimeField()), inicio_local=inicio_local)
        .annotate(data_local=Cast(local, DateField()), periodo=periodo)
        .filter(
            ~Exists(impedimentos),
            dias_semana__contains=[ExtractIsoWeekDay("data_local")],
            hora__gte=horario,
            inicio_local__lte=previsto,
        )
        .order_by("participante_id")
    )


@transaction.atomic
def reservar(agora: datetime, limite: int) -> list[int]:
    """A trava da preferência serializa despachos concorrentes, inclusive a primeira reserva."""
    agendas = agendadas(agora).select_for_update(of=("self",), skip_locked=True)[:limite]
    lote = []
    por_periodo = {}
    for agenda in agendas:
        lote.append(
            Lembrete(participante_id=agenda.participante_id, data_local=agenda.data_local, periodo=agenda.periodo)
        )
        por_periodo.setdefault((agenda.data_local, agenda.periodo), []).append(agenda.participante_id)
    if not lote:
        return []
    Lembrete.objects.bulk_create(lote, ignore_conflicts=True)
    filtro = Q()
    for (data, periodo), participantes in por_periodo.items():
        filtro |= Q(data_local=data, periodo=periodo, participante_id__in=participantes)
    pendentes = Lembrete.objects.select_for_update(skip_locked=True).filter(
        filtro,
        Q(proxima_tentativa_em__isnull=True) | Q(proxima_tentativa_em__lte=agora),
        estado__in=[Estado.RESERVADO, Estado.AGUARDANDO],
    )
    ids = list(pendentes.order_by("pk").values_list("pk", flat=True))
    Lembrete.objects.filter(pk__in=ids).update(estado=Estado.RESERVADO, proxima_tentativa_em=agora + RESERVA)
    return ids


def marcar_interrompidos(agora: datetime) -> None:
    """Reconcilia a intenção sem repetir uma chamada que o Telegram pode ter aceitado."""
    eventos = EventoTelegram.objects.filter(tipo=EventoTelegram.Tipo.LEMBRETE, direcao=EventoTelegram.Direcao.SAIDA)
    divergente = eventos.filter(chave_idempotencia=OuterRef("intencao")).exclude(resultado=Resultado.INCERTO)
    with transaction.atomic():
        lote = list(
            Lembrete.objects.select_for_update(of=("self",), skip_locked=True)
            .annotate(intencao=chave_agendada())
            .filter(
                Q(estado=Estado.ENVIANDO) | Q(Exists(divergente), estado=Estado.INCERTO),
                ultima_tentativa_em__lt=agora - timedelta(minutes=10),
            )
            .order_by("pk")[:LOTE]
        )
        if not lote:
            return
        por_chave = eventos.select_for_update().in_bulk(
            [item.intencao for item in lote], field_name="chave_idempotencia"
        )
        incertos = []
        esgotados = []
        retomar = []
        interrompidos = []
        for item in lote:
            evento = por_chave.get(item.intencao)
            if (
                not evento
                or evento.resultado in (Resultado.ENVIANDO, Resultado.INCERTO)
                or (
                    item.estado == Estado.INCERTO
                    and evento.resultado in (Resultado.PENDENTE, Resultado.FILA, Resultado.REPETIR)
                )
            ):
                item.estado = Estado.INCERTO
                incertos.append(item.pk)
                if evento and evento.resultado == Resultado.ENVIANDO:
                    interrompidos.append(evento.pk)
            elif evento.resultado == Resultado.ENVIADO:
                item.estado = Estado.ENVIADO
                item.enviado_em = evento.enviado_em
            elif evento.resultado in (Resultado.PENDENTE, Resultado.FILA, Resultado.REPETIR):
                # A chamada não começou ou a API confirmou uma recusa temporária.
                if item.tentativas >= MAX_TENTATIVAS:
                    item.estado = Estado.ESGOTADO
                    esgotados.append(item.pk)
                else:
                    item.estado = Estado.AGUARDANDO
                    item.proxima_tentativa_em = evento.proxima_tentativa_em or agora
                    retomar.append(evento.pk)
            else:
                item.estado = Estado.ENCERRADO
        eventos.filter(pk__in=interrompidos).update(
            resultado=Resultado.INCERTO,
            motivo="Envio interrompido",
            conteudo_temporario_cifrado="",
            id_arquivo_cifrado="",
            proxima_tentativa_em=None,
        )
        eventos.filter(
            chave_idempotencia__in=por_chave, resultado__in=[Resultado.PENDENTE, Resultado.FILA, Resultado.REPETIR]
        ).exclude(pk__in=retomar).update(
            resultado=Resultado.SUPRIMIDO,
            motivo="Reserva interrompida",
            conteudo_temporario_cifrado="",
            id_arquivo_cifrado="",
            proxima_tentativa_em=None,
        )
        Lembrete.objects.bulk_update(lote, ["estado", "enviado_em", "proxima_tentativa_em"])
    if esgotados:
        report_error("Falaê: tentativas de lembrete esgotadas.", {"lembretes": esgotados}, "error")
    if incertos:
        report_error(
            "Entrega de lembretes interrompida no Falaê.",
            {"operacao": "enviar_lembrete", "lembretes": incertos},
            "error",
        )


def despachar() -> int:
    """Enfileira apenas IDs. Se o RQ falhar, a reserva vence e o próximo ciclo recupera o lote."""
    agora = timezone.now()
    marcar_interrompidos(agora)
    if Piloto.atual().pausado:
        return 0
    invalidas = PreferenciaLembrete.objects.filter(ativa=True).exclude(fuso_horario__in=fusos_disponiveis()).count()
    if invalidas:
        report_error(
            "Agendas do Falaê ignoradas por fuso horário indisponível.",
            {"operacao": "despachar_lembretes", "agendas_invalidas": invalidas},
            "warning",
        )
    quantidade = 0
    try:
        fila = robo.fila("telegram")
        limite, cheia = capacidade("telegram", fila.count, LOTE, agendadas(agora))
        if limite > 0:
            for identificador in reservar(agora, limite):
                fila.enqueue(enviar, identificador, result_ttl=0)
                quantidade += 1
    except Exception as erro:
        raise FalhaDeFila(quantidade) from erro
    if cheia:
        raise FalhaDeFila(quantidade)
    return quantidade
