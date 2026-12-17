import json

from django.contrib import admin

from falae.models import ConversaTelegram, EventoTelegram, SolicitacaoVinculo, VinculoTelegram
from falae.robo.protecao import limpar

from .base import BUSCA_PARTICIPANTE, AdministracaoPiloto

BUSCA_TELEGRAM = ("=id_usuario_telegram", "=id_conversa_telegram")


@admin.register(VinculoTelegram)
class VinculoTelegramAdmin(AdministracaoPiloto):
    list_display = ("participante", "id_usuario_telegram", "id_conversa_telegram", "criado_em", "bloqueado")
    list_select_related = ("participante__usuario",)
    list_filter = ("bloqueado", "criado_em")
    search_fields = (*BUSCA_PARTICIPANTE, *BUSCA_TELEGRAM)


@admin.register(SolicitacaoVinculo)
class SolicitacaoVinculoAdmin(AdministracaoPiloto):
    list_display = (
        "id",
        "participante",
        "id_usuario_telegram",
        "id_conversa_telegram",
        "criada_em",
        "expira_em",
        "tentativas_incorretas",
        "concluida_em",
        "invalidada_em",
    )
    fields = (*list_display, "usada_em")
    list_select_related = ("participante__usuario",)
    list_filter = (
        "criada_em",
        ("concluida_em", admin.EmptyFieldListFilter),
        ("invalidada_em", admin.EmptyFieldListFilter),
    )
    search_fields = (*BUSCA_PARTICIPANTE, *BUSCA_TELEGRAM, "=id")


@admin.register(ConversaTelegram)
class ConversaTelegramAdmin(AdministracaoPiloto):
    list_display = (
        "id_usuario_telegram",
        "id_conversa_telegram",
        "aviso_em",
        "bloqueado",
        "bloqueada_em",
        "expurgo_pendente",
    )
    fields = (*list_display, "estado_em", "estado_update_id")
    list_filter = ("bloqueado", "expurgo_pendente", "aviso_em")
    search_fields = BUSCA_TELEGRAM


@admin.register(EventoTelegram)
class EventoTelegramAdmin(AdministracaoPiloto):
    list_per_page = 100
    list_display = (
        "recebido_em",
        "enviado_em",
        "id_usuario_telegram",
        "id_conversa_telegram",
        "direcao",
        "tipo",
        "edicao",
        "id_mensagem_telegram",
        "id_atualizacao_telegram",
        "resultado",
        "motivo_filtrado",
    )
    list_filter = ("direcao", "resultado", "edicao", "tipo")
    search_fields = (*BUSCA_TELEGRAM, "=id_mensagem_telegram", "=id_atualizacao_telegram", "=id_mensagem_respondida")
    search_help_text = "Informe o ID do usuário, da conversa, da mensagem ou da atualização no Telegram."
    fields = (
        *list_display,
        "robo",
        "id_mensagem_respondida",
        "evento_origem",
        "eh_orientacao",
        "inclui_aviso_privacidade",
        "alterado_em",
        "tentativas",
        "proxima_tentativa_em",
        "conteudo",
    )
    readonly_fields = fields
    ordering = ("recebido_em", "pk")

    @admin.display(description="Motivo")
    def motivo_filtrado(self, obj):
        return limpar(obj.motivo)

    @admin.display(description="Dados do evento")
    def conteudo(self, obj):
        return json.dumps(limpar(obj.dados), ensure_ascii=False, indent=2)
