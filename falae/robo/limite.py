from contextlib import contextmanager
from math import ceil
from uuid import uuid4

from django.conf import settings
from redis.exceptions import RedisError

from falae import robo
from project.contrib.telegram import TelegramRateLimited, TelegramTransientError

from .protecao import id_robo

ENVIOS_POR_SEGUNDO = 25

# O relógio e a janela são comuns a todos os executores. Cada vaga dura um segundo,
# inclusive quando várias reservas chegam no mesmo milissegundo.
_RESERVAR = """
local pausa = redis.call('PTTL', KEYS[2])
if pausa > 0 then return pausa end
local tempo = redis.call('TIME')
local agora = tempo[1] * 1000 + math.floor(tempo[2] / 1000)
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', agora - 1000)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[1]) then return 1000 end
redis.call('ZADD', KEYS[1], agora, ARGV[2])
redis.call('PEXPIRE', KEYS[1], 1000)
return 0
"""
_PAUSAR = """
if redis.call('PTTL', KEYS[1]) < tonumber(ARGV[1]) then
    redis.call('SET', KEYS[1], 1, 'PX', ARGV[1])
end
"""


class CotaEsgotada(TelegramRateLimited):
    """Espera local sem tentativa de entrega ao Telegram."""


@contextmanager
def envio(metodo: str):
    prefixo = f"falae:telegram:{{{id_robo()}}}"
    pausa = f"{prefixo}:pausa"
    try:
        redis = robo._conexao(settings.REDIS_TASKS_URL)
        espera = redis.eval(_RESERVAR, 2, f"{prefixo}:envios", pausa, ENVIOS_POR_SEGUNDO, uuid4().hex)
    except RedisError as erro:
        raise TelegramTransientError(metodo) from erro
    if espera:
        raise CotaEsgotada(metodo, ceil(espera / 1000))
    try:
        yield
    except TelegramRateLimited as erro:
        try:
            redis.eval(_PAUSAR, 1, pausa, erro.retry_after * 1000)
        except RedisError:
            # Mesmo sem conseguir avisar os outros executores, preservar o prazo da API.
            raise erro from None
        raise
