from datetime import datetime

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.utils import timezone

from falae.acesso import esta_convidado
from falae.catalogo import PAISES, UF


class Piloto(models.Model):
    alterado_em = models.DateTimeField(
        "Última alteração", auto_now=True, null=False, help_text="Quando a equipe salvou a configuração do piloto."
    )
    aberto_desde = models.DateTimeField(
        "Aberto desde",
        null=True,
        editable=False,
        help_text="Início do período atual de coleta. Fica em branco durante a pausa.",
    )
    id = models.PositiveSmallIntegerField("ID", primary_key=True, editable=False, null=False)
    pausado = models.BooleanField(
        "Coleta pausada",
        default=True,
        null=False,
        help_text="Marque para suspender novas contribuições e lembretes. Os participantes ainda podem consultar e excluir os próprios áudios.",
    )

    class Meta:
        verbose_name = "Piloto"
        verbose_name_plural = "Controle do piloto"
        ordering = ("pk",)
        constraints = [models.CheckConstraint(check=models.Q(id=1), name="falae_piloto_unico")]

    def __str__(self):
        return "Coleta pausada" if self.pausado else "Coleta aberta"

    @classmethod
    def atual(cls) -> "Piloto":
        return cls.objects.first() or cls(pk=1)

    def clean(self):
        if not self.pausado and not CondicoesParticipacao.vigente():
            raise ValidationError("Publique os combinados antes de abrir a coleta.")

    @transaction.atomic
    def save(self, *args, **kwargs):
        self.pk = 1
        anterior = Piloto.objects.select_for_update().first()
        self.clean()
        if self.pausado:
            self.aberto_desde = None
        elif anterior and not anterior.pausado:
            self.aberto_desde = anterior.aberto_desde
        else:
            self.aberto_desde = timezone.now()
        if kwargs.get("update_fields"):
            kwargs["update_fields"] = {"pausado", "aberto_desde", "alterado_em"}
        super().save(*args, **kwargs)


class CondicoesParticipacao(models.Model):
    publicada_em = models.DateTimeField(
        "Publicada em",
        null=True,
        editable=False,
        unique=True,
        help_text="A versão fica disponível para leitura e aceite após a publicação.",
    )
    publicada_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Publicada por",
        on_delete=models.PROTECT,
        null=True,
        editable=False,
        help_text="Conta que publicou esta versão no Admin.",
    )
    id = models.AutoField("ID", primary_key=True, null=False)
    exige_aceite = models.BooleanField(
        "Exige novo aceite",
        null=True,
        help_text="Indica se quem aceitou uma versão anterior precisa concordar novamente para continuar contribuindo.",
    )
    texto = models.TextField(
        "Combinados", null=False, help_text='Para criar uma lista, comece cada item com "- ". Não use HTML.'
    )

    class Meta:
        verbose_name = "Versão dos combinados"
        verbose_name_plural = "Combinados"
        ordering = ("-publicada_em", "-pk")
        constraints = [
            models.CheckConstraint(
                check=models.Q(publicada_em__isnull=True)
                | models.Q(publicada_por__isnull=False, exige_aceite__isnull=False),
                name="falae_publicacao_completa",
            )
        ]

    def __str__(self):
        return f"Versão {self.pk}" if self.publicada_em else f"Rascunho {self.pk}"

    @classmethod
    def vigente(cls) -> "CondicoesParticipacao | None":
        return cls.objects.filter(publicada_em__isnull=False).first()

    @transaction.atomic
    def publicar(self, usuario) -> None:
        if not usuario.is_active or not usuario.is_superuser:
            raise PermissionDenied
        if not self.texto.strip() or self.exige_aceite is None:
            raise ValidationError("Preencha os combinados e indique se o aceite precisa ser renovado.")
        Piloto.objects.select_for_update().get_or_create(pk=1)
        self.publicada_por = usuario
        self.publicada_em = timezone.now()
        self.save()

    def _exigir_rascunho(self):
        if (
            self.pk
            and CondicoesParticipacao.objects.select_for_update()
            .filter(pk=self.pk, publicada_em__isnull=False)
            .exists()
        ):
            raise ValidationError("Não é possível editar nem excluir uma versão publicada.")

    @transaction.atomic
    def save(self, *args, **kwargs):
        self._exigir_rascunho()
        super().save(*args, **kwargs)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        self._exigir_rascunho()
        return super().delete(*args, **kwargs)


