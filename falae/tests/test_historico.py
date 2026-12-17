from datetime import timedelta
from unittest.mock import Mock

import pytest
from django.utils import timezone

from falae import robo
from falae.models import ConversaTelegram, EventoTelegram
from falae.robo.protecao import resposta_segura
from falae.tests.test_conversa import SEGREDO, USUARIO, entregar, executar, mensagem, vincular

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def fila(settings, monkeypatch, cota_disponivel):
    settings.FALAE_TELEGRAM_BOT_TOKEN = "123:segredo"
    settings.FALAE_TELEGRAM_BOT_USERNAME = "falae_bot"
    settings.FALAE_TELEGRAM_WEBHOOK_TOKEN = SEGREDO
    tarefas = []
    fila = Mock(count=0)
    fila.enqueue.side_effect = lambda funcao, chave, **opcoes: tarefas.append((funcao, chave))
    monkeypatch.setattr(robo, "fila", lambda nome="telegram": fila)
    api = Mock()
    api.send_message.return_value = {"message_id": 42}
    monkeypatch.setattr(robo, "bot", lambda: api)
    return tarefas


def test_reentrega_por_robo_sobrevive_a_troca_de_nome_e_token(settings, fila):
    assert entregar(mensagem()) == 200
    settings.FALAE_TELEGRAM_BOT_USERNAME = "outro_bot"
    settings.FALAE_TELEGRAM_BOT_TOKEN = "123:renovado"
    assert entregar(mensagem()) == 200
    executar(fila)
    settings.FALAE_TELEGRAM_BOT_TOKEN = "456:outro"
    assert entregar(mensagem()) == 200
    executar(fila)
    entradas = EventoTelegram.objects.filter(id_atualizacao_telegram=1)
    assert list(entradas.values_list("robo", flat=True)) == ["123", "456"]
    assert [entrada.respostas.get().robo for entrada in entradas] == ["123", "456"]
    assert robo.bot().send_message.call_count == 2


@pytest.mark.parametrize(
    "chave,rotulo",
    [
        ("voice", "Mensagem de voz"),
        ("audio", "Áudio"),
        ("document", "Documento"),
        ("video", "Vídeo"),
        ("video_note", "Mensagem de vídeo"),
        ("animation", "Animação"),
        ("photo", "Foto"),
        ("sticker", "Figurinha"),
        ("location", "Localização"),
        ("venue", "Local"),
        ("contact", "Contato"),
        ("poll", "Enquete"),
        ("story", "Story"),
        ("paid_media", "Mídia paga"),
        ("midia_desconhecida", "Outro"),
    ],
)
def test_classifica_midia_sem_usar_chave_do_telegram_como_categoria(chave, rotulo):
    assert entregar(mensagem(1, None, **{chave: {"file_id": "privado"}})) == 200
    entrada = EventoTelegram.objects.get()
    assert isinstance(entrada.tipo, int)
    assert entrada.direcao == EventoTelegram.Direcao.ENTRADA
    assert entrada.resultado == EventoTelegram.Resultado.FILA
    assert str(entrada) == f"Pessoa -> robô: {rotulo} ({entrada.pk})"


def test_sem_prefixo_numerico_usa_nome_e_nao_token(settings):
    settings.FALAE_TELEGRAM_BOT_TOKEN = "token-ficticio"
    assert entregar(mensagem()) == 200
    assert EventoTelegram.objects.get().robo == "falae_bot"


@pytest.mark.parametrize("campo", ["message", "edited_message"])
def test_historico_de_midia_recusada_e_citacao(campo):
    vincular()
    conteudo = {
        "location": {"latitude": -12.345, "longitude": 58.321},
        "venue": {"address": "Rua privada"},
        "contact": {"first_name": "Privado", "user_id": 1234567},
        "poll": {"question": "Privada", "options": [{"text": "Resposta"}]},
        "story": {"id": 4321},
        "paid_media": {"star_count": 8},
        "midia_desconhecida": {"texto": "Privado"},
        "document": {"file_id": "baixar", "file_name": "privado.pdf", "file_size": 78},
        "photo": [{"file_unique_id": "foto", "width": 150, "height": 120}],
        "audio": {"performer": "Pessoa", "title": "Privado", "duration": 27, "thumbnail": {"file_id": "foto"}},
        "caption": "Legenda da mensagem",
    }
    citada = mensagem(1, None, **conteudo)["message"]
    dados = mensagem(2, None, reply_to_message=citada, **conteudo)
    dados[campo] = dados.pop("message")
    assert entregar(dados) == 200
    registro = EventoTelegram.objects.get().dados[campo]
    assert registro["reply_to_message"] == {"message_id": 11}
    for item in (registro, resposta_segura(dados[campo])):
        assert not set(item).intersection({"location", "venue", "contact", "poll", "story", "paid_media"})
        assert "midia_desconhecida" not in item
        assert item["document"] == {"file_size": 78}
        assert item["photo"] == [{"width": 150, "height": 120}]
        assert item["audio"] == {"duration": 27}
        assert item["caption"] == "Legenda da mensagem"
    assert resposta_segura({"message_id": 3, "reply_to_message": citada})["reply_to_message"] == {"message_id": 11}


