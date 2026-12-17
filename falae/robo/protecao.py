import base64
import hashlib
import hmac
import re

from cryptography.fernet import Fernet
from django.conf import settings

from falae import sigilo
from falae.models.conversa import Tipo


def id_robo() -> str:
    prefixo, separador, _ = settings.FALAE_TELEGRAM_BOT_TOKEN.partition(":")
    if separador and prefixo.isascii() and prefixo.isdigit():
        return prefixo
    return settings.FALAE_TELEGRAM_BOT_USERNAME


def calcular_hmac(escopo: str, valor: str) -> str:
    """Separa os identificadores de vínculo dos códigos de confirmação."""
    return hmac.new(settings.SECRET_KEY.encode(), f"falae:{escopo}:{valor}".encode(), hashlib.sha256).hexdigest()


def _cifra() -> Fernet:
    chave = hmac.digest(settings.FALAE_FERNET_KEY.encode(), b"falae:temporario:v1", "sha256")
    return Fernet(base64.urlsafe_b64encode(chave))


def cifrar(valor: str) -> str:
    return _cifra().encrypt(valor.encode()).decode()


def decifrar(valor: str) -> str:
    return _cifra().decrypt(valor).decode()


# Uma resposta pode incluir a própria mensagem recebida e citações de outros envios.
OMITIR = {
    "token",
    "secret_token",
    "bot_token",
    "password",
    "file_id",
    "file_unique_id",
    "file_path",
    "url",
    "thumbnail_url",
    "callback_data",
    "invite_link",
    "phone_number",
    "vcard",
    "quote",
    "external_reply",
    "pinned_message",
    "passport_data",
    "personal_chat",
    "location",
    "venue",
    "contact",
    "poll",
    "story",
    "reply_to_story",
    "paid_media",
    "dice",
    "game",
    "invoice",
    "successful_payment",
    "web_app_data",
    "link_preview_options",
    "caption_entities",
}
ARQUIVOS = {
    "voice": Tipo.VOZ,
    "audio": Tipo.AUDIO,
    "document": Tipo.DOCUMENTO,
    "video": Tipo.VIDEO,
    "video_note": Tipo.MENSAGEM_VIDEO,
    "animation": Tipo.ANIMACAO,
    "photo": Tipo.FOTO,
    "sticker": Tipo.FIGURINHA,
}
METADADOS = {"duration", "file_size", "width", "height", "length"}
# Novos tipos de mídia do Telegram não devem entrar automaticamente no histórico.
CAMPOS_MENSAGEM = {
    "message_id",
    "date",
    "edit_date",
    "chat",
    "from",
    "text",
    "caption",
    *ARQUIVOS,
}
CAMPOS_PERFIL = {"id", "type", "is_bot", "first_name", "last_name", "username", "language_code", "is_premium"}
SEGREDOS = re.compile(
    r"(/start(?:@\w+)?\s+(?!-\s)|[?&]start=)\S+|"
    r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{43}(?![A-Za-z0-9_-])|(?<!\d)\d{6}(?!\d)",
    re.I,
)


def _metadados(arquivo):
    if isinstance(arquivo, list):
        return [_metadados(item) for item in arquivo]
    if not isinstance(arquivo, dict):
        return {}
    return {chave: valor for chave, valor in arquivo.items() if chave in METADADOS and type(valor) is int}


def _campo_seguro(chave, item):
    if chave in ARQUIVOS:
        return _metadados(item)
    if chave in ("chat", "from") and isinstance(item, dict):
        return {
            campo: limpar(valor)
            for campo, valor in item.items()
            if campo in CAMPOS_PERFIL and isinstance(valor, (str, bool, int))
        }
    return limpar(item)


def limpar(valor):
    if isinstance(valor, dict):
        mensagem = "message_id" in valor
        return {
            chave: _campo_seguro(chave, item)
            for chave, item in valor.items()
            if chave not in OMITIR and (not mensagem or chave in CAMPOS_MENSAGEM)
        }
    if isinstance(valor, list):
        return [limpar(item) for item in valor]
    if isinstance(valor, str):
        if sigilo.sensivel(valor):
            return "[removido]"
        return SEGREDOS.sub("[removido]", valor)
    return valor


def resposta_segura(resposta: dict) -> dict:
    """A citação pode incluir dados de outra conversa. Preserve apenas a referência."""
    dados = limpar(resposta)
    citacao = resposta.get("reply_to_message")
    if isinstance(citacao, dict) and type(citacao.get("message_id")) is int:
        dados["reply_to_message"] = {"message_id": citacao["message_id"]}
    return dados