class Participante(models.Model):
    maioridade_em = models.DateTimeField(
        "Declaração de maioridade", null=False, help_text="Quando a pessoa declarou que já tinha 18 anos completos."
    )
    ingresso_em = models.DateTimeField(
        "Ingresso no piloto",
        default=timezone.now,
        editable=False,
        null=False,
        help_text="Quando a conta iniciou a participação, antes do preenchimento do perfil.",
    )
    usuario = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        verbose_name="Conta no Brasil.IO",
        on_delete=models.PROTECT,
        related_name="participante_falae",
        null=False,
        help_text="Conta convidada pelo grupo Falaê no Django Admin.",
    )
    id = models.AutoField("ID", primary_key=True, null=False)

    class Meta:
        verbose_name = "Participante"
        verbose_name_plural = "Participantes"
        ordering = ("-ingresso_em", "-pk")

    def __str__(self):
        usuario = self._meta.get_field("usuario").get_cached_value(self, default=None)
        if usuario is not None and usuario.USERNAME_FIELD not in usuario.get_deferred_fields():
            return usuario.get_username()
        return f"Participante {self.pk}"

    def aceite_valido(self) -> bool:
        obrigatoria = CondicoesParticipacao.objects.filter(publicada_em__isnull=False, exige_aceite=True).first()
        aceites = self.aceites.filter(condicoes__publicada_em__isnull=False)
        if obrigatoria:
            aceites = aceites.filter(condicoes__publicada_em__gte=obrigatoria.publicada_em)
        return aceites.exists()

    def perfil_em(self, instante: datetime) -> "Perfil | None":
        """O Telegram informa segundos inteiros. Uma edição posterior no segundo não vale para esse envio."""
        return self.perfis.filter(criado_em__lte=instante.replace(microsecond=0)).first()

    def pode_contribuir(self) -> bool:
        return bool(
            self.maioridade_em
            and esta_convidado(self.usuario)
            and not Piloto.atual().pausado
            and self.aceite_valido()
            and self.perfis.exists()
        )

    @transaction.atomic
    def registrar_perfil(self, *, request, **dados) -> tuple["Perfil", bool]:
        if request.user.pk != self.usuario_id:
            raise PermissionDenied
        aberto = Piloto.objects.select_for_update().filter(pk=1, pausado=False).exists()
        if not Participante.objects.select_for_update().filter(pk=self.pk).exists() or not esta_convidado(request.user):
            raise PermissionDenied
        anterior = self.perfis.first()
        if (not anterior and not aberto) or not self.aceite_valido():
            raise PermissionDenied
        perfil = Perfil(participante=self, versao=anterior.versao + 1 if anterior else 1, **dados)
        perfil.validar_dados()
        if anterior and all(getattr(anterior, campo) == getattr(perfil, campo) for campo in Perfil.CAMPOS):
            return anterior, False
        perfil.save()
        return perfil, True


class Aceite(models.Model):
    criado_em = models.DateTimeField(
        "Aceite registrado em",
        default=timezone.now,
        editable=False,
        null=False,
        help_text="Quando o participante confirmou que concorda com esta versão dos combinados.",
    )
    participante = models.ForeignKey(
        Participante,
        verbose_name="Participante",
        on_delete=models.CASCADE,
        related_name="aceites",
        null=False,
        help_text="Pessoa que aceitou as condições de participação.",
    )
    condicoes = models.ForeignKey(
        CondicoesParticipacao,
        verbose_name="Versão dos combinados",
        on_delete=models.PROTECT,
        null=False,
        help_text="Texto apresentado ao participante no momento do aceite.",
    )
    id = models.AutoField("ID", primary_key=True, null=False)
    ip_origem = models.GenericIPAddressField(
        "IP de origem",
        null=False,
        help_text="IP registrado no momento do aceite. A origem dos cabeçalhos depende da configuração da rede.",
    )

    class Meta:
        verbose_name = "Aceite"
        verbose_name_plural = "Aceites"
        ordering = ("-criado_em", "-pk")
        constraints = [models.UniqueConstraint(fields=["participante", "condicoes"], name="falae_aceite_unico")]

    def __str__(self):
        return f"Aceite {self.pk}"

    def save(self, *args, **kwargs):
        if not self._state.adding or self.condicoes.publicada_em is None:
            raise ValidationError("O aceite deve ser novo e se referir a uma versão publicada.")
        kwargs["force_insert"] = True
        super().save(*args, **kwargs)


