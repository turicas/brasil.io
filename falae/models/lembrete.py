from datetime import time

from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import Q

BRASILIA = "America/Sao_Paulo"


def dias_uteis() -> list[int]:
    return [1, 2, 3, 4, 5]


class PreferenciaLembrete(models.Model):
    manha = models.TimeField(
        "Manhã",
        null=True,
        blank=True,
        default=time(9),
        help_text="Horário local do lembrete da manhã. Deixe em branco para não receber nesse período.",
    )
    tarde = models.TimeField(
        "Tarde",
        null=True,
        blank=True,
        help_text="Horário local do lembrete da tarde. Deixe em branco para não receber nesse período.",
    )
    noite = models.TimeField(
        "Noite",
        null=True,
        blank=True,
        default=time(20),
        help_text="Horário local do lembrete da noite. Deixe em branco para não receber nesse período.",
    )
    alterada_em = models.DateTimeField(
        "Alterada em",
        auto_now=True,
        null=False,
        help_text="Última alteração dos horários, dias ou ativação dos lembretes.",
    )
    participante = models.OneToOneField(
        "Participante",
        verbose_name="Participante",
        related_name="preferencia",
        on_delete=models.CASCADE,
        null=False,
        help_text="Pessoa que escolheu quando receber os lembretes.",
    )
    id = models.AutoField("ID", primary_key=True, null=False)
    ativa = models.BooleanField(
        "Lembretes ativos",
        default=True,
        null=False,
        help_text="Desativar os lembretes preserva os dias e horários escolhidos.",
    )
    fuso_horario = models.CharField(
        "Fuso horário",
        max_length=100,
        default=BRASILIA,
        null=False,
        help_text="Fuso usado para interpretar os horários de envio dos lembretes.",
    )
    dias_semana = ArrayField(
        models.PositiveSmallIntegerField(),
        verbose_name="Dias da semana",
        default=dias_uteis,
        null=False,
        help_text="Dias escolhidos para receber os lembretes, de segunda-feira (1) a domingo (7).",
    )

    class Meta:
        verbose_name = "Preferência de lembretes"
        verbose_name_plural = "Preferências de lembretes"
        ordering = ("participante_id",)
        constraints = [
            models.CheckConstraint(
                name="falae_agenda_valida",
                check=(
                    Q(dias_semana__contained_by=list(range(1, 8)))
                    & Q(manha__lt=time(12))
                    & Q(tarde__gte=time(12), tarde__lt=time(18))
                    & Q(noite__gte=time(18))
                    & (
                        Q(ativa=False)
                        | (
                            Q(dias_semana__len__gte=1)
                            & (Q(manha__isnull=False) | Q(tarde__isnull=False) | Q(noite__isnull=False))
                        )
                    )
                ),
            ),
        ]

    def __str__(self):
        return f"Preferências do participante {self.participante_id}"


class Pergunta(models.Model):
    id = models.AutoField("ID", primary_key=True, null=False)
    numero_catalogo_inicial = models.PositiveSmallIntegerField(
        "Número no catálogo inicial",
        null=True,
        unique=True,
        editable=False,
        help_text="Identifica a pergunta da carga inicial mesmo após uma edição no Admin.",
    )
    ativa = models.BooleanField(
        "Ativa",
        default=True,
        null=False,
        help_text="Desmarque para retirar a pergunta dos próximos sorteios sem alterar o histórico.",
    )
    texto = models.CharField(
        "Pergunta",
        max_length=500,
        unique=True,
        null=False,
        help_text="Escreva uma frase curta que incentive a fala espontânea, sem pedir nomes ou dados pessoais.",
    )

    class Meta:
        verbose_name = "Pergunta para lembrete"
        verbose_name_plural = "Perguntas para lembretes"
        ordering = ("texto",)

    def __str__(self):
        return self.texto


class Periodo(models.IntegerChoices):
    MANHA = 1, "Manhã"
    TARDE = 2, "Tarde"
    NOITE = 3, "Noite"


class Estado(models.IntegerChoices):
    RESERVADO = 1, "Reservado para a fila"
    AGUARDANDO = 7, "Aguardando nova tentativa"
    ENVIANDO = 2, "Enviando"
    ENVIADO = 3, "Enviado"
    ENCERRADO = 4, "Encerrado sem envio"
    INCERTO = 5, "Entrega incerta"
    ESGOTADO = 6, "Tentativas esgotadas"


