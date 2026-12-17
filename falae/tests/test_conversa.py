import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from time import sleep
from unittest.mock import Mock

import django_rq
import pytest
from django.db import OperationalError, connection, connections
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from redis import Redis

from falae import robo
from falae.models import Aceite, Audio, ConversaTelegram, EventoTelegram, Piloto, SolicitacaoVinculo, VinculoTelegram
from falae.tests.apoio import abrir_piloto, participante_ativo
from project.contrib.telegram import TelegramRateLimited

pytestmark = pytest.mark.django_db(transaction=True)
USUARIO = 2**40 + 7
SEGREDO = "segredo-ficticio-para-testar-webhook"


@pytest.fixture(autouse=True)
def config(settings, client, monkeypatch):
    abrir_piloto()
    Piloto.objects.update(aberto_desde=timezone.now() - timedelta(days=1))
    settings.FALAE_TELEGRAM_BOT_TOKEN = "123:teste"
    settings.FALAE_TELEGRAM_BOT_USERNAME = "falae_bot"
    settings.FALAE_TELEGRAM_WEBHOOK_TOKEN = SEGREDO
    settings.FALAE_URL = "https://example.org/falae/"
    client.defaults["HTTP_USER_AGENT"] = "teste"
    monkeypatch.setattr("requests.Session.request", Mock(side_effect=AssertionError("API inesperada")))


@pytest.fixture
def fila(monkeypatch, cota_disponivel):
    tarefas = []
    fila = Mock(count=0)
    fila.enqueue.side_effect = lambda funcao, chave, **opcoes: tarefas.append((funcao, chave))
    monkeypatch.setattr(robo, "fila", lambda nome="telegram": fila)
    return tarefas


@pytest.fixture
def api(monkeypatch):
    cliente = Mock()
    cliente.send_message.return_value = {"message_id": 90, "reply_to_message": {"voice": {"file_id": "oculto"}}}
    monkeypatch.setattr(robo, "bot", lambda: cliente)
    return cliente


def url():
    return reverse("falae:webhook")


def mensagem(numero=1, texto="oi", usuario=USUARIO, **campos):
    conteudo = {
        "message_id": numero + 10,
        "chat": {"id": usuario, "type": "private"},
        "from": {"id": usuario, "is_bot": False, "first_name": "Maria", "username": "teste"},
        "date": int(timezone.now().timestamp()),
        **campos,
    }
    if texto is not None:
        conteudo["text"] = texto
    return {"update_id": numero, "message": conteudo}


def entregar(dados, cliente=None):
    resposta = (cliente or Client()).post(
        url(), dados, content_type="application/json", HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN=SEGREDO
    )
    return resposta.status_code


def executar(fila):
    for _ in range(15):
        if not fila:
            return
        funcao, chave = fila.pop(0)
        funcao(chave)
    pytest.fail("Fila não esvaziou")


def interagir(fila, *args, **kwargs):
    dados = mensagem(*args, **kwargs)
    assert entregar(dados) == 200
    executar(fila)
    return EventoTelegram.objects.get(id_atualizacao_telegram=dados["update_id"])


def paralelo(funcao, *valores):
    barreira = Barrier(len(valores), timeout=5)

    def executar_thread(valor):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '3s'")
            barreira.wait()
            return funcao(valor)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(valores)) as pool:
        return list(pool.map(executar_thread, valores, timeout=9))


@pytest.fixture
def redis_isolado(tmp_path, monkeypatch, settings):
    binario = shutil.which("redis-server") or shutil.which("valkey-server")
    if not binario:
        pytest.skip("Instale redis-server para o teste assíncrono isolado.")
    socket = tmp_path / "rq.sock"
    with subprocess.Popen(
        [binario, "--port", "0", "--save", "", "--unixsocket", str(socket)], cwd=tmp_path, stdout=subprocess.DEVNULL
    ) as processo:
        try:
            for _ in range(100):
                if socket.exists():
                    break
                sleep(0.01)
            cliente = Redis(unix_socket_path=str(socket), socket_timeout=2, socket_connect_timeout=2)
            monkeypatch.setattr(django_rq.queues, "get_connection", lambda nome: cliente)
            settings.REDIS_TASKS_URL = f"unix://{socket}?db=0"
            yield cliente
        finally:
            processo.terminate()
            processo.wait(timeout=3)


