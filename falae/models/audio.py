from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Gravacoes(models.QuerySet):
    def armazenadas(self):
        """Inclui as rejeitadas para que o titular também possa excluí-las."""
        return self.filter(estado=Audio.Estado.DISPONIVEL)

    def disponiveis(self):
        return self.armazenadas().filter(rejeicao__isnull=True)


class Estado(models.IntegerChoices):
    RESERVADO = 1, "Reservado"
    DISPONIVEL = 2, "Disponível"
    EXCLUSAO_PENDENTE = 3, "Exclusão pendente"
    EXCLUIDO = 4, "Excluído"


class Audio(models.Model):
    Estado = Estado

    enviado_em = models.DateTimeField(
        "Enviado em",
        null=False,
        help_text="Horário de envio da mensagem de voz no Telegram, usado para identificar o perfil e o lembrete da época.",
    )
    reservado_em = models.DateTimeField(
        "Reservado em",
        default=timezone.now,
        null=False,
        help_text="Início da transferência mais recente. Reservas abandonadas são encaminhadas para remoção.",
    )
    disponibilizado_em = models.DateTimeField(
        "Disponibilizado em",
        null=True,
        blank=True,
        help_text="Quando o arquivo passou na validação e ficou disponível para reprodução.",
    )
    exclusao_solicitada_em = models.DateTimeField(
        "Exclusão solicitada em",
        null=True,
        blank=True,
        help_text="O acesso ao áudio é suspenso antes da remoção do arquivo.",
    )
    excluido_em = models.DateTimeField(
        "Excluído em",
        null=True,
        blank=True,
        help_text="Preenchido após a confirmação da remoção do arquivo e de suas versões.",
    )
    proxima_tentativa_exclusao_em = models.DateTimeField(
        "Próxima tentativa de exclusão",
        null=True,
        blank=True,
        help_text="Horário a partir do qual a fila pode tentar remover o arquivo novamente.",
    )
    participante = models.ForeignKey(
        "Participante",
        verbose_name="Participante",
        related_name="audios",
        on_delete=models.PROTECT,
        null=False,
        help_text="Pessoa que enviou a mensagem de voz pelo Telegram.",
    )
    evento = models.OneToOneField(
        "EventoTelegram",
        verbose_name="Mensagem de origem",
        on_delete=models.PROTECT,
        null=False,
        help_text="Registro da mensagem recebida pelo robô que deu origem ao áudio.",
    )
    perfil = models.ForeignKey(
        "Perfil",
        verbose_name="Perfil no envio",
        on_delete=models.PROTECT,
        null=False,
        help_text="Versão do perfil de fala em vigor quando a pessoa enviou o áudio.",
    )
    lembrete = models.ForeignKey(
        "Lembrete",
        verbose_name="Último lembrete",
        related_name="audios",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        editable=False,
        help_text="Último convite entregue antes do áudio, mesmo que a pessoa tenha respondido a outra mensagem.",
    )
    duracao_ms = models.PositiveIntegerField(
        "Duração (ms)", null=False, help_text="Duração total do áudio em milissegundos, incluindo as pausas."
    )
    tamanho_bytes = models.PositiveIntegerField(
        "Tamanho (bytes)", null=False, help_text="Tamanho do arquivo original baixado do Telegram."
    )
    id = models.AutoField("ID", primary_key=True, null=False)
    estado = models.PositiveSmallIntegerField(
        "Situação do arquivo",
        choices=Estado.choices,
        default=Estado.RESERVADO,
        null=False,
        help_text="Indica se a transferência ou a exclusão ainda está em andamento.",
    )
    tentativas_exclusao = models.PositiveSmallIntegerField(
        "Falhas na exclusão",
        default=0,
        null=False,
        help_text="Quantidade de tentativas de remoção do arquivo que falharam.",
    )
    hash_calculado = models.CharField(
        "Hash SHA-256",
        max_length=64,
        null=False,
        help_text="Calculado sobre o arquivo original para detectar envios idênticos da mesma pessoa.",
    )
    tipo_midia = models.CharField(
        "Tipo de mídia",
        max_length=32,
        default="audio/ogg",
        null=False,
        help_text="Formato do arquivo identificado pela aplicação, em notação MIME.",
    )
    chave_arquivo = models.CharField(
        "Chave do arquivo",
        max_length=64,
        blank=True,
        null=False,
        help_text="Identifica o objeto privado no armazenamento até a confirmação da exclusão.",
    )
    mensagem_confirmacao = models.TextField(
        "Mensagem de confirmação",
        blank=True,
        null=False,
        help_text="Texto preparado para o participante quando o áudio foi aceito, com o total acumulado naquele momento.",
    )
    pergunta_original = models.TextField(
        "Pergunta original",
        blank=True,
        editable=False,
        null=False,
        help_text="Última sugestão entregue entre o lembrete e o áudio. Fica em branco se não houve sugestão.",
    )

    objects = Gravacoes.as_manager()

    class Meta:
        verbose_name = "Áudio"
        verbose_name_plural = "Áudios"
        ordering = ["-enviado_em", "-pk"]
        indexes = [
            models.Index(fields=["enviado_em", "id"]),
            # O despacho procura reservas e exclusões por ID, mesmo quando não há trabalho.
            models.Index(
                fields=["id"],
                condition=Q(estado__in=[Estado.RESERVADO, Estado.EXCLUSAO_PENDENTE]),
                name="falae_audio_pendente",
            ),
        ]
        constraints = [
            models.CheckConstraint(check=Q(estado__in=Estado.values), name="falae_audio_estado"),
            models.UniqueConstraint(
                fields=["participante", "hash_calculado"],
                condition=Q(estado__in=[Estado.RESERVADO, Estado.DISPONIVEL]),
                name="falae_audio_ativo_unico",
            ),
            models.UniqueConstraint(
                fields=["chave_arquivo"], condition=~Q(chave_arquivo=""), name="falae_audio_chave_unica"
            ),
        ]

    def __str__(self):
        return f"Gravação {self.pk}"

    def clean(self):
        super().clean()
        if self.perfil_id and self.perfil.participante_id != self.participante_id:
            raise ValidationError({"perfil": "A versão do perfil precisa ser da pessoa que enviou o áudio."})
        if self.lembrete_id and self.lembrete.participante_id != self.participante_id:
            raise ValidationError({"lembrete": "O lembrete precisa pertencer ao mesmo participante da gravação."})

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)