class Lembrete(models.Model):
    Periodo = Periodo
    Estado = Estado

    proxima_tentativa_em = models.DateTimeField(
        "Próxima tentativa", null=True, help_text="Quando o agendador poderá retomar o envio deste lembrete."
    )
    criado_em = models.DateTimeField(
        "Criado em",
        auto_now_add=True,
        null=False,
        help_text="Quando a agenda reservou este período para o participante.",
    )
    ultima_tentativa_em = models.DateTimeField(
        "Última tentativa", null=True, help_text="Quando o executor iniciou a tentativa de envio mais recente."
    )
    enviado_em = models.DateTimeField(
        "Enviado em", null=True, help_text="Horário de envio do lembrete confirmado pelo Telegram."
    )
    participante = models.ForeignKey(
        "Participante",
        verbose_name="Participante",
        on_delete=models.CASCADE,
        related_name="lembretes",
        null=False,
        help_text="Pessoa a quem o lembrete se destina.",
    )
    data_local = models.DateField(
        "Data local", null=False, help_text="Dia do lembrete no fuso horário escolhido pelo participante."
    )
    id = models.AutoField("ID", primary_key=True, null=False)
    periodo = models.PositiveSmallIntegerField(
        "Período", choices=Periodo.choices, null=False, help_text="Turno do dia no fuso horário da pessoa."
    )
    estado = models.PositiveSmallIntegerField(
        "Situação",
        choices=Estado.choices,
        default=Estado.RESERVADO,
        null=False,
        help_text="Resultado da tentativa de envio ou etapa que ainda está pendente.",
    )
    tentativas = models.PositiveSmallIntegerField(
        "Tentativas", default=0, null=False, help_text="Quantidade de vezes que o robô tentou enviar este lembrete."
    )
    texto = models.TextField(
        "Texto do lembrete",
        blank=True,
        null=False,
        help_text="Convite preparado para envio e reutilizado em novas tentativas.",
    )

    class Meta:
        verbose_name = "Lembrete"
        verbose_name_plural = "Lembretes"
        ordering = ("-data_local", "-periodo")
        indexes = [
            # A reconciliação verifica apenas envios em andamento ou sem confirmação.
            models.Index(
                fields=["id"], condition=Q(estado__in=[Estado.ENVIANDO, Estado.INCERTO]), name="falae_lembrete_pendente"
            ),
        ]
        constraints = [
            models.CheckConstraint(check=Q(periodo__in=Periodo.values), name="falae_lembrete_periodo"),
            models.CheckConstraint(check=Q(estado__in=Estado.values), name="falae_lembrete_estado"),
            models.UniqueConstraint(fields=("participante", "data_local", "periodo"), name="falae_lembrete_unico"),
        ]

    def __str__(self):
        return f"Lembrete {self.pk}: {self.data_local} ({self.get_periodo_display()})"


class Sugestao(models.Model):
    evento = models.OneToOneField(
        "EventoTelegram",
        verbose_name="Mensagem do robô",
        primary_key=True,
        related_name="sugestao",
        on_delete=models.CASCADE,
        null=False,
        help_text="Envio em que o robô responde ao pedido de uma ideia de assunto.",
    )
    pergunta = models.ForeignKey(
        Pergunta,
        verbose_name="Pergunta",
        on_delete=models.PROTECT,
        null=False,
        help_text="Item do catálogo sorteado para o participante.",
    )
    ciclo = models.PositiveSmallIntegerField(
        "Rodada", null=False, help_text="Número da rodada individual em que a pergunta foi sorteada."
    )
    texto = models.CharField(
        "Texto sorteado",
        max_length=500,
        null=False,
        help_text="Frase escolhida para este envio, preservada mesmo após uma edição no catálogo.",
    )

    class Meta:
        verbose_name = "Sugestão de assunto"
        verbose_name_plural = "Sugestões de assuntos"
        ordering = ("-evento_id",)

    def __str__(self):
        return f"Sugestão da pergunta {self.pergunta_id} no evento {self.evento_id}"