def test_rq_assincrono_parado_e_reentrega(redis_isolado, api):
    assert entregar(mensagem()) == 200
    assert entregar(mensagem()) == 200
    assert not api.send_message.called
    fila = robo.fila()
    (tarefa,) = fila.jobs
    assert tarefa.args == (EventoTelegram.objects.get().pk,)
    assert b"Maria" not in tarefa.data
    tarefa.perform()
    tarefa.perform()
    assert entregar(mensagem()) == 200
    assert api.send_message.call_count == 1


def test_webhook_so_aceita_rota_exata(client, fila):
    assert url() == "/falae/webhook/telegram/"
    for caminho in (url().rstrip("/"), url() + SEGREDO + "/", url() + "/"):
        resposta = client.post(
            caminho, mensagem(), content_type="application/json", HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN=SEGREDO
        )
        assert resposta.status_code == 404
    for metodo in ("GET", "PUT", "DELETE", "OPTIONS", "HEAD"):
        resposta = client.generic(metodo, url())
        assert resposta.status_code == 405 and resposta["Allow"] == "POST"
    assert not fila


def test_autentica_antes_de_ler_e_valida(client, settings, fila):
    for token in ("", "outro", "inválido"):
        resposta = client.post(
            url() + "?token=" + SEGREDO,
            "invalido",
            content_type="application/json",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN=token,
        )
        assert resposta.status_code == 404
    assert client.post(url(), {"token": SEGREDO}, content_type="application/json").status_code == 404
    for invalido in ("{", b"\xff"):
        assert entregar(invalido) == 400
    settings.FALAE_TELEGRAM_WEBHOOK_TOKEN = ""
    assert entregar(mensagem()) == 404
    settings.FALAE_TELEGRAM_WEBHOOK_TOKEN = settings.FALAE_TELEGRAM_BOT_TOKEN
    resposta = client.post(
        url(),
        mensagem(),
        content_type="application/json",
        HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN=settings.FALAE_TELEGRAM_BOT_TOKEN,
    )
    assert resposta.status_code == 404
    assert not fila


@pytest.fixture
def alerta(monkeypatch):
    relatar = Mock()
    monkeypatch.setattr("falae.robo.entrada.report_error", relatar)
    return relatar


def test_webhook_confirma_entregas_nao_suportadas_sem_expor_dados(alerta, fila):
    for dados, identificador in (
        ({}, None),
        ([], None),
        ({"update_id": True}, None),
        ({"update_id": "privado"}, None),
        ({"update_id": 2**63}, None),
        ({"update_id": 0, "message": {}}, 0),
        ({"update_id": 2, "futuro": "privado"}, 2),
        (mensagem(usuario=2**64), 1),
        (mensagem(date=2**62), 1),
        (mensagem(texto=[]), 1),
        (mensagem(chat={}), 1),
        (mensagem(**{"from": {}}), 1),
        (
            {
                "update_id": 3,
                "callback_query": {
                    "message": mensagem()["message"],
                    "from": {"id": USUARIO, "is_bot": False},
                    "data": [],
                    "id": "privado",
                },
            },
            3,
        ),
    ):
        alerta.reset_mock()
        assert entregar(dados) == 200
        alerta.assert_called_once_with(
            "Falaê: entrega do Telegram não suportada", {"update_id": identificador}, "warning"
        )
    assert not fila
    assert set(EventoTelegram.objects.values_list("id_atualizacao_telegram", flat=True)) == {0, 1, 2, 3}
    assert EventoTelegram.objects.get(id_atualizacao_telegram=2).dados["futuro"] == "privado"


def test_webhook_mensagem_inacessivel_registra_sem_acionar_botao_antigo(alerta, fila):
    callback = {
        "from": mensagem()["message"]["from"],
        "message": {"chat": {"id": USUARIO, "type": "private"}, "date": 0, "message_id": 10},
        "id": "privado",
        "data": "suporte:sim",
    }
    assert entregar({"update_id": 3, "callback_query": callback}) == 200
    alerta.assert_called_once_with("Falaê: entrega do Telegram não suportada", {"update_id": 3}, "warning")
    assert not fila and not ConversaTelegram.objects.exists()
    evento = EventoTelegram.objects.get()
    assert evento.resultado == EventoTelegram.Resultado.SUPRIMIDO
    assert "callback_query" in evento.dados and "data" not in evento.dados["callback_query"]


@pytest.mark.parametrize("operacao", ["extrair", "registrar", "enfileirar"])
def test_webhook_erro_inesperado_sem_dados(operacao, monkeypatch, alerta, fila):
    monkeypatch.setattr(f"falae.robo.entrada.{operacao}", Mock(side_effect=ValueError("privado")))
    assert entregar(mensagem(42, "privado")) == 500
    alerta.assert_called_once_with(
        "Falaê: falha no webhook do Telegram", {"operacao": operacao, "update_id": 42, "erro": "ValueError"}, "error"
    )
    assert not fila


