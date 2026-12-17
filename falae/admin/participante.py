from django.contrib import admin

from falae.models import Participante

from .base import AdministracaoPiloto
from .estatistica import EstatisticaMixin


@admin.register(Participante)
class ParticipanteAdmin(EstatisticaMixin, AdministracaoPiloto):
    list_display = ("id", "usuario", "maioridade_em", "ingresso_em")
    list_select_related = ("usuario",)
    list_filter = ("ingresso_em", "usuario__is_active")
    search_fields = ("usuario__username", "=id", "=vinculo__id_usuario_telegram")