@pytest.mark.parametrize("campo", ["message", "edited_message"])
def test_legenda_e_perfil_sem_vinculo_com_midia_recusada(campo, fila):
    dados = mensagem(1, None, caption="Minha legenda 012345", video={"duration": 22, "file_id": "privado"})
    dados[campo] = dados.pop("message")
    dados[campo]["from"].update(last_name="Silva", language_code="pt-br", is_premium=True)
    if campo == "edited_message":
        dados[campo]["edit_date"] = dados[campo]["date"] + 1
    assert entregar(dados) == 200
    executar(fila)
    entrada = EventoTelegram.objects.get(id_atualizacao_telegram=1)
    registro = entrada.dados[campo]
    assert registro["caption"] == "Minha legenda [removido]"
    assert registro["video"] == {"duration": 22}
    assert registro["from"] == dados[campo]["from"]
    assert entrada.resultado == EventoTelegram.Resultado.PROCESSADO and not entrada.id_arquivo_cifrado
    if campo == "edited_message":
        assert entrada.edicao and registro["edit_date"] == dados[campo]["edit_date"]
        robo.bot().send_message.assert_not_called()


def test_nao_copia_informacoes_de_outra_conversa_nem_outros_campos_da_entrega(fila):
    alheia = mensagem(5, "outra conversa", usuario=123)["message"]
    dados = mensagem(1, "texto da pessoa", reply_to_message=alheia, external_reply=alheia, quote=alheia)
    dados["channel_post"] = alheia
    dados["message"]["from"]["personal_chat"] = alheia
    assert entregar(dados) == 200
    registro = EventoTelegram.objects.get().dados
    assert registro["message"]["text"] == "texto da pessoa"
    assert registro["message"]["reply_to_message"] == {"message_id": 15}
    assert "outra conversa" not in str(registro)


def test_segredos_em_texto_legenda_perfil_e_resposta(settings, fila):
    chave = "a" * 43
    segredos = [settings.FALAE_TELEGRAM_BOT_TOKEN, SEGREDO, "000012", chave, "parametro", "codigo"]
    texto = f"Oi 000012 {chave} /start@falae_bot parametro https://t.me/falae_bot?start=codigo"
    dados = mensagem(1, texto, caption=SEGREDO)
    dados["message"]["from"]["last_name"] = settings.FALAE_TELEGRAM_BOT_TOKEN
    robo.bot().send_message.return_value = {"message_id": 3, "text": texto, "chat": dados["message"]["from"]}
    assert entregar(dados) == 200
    executar(fila)
    entrada = EventoTelegram.objects.get(id_atualizacao_telegram=1)
    assert entrada.dados["message"]["text"].startswith("Oi ")
    assert entrada.respostas.get().dados["resposta"]["text"].startswith("Oi ")
    for segredo in segredos:
        assert segredo not in str(entrada.dados) and segredo not in str(entrada.respostas.get().dados)


def test_bloqueio_registra_somente_perfil_e_estado_da_conversa(fila):
    dados = estado(1, int(timezone.now().timestamp()), True)
    dados["my_chat_member"]["new_chat_member"]["user"] = {"username": "terceiro"}
    dados["my_chat_member"]["chat"]["bio"] = "Não registrar"
    assert entregar(dados) == 200
    executar(fila)
    registro = EventoTelegram.objects.get().dados["my_chat_member"]
    assert registro["from"]["first_name"] == "Maria"
    assert registro["new_chat_member"] == {"status": "kicked"}
    assert registro["chat"] == {"id": USUARIO, "type": "private"}