@pytest.mark.parametrize("tipo_chat", ["group", "supergroup"])
@pytest.mark.parametrize("campo", ["message", "edited_message", "my_chat_member", "callback_query"])
def test_grupo_registra_uma_vez_sem_interagir(fila, api, alerta, tipo_chat, campo):
    grupo = {"type": tipo_chat, "id": -(2**42 + 21)}
    item = mensagem(chat=grupo, texto="/start segredo-grupo")["message"]
    if campo == "my_chat_member":
        item = {
            "chat": grupo,
            "from": item["from"],
            "date": item["date"],
            "old_chat_member": {"status": "left"},
            "new_chat_member": {"status": "member"},
        }
    elif campo == "callback_query":
        item = {"message": item, "id": "privado", "data": "falae:ideia", "from": item["from"]}
    dados = {"update_id": 42, campo: item}
    assert paralelo(entregar, dados, dados) == [200, 200]
    evento = EventoTelegram.objects.get()
    assert evento.id_conversa_telegram == grupo["id"] and evento.id_usuario_telegram == USUARIO
    assert evento.id_atualizacao_telegram == 42 and evento.dados["update_id"] == 42
    assert evento.resultado == EventoTelegram.Resultado.SUPRIMIDO and evento.tentativas == 0
    assert evento.edicao == (campo == "edited_message")
    assert campo in evento.dados and "segredo-grupo" not in str(evento.dados) and "privado" not in str(evento.dados)
    if campo == "my_chat_member":
        assert evento.dados[campo]["new_chat_member"]["status"] == "member"
    assert not evento.id_arquivo_cifrado and not evento.conteudo_temporario_cifrado
    assert not ConversaTelegram.objects.exists() and not SolicitacaoVinculo.objects.exists()
    assert not fila and not robo.recuperar()
    assert not api.mock_calls
    alerta.assert_not_called()


def test_voz_no_grupo_nao_vira_contribuicao_nem_altera_o_vinculo(fila, api):
    vinculo = vincular()
    grupo = {"type": "supergroup", "id": -12345}
    dados = mensagem(chat=grupo, texto=None, voice={"duration": 45, "file_id": "nao-baixar"})
    assert entregar(dados) == 200
    evento = EventoTelegram.objects.get()
    assert evento.dados["message"]["voice"] == {"duration": 45}
    assert not evento.id_arquivo_cifrado and not Audio.objects.exists()
    assert not fila and not api.mock_calls
    assert (
        entregar(
            {
                "update_id": 2,
                "my_chat_member": {
                    "chat": grupo,
                    "from": dados["message"]["from"],
                    "date": dados["message"]["date"],
                    "new_chat_member": {"status": "kicked"},
                },
            }
        )
        == 200
    )
    vinculo.refresh_from_db()
    assert not vinculo.bloqueado and not fila
    assert interagir(fila, 3, "/ajuda").resposta.resultado == EventoTelegram.Resultado.ENVIADO
    api.download_file.assert_not_called()
    api.send_message.assert_called_once()


def test_registra_robos_canais_e_eventos_sem_remetente(fila, alerta):
    dados = mensagem()
    dados["message"]["from"]["is_bot"] = True
    assert entregar(dados) == 200
    canal = {"chat": {"id": -501, "type": "channel"}, "message_id": 71, "text": "Texto do canal"}
    assert entregar({"update_id": 2, "channel_post": canal}) == 200
    assert entregar({"update_id": 3, "poll": {"id": "123", "question": "Tudo bem?"}}) == 200
    assert not fila and not ConversaTelegram.objects.exists()
    eventos = EventoTelegram.objects.filter(resultado=EventoTelegram.Resultado.SUPRIMIDO)
    assert eventos.count() == 3
    recebido = eventos.get(id_atualizacao_telegram=2)
    assert recebido.id_usuario_telegram is None and recebido.id_conversa_telegram == -501
    assert recebido.dados["channel_post"]["text"] == "Texto do canal"
    enquete = eventos.get(id_atualizacao_telegram=3)
    assert enquete.id_usuario_telegram is None and enquete.id_conversa_telegram is None
    assert enquete.dados["poll"]["question"] == "Tudo bem?"