class Sexo(models.IntegerChoices):
    FEMININO = 1, "Feminino"
    MASCULINO = 2, "Masculino"


class Perfil(models.Model):
    Sexo = Sexo

    CAMPOS = ("pais", "uf", "municipio", "ano_nascimento", "sexo")
    criado_em = models.DateTimeField(
        "Criado em",
        default=timezone.now,
        editable=False,
        null=False,
        help_text="Quando esta versão do perfil entrou em vigor.",
    )
    participante = models.ForeignKey(
        Participante,
        verbose_name="Participante",
        on_delete=models.CASCADE,
        related_name="perfis",
        null=False,
        help_text="Pessoa que informou os dados deste perfil de fala.",
    )
    versao = models.PositiveIntegerField(
        "Versão",
        null=False,
        help_text="Número sequencial do perfil desta pessoa. Uma alteração não sobrescreve a versão anterior.",
    )
    id = models.AutoField("ID", primary_key=True, null=False)
    ano_nascimento = models.PositiveSmallIntegerField(
        "Ano de nascimento", null=False, help_text="Ano informado pela pessoa, sem o dia e o mês de nascimento."
    )
    sexo = models.PositiveSmallIntegerField(
        "Sexo biológico",
        choices=Sexo.choices,
        null=False,
        help_text="Informação declarada pela pessoa no formulário do piloto.",
    )
    pais = models.CharField(
        "País",
        max_length=2,
        choices=PAISES,
        null=False,
        help_text="País com cujo sotaque a pessoa mais se identifica, não necessariamente onde nasceu ou mora.",
    )
    uf = models.CharField(
        "Estado (UF)",
        max_length=2,
        choices=UF.choices,
        blank=True,
        null=False,
        help_text="Estado de referência do sotaque. Fica em branco para localidades fora do Brasil.",
    )
    municipio = models.CharField(
        "Município",
        max_length=200,
        null=False,
        help_text="Município ou localidade de referência do sotaque, com a grafia informada pela pessoa.",
    )

    class Meta:
        verbose_name = "Perfil de fala"
        verbose_name_plural = "Perfis de fala"
        ordering = ("-versao",)
        constraints = [
            models.UniqueConstraint(fields=["participante", "versao"], name="falae_perfil_versao_unica"),
            models.CheckConstraint(
                check=models.Q(pais="BR", uf__in=UF.values) | (~models.Q(pais="BR") & models.Q(uf="")),
                name="falae_perfil_pais_uf",
            ),
            models.CheckConstraint(check=models.Q(sexo__in=Sexo.values), name="falae_perfil_sexo"),
        ]

    def __str__(self):
        return f"Perfil {self.participante_id}, versão {self.versao}"

    def clean(self):
        self.municipio = (self.municipio or "").strip()
        erros = {}
        if not self.municipio:
            erros["municipio"] = "Informe o município ou a localidade."
        if self.pais == "BR" and not self.uf:
            erros["uf"] = "Escolha um estado brasileiro."
        elif self.pais != "BR" and self.uf:
            erros["uf"] = 'Selecione "Fora do Brasil" para este país.'
        ano = timezone.localdate().year
        if isinstance(self.ano_nascimento, int) and not ano - 110 <= self.ano_nascimento <= ano - 18:
            erros["ano_nascimento"] = f"Informe um ano entre {ano - 110} e {ano - 18}."
        if erros:
            raise ValidationError(erros)

    def validar_dados(self):
        self.full_clean(exclude=["participante"], validate_unique=False, validate_constraints=False)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("Para editar o perfil, registre uma nova versão.")
        self.validar_dados()
        kwargs["force_insert"] = True
        super().save(*args, **kwargs)
