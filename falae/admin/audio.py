from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db.models import Case, Value, When
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.html import format_html
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from falae.audio.rejeicao import rejeitar
from falae.audio.reproducao import reproduzir
from falae.models import Audio, Marco, Rejeicao
from falae.templatetags.tempo_falae import duracao

from .base import BUSCA_PARTICIPANTE, AdministracaoPiloto


class FormularioRejeicao(forms.Form):
    motivo = forms.CharField(
        label="Motivo da rejeição",
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 4, "cols": 32, "aria-describedby": "ajuda-motivo"}),
        help_text="O motivo é interno. Não transcreva dados pessoais.",
    )


class SituacaoFiltro(admin.SimpleListFilter):
    title = "Situação"
    parameter_name = "situacao"

    def lookups(self, request, model_admin):
        return [*Audio.Estado.choices, ("rejeitada", "Rejeitada")]

    def queryset(self, request, queryset):
        if self.value() == "rejeitada":
            return queryset.armazenadas().filter(rejeicao__isnull=False)
        if self.value() == str(Audio.Estado.DISPONIVEL):
            return queryset.disponiveis()
        if self.value() in {str(estado) for estado in Audio.Estado.values}:
            return queryset.filter(estado=self.value())
        return queryset


@admin.register(Audio)
class AudioAdmin(AdministracaoPiloto):
    list_display = ("id", "titular", "enviado_em", "tempo", "situacao", "reproducao")
    list_select_related = ("participante__usuario", "rejeicao")
    list_filter = (SituacaoFiltro, "enviado_em", "perfil__sexo", "perfil__ano_nascimento", "perfil__pais", "perfil__uf")
    search_fields = (*BUSCA_PARTICIPANTE, "=evento__id_usuario_telegram")
    search_help_text = "Informe o nome de usuário no Brasil.IO ou o ID do participante ou do Telegram."
    fields = (
        "id",
        "participante",
        "evento",
        "perfil",
        "enviado_em",
        "duracao_ms",
        "tamanho_bytes",
        "tipo_midia",
        "situacao",
        "avaliacao",
        "reservado_em",
        "disponibilizado_em",
        "exclusao_solicitada_em",
        "excluido_em",
        "tentativas_exclusao",
        "proxima_tentativa_exclusao_em",
        "mensagem_confirmacao",
        "lembrete",
        "pergunta_original",
        "intervalo",
    )
    readonly_fields = fields

    @admin.display(description="Tempo desde o lembrete")
    def intervalo(self, obj):
        if obj.lembrete_id and obj.lembrete.enviado_em:
            intervalo = obj.enviado_em - obj.lembrete.enviado_em.replace(microsecond=0)
            return duracao(max(0, int(intervalo.total_seconds() * 1000)))

    @admin.display(description="Participante", ordering="participante__usuario__username")
    def titular(self, obj):
        return obj.participante.usuario.get_username()

    @admin.display(description="Duração", ordering="duracao_ms")
    def tempo(self, obj):
        return duracao(obj.duracao_ms)

    @admin.display(
        description="Situação",
        ordering=Case(
            When(estado=Audio.Estado.DISPONIVEL, rejeicao__isnull=False, then=Value("Rejeitada")),
            *(When(estado=estado, then=Value(rotulo)) for estado, rotulo in Audio.Estado.choices),
        ),
    )
    def situacao(self, obj):
        if obj.estado == Audio.Estado.DISPONIVEL and hasattr(obj, "rejeicao"):
            return "Rejeitada"
        return obj.get_estado_display()

    @admin.display(description="Avaliação")
    def avaliacao(self, obj):
        if hasattr(obj, "rejeicao"):
            decisao = obj.rejeicao
            return format_html(
                "Rejeitada por {} em {}. Motivo: {}",
                decisao.rejeitada_por,
                timezone.localtime(decisao.criada_em).strftime("%d/%m/%Y %H:%M"),
                decisao.motivo,
            )
        if obj.estado == Audio.Estado.DISPONIVEL:
            return format_html(
                '<a href="{}">Rejeitar gravação</a>', reverse("admin:falae_audio_rejeitar", args=[obj.pk])
            )

    @admin.display(description="Reprodução")
    def reproducao(self, obj):
        if obj.estado == Audio.Estado.DISPONIVEL and not hasattr(obj, "rejeicao"):
            return format_html('<a href="{}">Ouvir</a>', reverse("admin:falae_audio_ouvir", args=[obj.pk]))

    def get_urls(self):
        return [
            path("<int:pk>/rejeitar/", self.admin_site.admin_view(self.rejeitar), name="falae_audio_rejeitar"),
            path("<int:pk>/ouvir/", self.admin_site.admin_view(self.ouvir), name="falae_audio_ouvir"),
        ] + super().get_urls()

    @method_decorator(require_safe)
    def ouvir(self, request, pk):
        if not request.user.is_superuser:
            raise PermissionDenied
        return reproduzir(request, Audio.objects.all(), pk)

    @method_decorator(sensitive_post_parameters("motivo"))
    @method_decorator(require_http_methods(["GET", "POST"]))
    def rejeitar(self, request, pk):
        if not request.user.is_superuser:
            raise PermissionDenied
        gravacao = get_object_or_404(Audio.objects.disponiveis().select_related("participante__usuario"), pk=pk)
        form = FormularioRejeicao(request.POST if request.method == "POST" else None)
        if form.is_valid():
            rejeitar(gravacao, request.user, form.cleaned_data["motivo"])
            messages.success(request, "Gravação rejeitada. Os totais foram atualizados e o arquivo foi mantido.")
            return redirect("admin:falae_audio_change", pk)
        contexto = {
            **self.admin_site.each_context(request),
            "title": "Rejeitar gravação",
            "gravacao": gravacao,
            "form": form,
        }
        return render(request, "admin/falae/audio/rejeitar.html", contexto)


@admin.register(Rejeicao)
class RejeicaoAdmin(AdministracaoPiloto):
    list_display = ("audio", "titular", "criada_em", "rejeitada_por")
    list_select_related = ("audio__participante__usuario", "rejeitada_por")
    list_filter = ("criada_em",)
    search_fields = ("=audio__id", "audio__participante__usuario__username", "rejeitada_por__username")

    @admin.display(description="Participante", ordering="audio__participante__usuario__username")
    def titular(self, obj):
        return obj.audio.participante


@admin.register(Marco)
class MarcoAdmin(AdministracaoPiloto):
    list_display = ("participante", "tempo", "atingido_em")
    list_select_related = ("participante__usuario",)
    list_filter = ("limite_ms", "atingido_em")
    search_fields = BUSCA_PARTICIPANTE

    @admin.display(description="Tempo acumulado", ordering="limite_ms")
    def tempo(self, obj):
        return duracao(obj.limite_ms)
