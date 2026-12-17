from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import Mock

import django_rq
import pytest
from django.utils import timezone
from redis.exceptions import ConnectionError

from falae import robo
from falae.models import ConversaTelegram, EventoTelegram
from falae.robo import limite, tarefa
from falae.robo.envio import enviar
from falae.robo.protecao import cifrar
from falae.robo.resposta import saida
from falae.tests import test_conversa
from project.contrib.telegram import TelegramRateLimited

redis_isolado = test_conversa.redis_isolado


@pytest.fixture
def api(settings, monkeypatch):
    settings.FALAE_TELEGRAM_BOT_TOKEN = "123:credencial-ficticia"
    cliente = Mock()
    cliente.send_message.return_value = {"message_id": 91}
    monkeypatch.setattr(robo, "bot", lambda: cliente)
    return cliente


@pytest.mark.parametrize("assincrono", [True, False])
def test_reserva_atomica_entre_executores(redis_isolado, api, settings, monkeypatch, assincrono):
    monkeypatch.setitem(settings.RQ_QUEUES["default"], "ASYNC", assincrono)
    monkeypatch.setattr(limite, "ENVIOS_POR_SEGUNDO", 3)
    barreira = Barrier(8, timeout=3)

    def reservar():
        barreira.wait()
        try:
            with limite.envio("sendMessage"):
                return True
        except TelegramRateLimited as erro:
            assert erro.retry_after == 1
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        reservas = [pool.submit(reservar) for _ in range(8)]
        assert sum(reserva.result(timeout=5) for reserva in reservas) == 3
    assert all(0 < redis_isolado.pttl(chave) <= 1000 for chave in redis_isolado.keys())
    assert b"credencial-ficticia" not in b"".join(redis_isolado.keys())
    settings.FALAE_TELEGRAM_BOT_TOKEN = "123:novo"
    with pytest.raises(TelegramRateLimited), limite.envio("answerCallbackQuery"):
        pytest.fail("A troca do token não deve renovar a cota.")
    settings.FALAE_TELEGRAM_BOT_TOKEN = "124:outro"
    with limite.envio("sendMessage"):
        api.send_message()
    api.send_message.assert_called_once()


def mensagem(usuario):
    conversa = ConversaTelegram.objects.create(id_usuario_telegram=usuario, id_conversa_telegram=usuario)
    return saida(conversa, EventoTelegram.Tipo.AJUDA, "texto", f"teste:{usuario}")


@pytest.mark.django_db
def test_429_retem_outros_envios_sem_gastar_tentativa(redis_isolado, api):
    primeiro, outro = mensagem(1), mensagem(2)
    api.send_message.side_effect = TelegramRateLimited("sendMessage", 95)
    inicio = timezone.now()
    assert not enviar(primeiro.pk)
    api.send_message.side_effect = None
    assert not enviar(outro.pk)
    api.send_message.assert_called_once()
    for evento, tentativas in [(primeiro, 1), (outro, 0)]:
        evento.refresh_from_db()
        assert evento.resultado == EventoTelegram.Resultado.REPETIR
        assert evento.tentativas == tentativas
        assert evento.proxima_tentativa_em >= inicio + timedelta(seconds=95)


@pytest.mark.django_db
def test_nao_envia_sem_redis(api, monkeypatch):
    monkeypatch.setattr(robo, "_conexao", Mock(side_effect=ConnectionError()))
    evento = mensagem(1)
    assert not enviar(evento.pk)
    api.send_message.assert_not_called()
    evento.refresh_from_db()
    assert evento.resultado == EventoTelegram.Resultado.REPETIR


@pytest.mark.django_db(transaction=True)
def test_aviso_do_botao_e_mensagem_compartilham_pausa(redis_isolado, api):
    conversa = ConversaTelegram.objects.create(id_usuario_telegram=42, id_conversa_telegram=42)

    def recusar(numero):
        entrada = EventoTelegram.objects.create(
            id_usuario_telegram=42,
            id_conversa_telegram=42,
            tipo=EventoTelegram.Tipo.PEDIR_IDEIA,
            conteudo_temporario_cifrado=cifrar(f"toque-{numero}"),
        )
        evento = saida(conversa, EventoTelegram.Tipo.SUGESTAO, "", f"resposta:{numero}", entrada)
        assert not enviar(evento.pk)

    api.answer_callback_query.side_effect = TelegramRateLimited("answerCallbackQuery", 95)
    inicio = timezone.now()
    recusar(1)
    recusar(2)
    api.answer_callback_query.assert_called_once()
    evento = mensagem(1)
    assert not enviar(evento.pk)
    api.send_message.assert_not_called()
    evento.refresh_from_db()
    assert evento.tentativas == 0 and evento.proxima_tentativa_em >= inicio + timedelta(seconds=95)


@pytest.mark.django_db(transaction=True)
def test_recibo_limitado_nao_volta_para_a_fila(redis_isolado, api):
    ConversaTelegram.objects.create(id_usuario_telegram=42, id_conversa_telegram=42)
    entrada = EventoTelegram.objects.create(
        robo="123",
        id_usuario_telegram=42,
        id_conversa_telegram=42,
        tipo=EventoTelegram.Tipo.PEDIR_IDEIA,
        conteudo_temporario_cifrado=cifrar("toque-privado"),
    )
    api.answer_callback_query.side_effect = TelegramRateLimited("answerCallbackQuery", 3)
    tarefa.processar(entrada.pk)
    agenda = django_rq.get_scheduler("default")
    assert not list(agenda.get_jobs())
    assert not robo.fila("telegram").jobs
    entrada.refresh_from_db()
    assert not entrada.conteudo_temporario_cifrado and not entrada.proxima_tentativa_em
    api.answer_callback_query.assert_called_once()
    assert "acesso" in api.answer_callback_query.call_args.kwargs["text"]
    api.send_message.assert_not_called()
