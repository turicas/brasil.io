import logging
import re
from urllib.parse import unquote

from django.conf import settings

ROTA = "/falae/webhook/telegram/"
CABECALHO = "x-telegram-bot-api-secret-token"
OCULTO = "[oculto]"
CREDENCIAIS = re.compile(r'(?i)(?:https?://)?api\.telegram\.org/[^\s\'"<>]*|/falae/+webhook/+telegram/[^\s\'"<>]+')
CABECALHO_TEXTO = re.compile(r"(?i)(?:http[_-])?x[_-]telegram[_-]bot[_-]api[_-]secret[_-]token")


def sensivel(texto: str) -> bool:
    if "%" in texto:
        texto = unquote(texto)
    return bool(
        CREDENCIAIS.search(texto)
        or CABECALHO_TEXTO.search(texto)
        or any(
            segredo and segredo in texto
            for segredo in (settings.FALAE_TELEGRAM_BOT_TOKEN, settings.FALAE_TELEGRAM_WEBHOOK_TOKEN)
        )
    )


def caminho_seguro(caminho: str) -> str:
    return ROTA + OCULTO + "/" if sensivel(caminho) else caminho


def _mascarar(texto: str) -> str:
    if not sensivel(texto):
        return texto
    if CABECALHO_TEXTO.search(texto) or "%" in texto:
        return OCULTO
    texto = CREDENCIAIS.sub(OCULTO, texto)
    for segredo in (settings.FALAE_TELEGRAM_BOT_TOKEN, settings.FALAE_TELEGRAM_WEBHOOK_TOKEN):
        if segredo:
            texto = texto.replace(segredo, OCULTO)
    return texto


def _credencial(chave) -> bool:
    return isinstance(chave, str) and chave.lower().replace("_", "-").removeprefix("http-") in (
        CABECALHO,
        "secret-token",
    )


def _limpar(valor):
    if isinstance(valor, dict):
        return {
            _mascarar(chave) if isinstance(chave, str) else chave: _limpar(item)
            for chave, item in valor.items()
            if not _credencial(chave)
        }
    if isinstance(valor, (list, tuple)):
        if len(valor) == 2 and _credencial(valor[0]):
            return [OCULTO, OCULTO]
        return [_limpar(item) for item in valor]
    return _mascarar(valor) if isinstance(valor, str) else valor


def _diagnostico(evento: dict) -> dict:
    """Preserva a classe e o local do erro sem o corpo do webhook, a mensagem de exceção ou variáveis locais."""
    campos = (
        "event_id",
        "timestamp",
        "level",
        "platform",
        "logger",
        "release",
        "environment",
        "type",
        "transaction",
        "start_timestamp",
    )
    dados = {chave: evento[chave] for chave in campos if chave in evento}
    contexto = (evento.get("contexts") or {}).get("context") or {}
    seguro = {chave: contexto[chave] for chave in ("evento", "operacao", "update_id", "erro") if chave in contexto}
    dados["contexts"] = {"context": seguro}
    dados["request"] = {"url": ROTA, "method": "POST"}
    dados["message"] = "Falaê: entrega do Telegram"
    excecoes = []
    for erro in (evento.get("exception") or {}).get("values") or []:
        quadros = (erro.get("stacktrace") or {}).get("frames") or []
        permitidos = ("filename", "lineno", "function", "module", "in_app")
        pilha = [{chave: quadro[chave] for chave in permitidos if chave in quadro} for quadro in quadros]
        excecoes.append({"type": erro.get("type"), "stacktrace": {"frames": pilha}})
    if excecoes:
        dados["exception"] = {"values": excecoes}
    return dados


def filtrar_sentry(evento: dict, hint: dict) -> dict:
    pedido = evento.get("request") or {}
    if ROTA in str(pedido.get("url", "")):
        return _limpar(_diagnostico(evento))
    return _limpar(evento) if sensivel(str(evento)) else evento


class FiltroSigilo(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        pedido = getattr(record, "request", None)
        webhook = getattr(pedido, "path", "") == ROTA
        mensagem = record.getMessage()
        if (
            webhook
            or sensivel(mensagem)
            or (record.exc_info and sensivel(logging.Formatter().formatException(record.exc_info)))
        ):
            tipo = record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else ""
            record.msg = f"Falaê: webhook do Telegram {tipo}".strip() if webhook else _mascarar(mensagem)
            record.args = ()
            record.exc_info = record.exc_text = record.stack_info = None
            if pedido is not None:
                del record.request
        return True