class Rejeicao(models.Model):
    criada_em = models.DateTimeField(
        "Rejeitada em",
        default=timezone.now,
        editable=False,
        null=False,
        help_text="Quando a equipe retirou o áudio da coleta.",
    )
    audio = models.OneToOneField(
        Audio,
        verbose_name="Áudio",
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="rejeicao",
        null=False,
        help_text="Gravação retirada da reprodução e dos totais, ainda disponível para exclusão pelo titular.",
    )
    rejeitada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Rejeitada por",
        on_delete=models.PROTECT,
        null=False,
        help_text="Conta que registrou a rejeição no Admin.",
    )
    motivo = models.CharField(
        "Motivo",
        max_length=500,
        null=False,
        help_text="Explique por que o áudio saiu da coleta, sem transcrever dados pessoais.",
    )

    class Meta:
        verbose_name = "Rejeição"
        verbose_name_plural = "Rejeições"
        ordering = ["-criada_em", "-pk"]
        constraints = [models.CheckConstraint(check=~Q(motivo=""), name="falae_rejeicao_com_motivo")]

    def __str__(self):
        return f"Rejeição da gravação {self.audio_id}"


class Marco(models.Model):
    atingido_em = models.DateTimeField(
        "Atingido em",
        default=timezone.now,
        null=False,
        help_text="Quando o participante alcançou este tempo acumulado pela primeira vez.",
    )
    participante = models.ForeignKey(
        "Participante",
        verbose_name="Participante",
        related_name="marcos",
        on_delete=models.PROTECT,
        null=False,
        help_text="Pessoa que atingiu o marco de contribuição.",
    )
    limite_ms = models.PositiveIntegerField(
        "Tempo acumulado (ms)",
        null=False,
        help_text="Duração total em milissegundos que dá direito à mensagem comemorativa.",
    )
    id = models.AutoField("ID", primary_key=True, null=False)

    class Meta:
        verbose_name = "Marco"
        verbose_name_plural = "Marcos"
        ordering = ["limite_ms"]
        constraints = [models.UniqueConstraint(fields=["participante", "limite_ms"], name="falae_marco_unico")]

    def __str__(self):
        return f"Marco de {self.limite_ms} ms do participante {self.participante_id}"
