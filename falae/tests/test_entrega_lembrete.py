from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from django.db import connection
from django.utils import timezone

from falae import lembrete, robo
from falae.expurgo import expurgar
from falae.lembrete.agenda import marcar_interrompidos, reservar
from falae.lembrete.envio import enviar, preparar
from falae.models import EventoTelegram, Lembrete, VinculoTelegram
from falae.tests.apoio import participante_ativo
from project.contrib.telegram import TelegramAPIError, TelegramDeliveryUncertain

pytestmark = pytest.mark.django_db(transaction=True)
Estado = Lembrete.Estado
Resultado = EventoTelegram.Resultado


@pytest.fixture
def relogio(monkeypatch):
    agora = Mock(return_value=datetime(2034, 1, 2, 12, tzinfo=UTC))
    monkeypatch.setattr(timezone, "now", agora)
    return agora


@pytest.fixture
def api(monkeypatch, cota_disponivel):
    cliente = Mock()
    cliente.send_message.return_value = {"message_id": 42}
    monkeypatch.setattr(robo, "bot", lambda: cliente)
    return cliente.send_message


@pytest.fixture
def reservado(relogio, settings):
    settings.FALAE_URL = "https://example.org/falae/"
    vinculo = VinculoTelegram.objects.create(
        participante=participante_ativo(), id_usuario_telegram=123, id_conversa_telegram=123, criado_em=relogio()
    )
    lembrete.ativar(vinculo, "America/Sao_Paulo")
    [identificador] = reservar(relogio(), 1)
    return identificador


def test_retomada_da_mesma_intencao_persiste_incerteza_antes_de_propagar(reservado, api, relogio):
    api.side_effect = KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        enviar(reservado)
    relogio.return_value += timedelta(minutes=20)
    item = Lembrete.objects.get()
    with pytest.raises(TelegramDeliveryUncertain):
        robo.enviar_lembrete(item.participante.vinculo, item.texto, f"lembrete:{item.pk}")
    assert EventoTelegram.objects.get().resultado == Resultado.INCERTO
    api.assert_called_once()


def test_recupera_evento_se_apenas_o_lembrete_ja_foi_marcado(reservado, api, relogio):
    api.side_effect = KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        enviar(reservado)
    Lembrete.objects.filter(pk=reservado).update(estado=Estado.INCERTO)
    relogio.return_value += timedelta(minutes=20)
    marcar_interrompidos(relogio())
    assert EventoTelegram.objects.get().resultado == Resultado.INCERTO
    api.assert_called_once()


def test_queda_na_api_libera_expurgo_sem_reenvio(reservado, api, relogio):
    api.side_effect = KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        enviar(reservado)
    usuario = Lembrete.objects.get().participante.usuario_id
    assert expurgar("usuario", usuario, confirmar=False).em_curso == 2
    relogio.return_value += timedelta(minutes=20)
    marcar_interrompidos(relogio())
    enviar(reservado)
    evento = EventoTelegram.objects.get()
    assert evento.resultado == Resultado.INCERTO and not evento.conteudo_temporario_cifrado
    assert Lembrete.objects.get().estado == Estado.INCERTO
    assert expurgar("usuario", usuario, confirmar=True).em_curso == 0
    assert not EventoTelegram.objects.exists() and not Lembrete.objects.exists()
    api.assert_called_once()


@pytest.mark.parametrize("entregue", [True, False])
def test_queda_apos_resultado_do_telegram(reservado, api, relogio, entregue):
    item, vinculo = preparar(reservado)
    if not entregue:
        api.side_effect = TelegramAPIError("sendMessage", 400)
    assert robo.enviar_lembrete(vinculo, item.texto, f"lembrete:{item.pk}") is entregue
    evento = EventoTelegram.objects.get()
    relogio.return_value += timedelta(minutes=20)
    marcar_interrompidos(relogio())
    item.refresh_from_db()
    assert item.estado == (Estado.ENVIADO if entregue else Estado.ENCERRADO)
    assert item.enviado_em == evento.enviado_em
    assert EventoTelegram.objects.get().resultado == evento.resultado
    api.assert_called_once()


@pytest.mark.parametrize("mudanca", ["pausa", "periodo"])
def test_revalida_antes_de_iniciar_envio(reservado, api, relogio, mudanca):
    item, vinculo = preparar(reservado)
    if mudanca == "pausa":
        lembrete.pausar(vinculo)
    else:
        relogio.return_value += timedelta(hours=3)
    assert not robo.enviar_lembrete(vinculo, item.texto, f"lembrete:{item.pk}")
    api.assert_not_called()
    evento = EventoTelegram.objects.get()
    assert evento.resultado == Resultado.SUPRIMIDO and not evento.conteudo_temporario_cifrado


def test_entrega_incerta_persistida_sem_reenvio(reservado, api):
    transacoes = []

    def sem_confirmacao(*args, **kwargs):
        transacoes.append(connection.in_atomic_block)
        raise TelegramDeliveryUncertain("sendMessage")

    api.side_effect = sem_confirmacao
    enviar(reservado)
    assert transacoes == [False]
    item = Lembrete.objects.get()
    assert item.estado == Estado.INCERTO and not item.enviado_em
    assert EventoTelegram.objects.get().resultado == Resultado.INCERTO
    with pytest.raises(TelegramDeliveryUncertain):
        robo.enviar_lembrete(item.participante.vinculo, item.texto, f"lembrete:{item.pk}")
    api.assert_called_once()


@pytest.mark.parametrize("tentativas", [1, 6])
def test_queda_apos_recusa_temporaria_respeita_prazo_e_limite(reservado, api, relogio, tentativas, monkeypatch):
    from project.contrib.telegram import TelegramRateLimited

    alerta = Mock()
    monkeypatch.setattr("falae.lembrete.agenda.report_error", alerta)
    Lembrete.objects.filter(pk=reservado).update(tentativas=tentativas - 1)
    item, vinculo = preparar(reservado)
    api.side_effect = TelegramRateLimited("sendMessage", 1200)
    with pytest.raises(TelegramRateLimited):
        robo.enviar_lembrete(vinculo, item.texto, f"lembrete:{item.pk}")
    relogio.return_value += timedelta(minutes=11)
    marcar_interrompidos(relogio())
    assert not reservar(relogio(), 1)
    relogio.return_value += timedelta(minutes=10)
    if tentativas == 6:
        assert Lembrete.objects.get().estado == Estado.ESGOTADO
        assert not reservar(relogio(), 1)
        alerta.assert_called_once()
    else:
        assert reservar(relogio(), 1) == [reservado]
        api.side_effect = None
        enviar(reservado)
        assert Lembrete.objects.get().estado == Estado.ENVIADO
        assert api.call_count == 2
        alerta.assert_not_called()


def test_interrupcao_antes_da_api_retoma_sem_duplicar(reservado, api, relogio):
    item, _ = preparar(reservado)
    relogio.return_value += timedelta(minutes=11)
    marcar_interrompidos(relogio())
    assert reservar(relogio(), 1) == [item.pk]
    enviar(item.pk)
    enviar(item.pk)
    assert EventoTelegram.objects.get().resultado == Resultado.ENVIADO
    api.assert_called_once()
