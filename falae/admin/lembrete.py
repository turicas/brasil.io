from django.contrib import admin

from falae.models import Lembrete, Pergunta, PreferenciaLembrete, Sugestao

from .base import BUSCA_PARTICIPANTE, AdministracaoPiloto


@admin.register(Pergunta)
class PerguntaAdmin(AdministracaoPiloto):
    list_display = ("texto", "numero_catalogo_inicial", "ativa")
    list_filter = ("ativa",)
    search_fields = ("texto", "=numero_catalogo_inicial")
    fields = ("texto", "ativa")

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(PreferenciaLembrete)
class PreferenciaLembreteAdmin(AdministracaoPiloto):
    list_display = ("participante", "ativa", "fuso_horario", "dias_semana", "manha", "tarde", "noite", "alterada_em")
    list_select_related = ("participante__usuario",)
    list_filter = ("ativa", "fuso_horario")
    search_fields = BUSCA_PARTICIPANTE


@admin.register(Lembrete)
class LembreteAdmin(AdministracaoPiloto):
    list_display = ("participante", "data_local", "periodo", "estado", "tentativas", "enviado_em")
    fields = (*list_display, "criado_em", "ultima_tentativa_em", "proxima_tentativa_em", "texto")
    list_select_related = ("participante__usuario",)
    list_filter = ("estado", "periodo", "data_local")
    search_fields = BUSCA_PARTICIPANTE


@admin.register(Sugestao)
class SugestaoAdmin(AdministracaoPiloto):
    list_display = ("evento", "usuario", "ciclo", "texto")
    list_select_related = ("evento",)
    list_filter = ("ciclo", "evento__resultado")
    search_fields = (
        "=evento__id_usuario_telegram",
        "=evento__id_conversa_telegram",
        "=evento__id_mensagem_telegram",
        "texto",
    )

    @admin.display(description="ID no Telegram", ordering="evento__id_usuario_telegram")
    def usuario(self, obj):
        return obj.evento.id_usuario_telegram
