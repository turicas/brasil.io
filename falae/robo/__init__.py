import re
from functools import lru_cache
from urllib.parse import urlsplit

import django_rq
from django.conf import settings
from django.urls import reverse
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from project.contrib.telegram import TelegramBot


def bot() -> TelegramBot:
    return TelegramBot(settings.FALAE_TELEGRAM_BOT_TOKEN)


@lru_cache(maxsize=1)
def _conexao(url: str) -> Redis:
    """O próprio pool do redis-py descarta as conexões herdadas ao detectar mudança de processo."""
    return Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2, retry=Retry(NoBackoff(), 0))


def fila(nome: str = "telegram"):
    # O Telegram repete entregas sem confirmação. Limitar a espera só nesta conexão.
    return django_rq.get_queue(nome, connection=_conexao(settings.REDIS_TASKS_URL), is_async=True, autocommit=True)


def configurado() -> bool:
    chave = settings.FALAE_TELEGRAM_WEBHOOK_TOKEN
    token = settings.FALAE_TELEGRAM_BOT_TOKEN
    return bool(
        chave
        and token
        and chave != token
        and re.fullmatch(r"[A-Za-z0-9_-]{32,256}", chave)
        and re.fullmatch(r"[A-Za-z0-9_:-]+", token)
        and re.fullmatch(r"[A-Za-z0-9_]{5,32}", settings.FALAE_TELEGRAM_BOT_USERNAME or "")
    )


def endereco(nome: str, **kwargs) -> str:
    base = urlsplit(settings.FALAE_URL)
    return f"{base.scheme}://{base.netloc}" + reverse("falae:" + nome, kwargs=kwargs)


def recuperar():
    from .tarefa import recuperar_pendencias

    return recuperar_pendencias()


def enviar_lembrete(vinculo, texto: str, chave: str) -> bool:
    from .envio import lembrar

    return lembrar(vinculo, texto, chave)


def confirmar_audio(evento, texto: str):
    """Reserva a resposta na mesma transação que disponibiliza o áudio, sem chamar a Bot API."""
    from .resposta import reservar_confirmacao

    return reservar_confirmacao(evento, texto)