@pytest.mark.parametrize("inacessivel", [False, True])
def test_clique_preserva_perfil_sem_segredo_nem_copia_da_mensagem(
    fila, django_capture_on_commit_callbacks, inacessivel
):
    perfil = mensagem()["message"]["from"]
    original = mensagem(1, "mensagem do botão")["message"]
    original["from"] = {"id": 123, "is_bot": True, "first_name": "Robô"}
    if inacessivel:
        original = {"date": 0, "message_id": 11, "chat": original["chat"]}
    callback = {
        "from": {**perfil, "phone_number": "privado"},
        "id": "botao-secreto",
        "message": original,
        "data": "falae:ideia",
    }
    esperado = {
        "update_id": 2,
        "callback_query": {"from": perfil, "message": {"chat": original["chat"], "message_id": 11}},
    }
    assert entregar({"update_id": 2, "callback_query": callback}) == 200
    entrada = EventoTelegram.objects.get(id_atualizacao_telegram=2)
    assert entrada.conteudo_temporario_cifrado and "botao-secreto" not in entrada.conteudo_temporario_cifrado
    assert entrada.dados == esperado
    with django_capture_on_commit_callbacks(execute=True):
        executar(fila)
    entrada.refresh_from_db()
    assert entrada.resultado == EventoTelegram.Resultado.PROCESSADO
    assert entrada.respostas.get().resultado == EventoTelegram.Resultado.SUPRIMIDO
    assert entrada.dados == esperado and not entrada.conteudo_temporario_cifrado
    assert not entrada.respostas.get().dados and not entrada.respostas.get().conteudo_temporario_cifrado
    robo.bot().answer_callback_query.assert_called_once_with("botao-secreto", text=entrada.respostas.get().motivo)
    robo.bot().send_message.assert_not_called()


def estado(numero, instante, bloqueio):
    dados = mensagem(numero, None if bloqueio else "/start", date=instante)
    if bloqueio:
        dados["my_chat_member"] = dados.pop("message")
        dados["my_chat_member"]["new_chat_member"] = {"status": "kicked"}
    return dados


@pytest.mark.parametrize("bloqueio", [True, False])
@pytest.mark.parametrize("atraso,numero", [(0, 9), (1, 11)])
def test_estado_mais_recente_prevalece_mesmo_com_fila_invertida(fila, bloqueio, atraso, numero):
    vinculo = vincular()
    instante = (timezone.now() - timedelta(seconds=5)).replace(microsecond=0)
    data = int(instante.timestamp())
    assert entregar(estado(numero, data - atraso, not bloqueio)) == 200
    assert entregar(estado(10, data, bloqueio)) == 200
    fila.reverse()
    executar(fila)
    conversa = ConversaTelegram.objects.get(id_usuario_telegram=USUARIO)
    vinculo.refresh_from_db()
    assert conversa.bloqueado == vinculo.bloqueado == bloqueio
    assert (conversa.estado_em, conversa.estado_update_id) == (instante, 10)
    assert robo.bot().send_message.call_count == (0 if bloqueio else 1)


def test_start_mais_novo_no_mesmo_segundo_reativa_sem_aceitar_bloqueio_atrasado(fila):
    vinculo = vincular()
    data = int(timezone.now().timestamp())
    for numero, bloqueio in [(1, True), (3, False), (2, True)]:
        assert entregar(estado(numero, data, bloqueio)) == 200
        executar(fila)
    vinculo.refresh_from_db()
    assert not vinculo.bloqueado
    assert not ConversaTelegram.objects.get().bloqueado
    assert robo.bot().send_message.call_count == 1


def test_start_anterior_ao_403_nao_desbloqueia_quando_sai_da_fila(fila):
    from project.contrib.telegram import TelegramBotBlocked

    vinculo = vincular()
    data = int(timezone.now().timestamp())
    assert entregar(estado(1, data, False)) == 200
    assert entregar(mensagem(2, "/ajuda")) == 200
    robo.bot().send_message.side_effect = TelegramBotBlocked("sendMessage", 403)
    fila.reverse()
    executar(fila)
    vinculo.refresh_from_db()
    assert vinculo.bloqueado and ConversaTelegram.objects.get().bloqueado
    assert robo.bot().send_message.call_count == 1


def test_conflito_de_gravacao_nao_confunde_atualizacao_de_outro_robo(settings, monkeypatch, fila):
    from django.db import IntegrityError

    assert entregar(mensagem()) == 200
    settings.FALAE_TELEGRAM_BOT_TOKEN = "456:outro"
    monkeypatch.setattr("falae.robo.entrada.registrar", Mock(side_effect=IntegrityError))
    assert entregar(mensagem()) == 503
    assert len(fila) == 1