def test_tipo_novo_preserva_conteudo_uma_vez_sem_vazar_segredos(fila, alerta, api):
    item = {"from": {"id": 432}, "text": "Mensagem", "file_id": "arquivo-secreto", "token": "privado"}
    atualizacao = {"update_id": 903, "tipo_novo": item}
    assert paralelo(entregar, atualizacao, atualizacao) == [200, 200]
    entrada = EventoTelegram.objects.get()
    assert entrada.dados["tipo_novo"]["text"] == "Mensagem"
    assert "arquivo-secreto" not in str(entrada.dados) and "privado" not in str(entrada.dados)
    assert entrada.id_usuario_telegram == 432 and entrada.id_conversa_telegram is None
    assert not fila and not api.mock_calls
    assert not robo.recuperar()


def test_falha_ao_registrar_formato_novo_pede_reentrega(fila, alerta, monkeypatch):
    monkeypatch.setattr("falae.robo.entrada.registrar", Mock(side_effect=OperationalError("banco")))
    assert entregar({"update_id": 8, "futuro": {"text": "Guardar"}}) == 503
    assert not fila


def test_homologacao_preserva_outra_conversa_sem_interagir(settings, fila, api):
    settings.ENV_TYPE = "development"
    cliente = Client(HTTP_X_FALAE_HOMOLOGACAO="registrar")
    dados = mensagem(7, "Não estou participando do teste", 555)
    assert entregar(dados, cliente) == 200
    assert entregar(dados, cliente) == 200
    entrada = EventoTelegram.objects.get()
    assert entrada.resultado == EventoTelegram.Resultado.SUPRIMIDO
    assert entrada.dados["message"]["text"] == "Não estou participando do teste"
    assert entrada.id_usuario_telegram == 555 and entrada.id_conversa_telegram == 555
    assert not fila and not api.mock_calls and not ConversaTelegram.objects.exists()


def test_identificacao_nao_consumiu_o_comando_de_teste(settings, fila, api):
    settings.ENV_TYPE = "development"
    dados = mensagem(7, "/start")
    assert entregar(dados, Client(HTTP_X_FALAE_HOMOLOGACAO="identificar")) == 200
    entrada = EventoTelegram.objects.get()
    assert entrada.dados["message"]["text"] == "/start" and not fila
    assert entregar(dados) == 200
    executar(fila)
    assert entregar(dados) == 200
    executar(fila)
    entrada.refresh_from_db()
    assert entrada.resultado == EventoTelegram.Resultado.PROCESSADO
    assert EventoTelegram.objects.filter(id_atualizacao_telegram=7).count() == 1
    api.send_message.assert_called_once()


def test_controle_de_homologacao_nao_afeta_producao(settings, fila):
    settings.ENV_TYPE = "production"
    assert entregar(mensagem(), Client(HTTP_X_FALAE_HOMOLOGACAO="registrar")) == 200
    assert len(fila) == 1


def test_webhook_falha_de_conexao_com_a_fila(monkeypatch, alerta):
    monkeypatch.setattr("falae.robo.entrada.enfileirar", Mock(side_effect=ConnectionError()))
    assert entregar(mensagem()) == 503
    alerta.assert_not_called()


def test_fila_indisponivel_repeticao_e_recuperacao(monkeypatch, api, fila):
    with monkeypatch.context() as contexto:
        contexto.setattr(robo, "fila", Mock(side_effect=ConnectionError()))
        assert entregar(mensagem()) == 503
        assert entregar(mensagem(2)) == 503
    assert entregar(mensagem()) == 200
    EventoTelegram.objects.filter(id_atualizacao_telegram=2).update(recebido_em=timezone.now() - timedelta(minutes=4))
    robo.recuperar()
    executar(fila)
    assert api.send_message.call_count == 2


def test_duplicado_concorrente(fila, api):
    assert paralelo(entregar, mensagem(), mensagem()) == [200, 200]
    executar(fila)
    assert api.send_message.call_count == 1


def test_historico_e_aviso_desde_o_primeiro_contato_sem_convite(fila, api):
    entrada = interagir(fila, 1, "/start")
    envio = api.send_message.call_args
    assert not envio.kwargs["reply_markup"]
    assert "contato@brasil.io" in str(envio) and "privacidade" in str(envio)
    assert "fala espontânea em Português" in envio.args[1]
    assert "acompanhar o uso do robô e prestar suporte" in envio.args[1]
    assert "suas mensagens" in envio.args[1] and "seu perfil do Telegram" in envio.args[1]
    assert "autorização" not in envio.args[1] and "Podemos guardar" not in envio.args[1]
    assert entrada.dados["message"]["text"] == "/start"
    assert entrada.dados["message"]["from"]["username"] == "teste"
    assert entrada.enviado_em and entrada.recebido_em and entrada.resultado == EventoTelegram.Resultado.PROCESSADO
    assert entrada.resposta.dados["texto"] == envio.args[1]
    assert "oculto" not in str(entrada.resposta.dados)
    assert entrada.resposta.dados["resposta"]["message_id"] == 90
    assert entrada.resposta.enviado_em == ConversaTelegram.objects.get().aviso_em
    assert entrada.resposta.resultado == EventoTelegram.Resultado.ENVIADO
    seguinte = interagir(fila, 2, "Ainda não tenho conta")
    assert seguinte.dados["message"]["text"] == "Ainda não tenho conta"
    assert "privacidade" not in seguinte.resposta.dados["texto"]
    assert not Aceite.objects.exists() and not VinculoTelegram.objects.exists()


def test_voz_de_desconhecido_nao_e_contribuicao(fila, api, monkeypatch):
    receber = Mock()
    monkeypatch.setattr("falae.audio.recepcao.receber", receber)
    entrada = interagir(fila, 1, None, voice={"file_id": "arquivo", "duration": 45})
    assert entrada.dados["message"]["voice"] == {"duration": 45}
    assert not entrada.id_arquivo_cifrado and not Audio.objects.exists()
    assert entrada.resposta.tipo == EventoTelegram.Tipo.ORIENTACAO
    receber.assert_not_called()
    api.download_file.assert_not_called()


def test_edicao_segredo_aninhado_e_recusa(fila, api):
    vincular()
    dados = mensagem(
        1,
        "/start segredo",
        caption="código 000012",
        reply_to_message={
            "message_id": 7,
            "date": int(timezone.now().timestamp()),
            "voice": {"file_id": "oculto"},
            "text": "/start outro",
        },
    )
    dados["edited_message"] = dados.pop("message")
    assert entregar(dados) == 200
    executar(fila)
    entrada = EventoTelegram.objects.get()
    assert entrada.edicao and entrada.dados and not api.send_message.called
    assert not any(segredo in str(entrada.dados) for segredo in ("oculto", "000012", "segredo", "outro"))
    recusada = interagir(fila, 2, None, voice={"file_id": "voz123"}, forward_origin={"type": "user"})
    assert "voz123" not in str(vars(recusada)) and "encaminhad" in str(api.send_message.call_args)


def test_limite_movel_atomico_nao_afeta_comandos(fila, api):
    for numero in range(1, 6):
        assert entregar(mensagem(numero)) == 200
    paralelo(lambda item: item[0](item[1]), *fila.copy())
    fila.clear()
    assert api.send_message.call_count == 3
    assert EventoTelegram.objects.filter(resultado=EventoTelegram.Resultado.SUPRIMIDO).count() == 2
    interagir(fila, 6, "/ajuda")
    assert api.send_message.call_count == 4
    EventoTelegram.objects.filter(direcao=EventoTelegram.Direcao.SAIDA).update(
        alterado_em=timezone.now() - timedelta(hours=1)
    )
    interagir(fila, 7)
    assert api.send_message.call_count == 5


def vincular():
    pessoa = participante_ativo()
    Piloto.objects.update(aberto_desde=timezone.now() - timedelta(minutes=3))
    return VinculoTelegram.objects.create(
        participante=pessoa,
        id_usuario_telegram=USUARIO,
        id_conversa_telegram=USUARIO,
        criado_em=timezone.now() - timedelta(minutes=2),
    )


def test_arquivo_transitorio_e_429_sem_reimportar(fila, api, monkeypatch):
    vincular()
    receber = Mock(return_value="Gravação de 1 minuto.")
    monkeypatch.setattr("falae.audio.recepcao.receber", receber)
    api.send_message.side_effect = [TelegramRateLimited("sendMessage", 60), {"message_id": 22}]
    assert entregar(mensagem(1, None, voice={"file_id": "recuperavel"})) == 200
    assert "recuperavel" not in str(vars(EventoTelegram.objects.get()))
    executar(fila)
    entrada = EventoTelegram.objects.get(id_atualizacao_telegram=1)
    assert not entrada.id_arquivo_cifrado and receber.call_args.args[-1] == "recuperavel"
    assert entrada.resposta.proxima_tentativa_em > timezone.now() + timedelta(seconds=55)
    EventoTelegram.objects.filter(pk=entrada.resposta.pk).update(
        proxima_tentativa_em=timezone.now() - timedelta(minutes=3)
    )
    robo.recuperar()
    executar(fila)
    assert receber.call_count == 1 and api.send_message.call_count == 2
