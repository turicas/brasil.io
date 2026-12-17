import json
import multiprocessing
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from datetime import timezone as fuso
from threading import Barrier
from time import sleep
from unittest.mock import Mock

import django_rq
import pytest
import requests
from django.core.management import CommandError, call_command
from django.db import OperationalError, connection, connections
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from model_bakery import baker
from redis import Redis

from falae import robo
from falae.audio.recepcao import Recusa
from falae.fila import FalhaDeFila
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
    assert interagir(fila, 3, "/ajuda").respostas.get().resultado == EventoTelegram.Resultado.ENVIADO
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
    assert entrada.respostas.get().dados["texto"] == envio.args[1]
    assert "oculto" not in str(entrada.respostas.get().dados)
    assert entrada.respostas.get().dados["resposta"]["message_id"] == 90
    assert entrada.respostas.get().enviado_em == ConversaTelegram.objects.get().aviso_em
    assert entrada.respostas.get().resultado == EventoTelegram.Resultado.ENVIADO
    seguinte = interagir(fila, 2, "Ainda não tenho conta")
    assert seguinte.dados["message"]["text"] == "Ainda não tenho conta"
    assert "privacidade" not in seguinte.respostas.get().dados["texto"]
    assert not Aceite.objects.exists() and not VinculoTelegram.objects.exists()


def test_voz_de_desconhecido_nao_e_contribuicao(fila, api, monkeypatch):
    receber = Mock()
    monkeypatch.setattr("falae.audio.recepcao.receber", receber)
    entrada = interagir(fila, 1, None, voice={"file_id": "arquivo", "duration": 45})
    assert entrada.dados["message"]["voice"] == {"duration": 45}
    assert not entrada.id_arquivo_cifrado and not Audio.objects.exists()
    assert entrada.respostas.get().tipo == EventoTelegram.Tipo.ORIENTACAO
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
    assert entrada.respostas.get().proxima_tentativa_em > timezone.now() + timedelta(seconds=55)
    EventoTelegram.objects.filter(pk=entrada.respostas.get().pk).update(
        proxima_tentativa_em=timezone.now() - timedelta(minutes=3)
    )
    robo.recuperar()
    executar(fila)
    assert receber.call_count == 1 and api.send_message.call_count == 2


def gerar(client, pessoa):
    client.force_login(pessoa.usuario)
    endereco = reverse("falae:telegram")
    assert client.post(endereco, {"acao": "gerar"}).status_code == 302
    pagina = client.get(endereco)
    html = pagina.content.decode()
    comando = re.search("/start [A-Za-z0-9_-]+", html)[0]
    assert "https://t.me/falae_bot?start=" + comando.split()[1] in html
    assert "data:image/" in html and "googletagmanager" not in html
    assert 'id="fuso_horario"' in html and 'name="fuso_horario"' in html
    assert "no-store" in pagina["Cache-Control"]
    assert pagina["Referrer-Policy"] == "same-origin"
    assert "falae/telegram.css" in html and "falae/base.css" in html
    return comando


def codigo(api):
    return re.search(r"\b\d{6}\b", api.send_message.call_args.args[1])[0]


def confirmar(client, senha):
    return client.post(
        reverse("falae:telegram"), {"acao": "confirmar", "codigo": senha, "fuso_horario": "America/Recife"}
    )


def test_fluxo_e_reuso(client, api, fila, monkeypatch):
    ativar = Mock()
    monkeypatch.setattr("falae.lembrete.ativar", ativar)
    pessoa = participante_ativo()
    comando = gerar(client, pessoa)
    interagir(fila, 1, comando)
    senha = codigo(api)
    interagir(fila, 2, comando, USUARIO + 1)
    assert not re.search(r"\b\d{6}\b", str(api.send_message.call_args))
    assert not VinculoTelegram.objects.exists()
    assert confirmar(client, senha).status_code == 302
    executar(fila)
    vinculo = VinculoTelegram.objects.get()
    assert vinculo.id_usuario_telegram == USUARIO
    ativar.assert_called_once_with(vinculo, "America/Recife")
    assert "lembretes" in str(api.send_message.call_args)
    for segredo in (senha, comando):
        assert segredo not in str(list(EventoTelegram.objects.values_list("dados", flat=True)))
        assert segredo not in str(vars(SolicitacaoVinculo.objects.get()))
    interagir(fila, 3, "/start")
    assert "lembretes" in str(api.send_message.call_args)
    assert SolicitacaoVinculo.objects.count() == 1


def bloqueio(numero, data):
    dados = mensagem(numero, None, date=data)
    dados["my_chat_member"] = dados.pop("message")
    dados["my_chat_member"]["new_chat_member"] = {"status": "kicked"}
    return dados


def test_start_com_token_retoma_e_permite_confirmar_apos_bloqueio(client, api, fila, monkeypatch):
    monkeypatch.setattr("falae.lembrete.ativar", Mock())
    pessoa = participante_ativo()
    comando = gerar(client, pessoa)
    data = int(timezone.now().timestamp())
    assert entregar(bloqueio(1, data)) == 200
    executar(fila)
    entrada = interagir(fila, 3, comando, date=data)
    assert entregar(bloqueio(2, data)) == 200
    executar(fila)
    conversa = ConversaTelegram.objects.get()
    assert not conversa.bloqueado and conversa.estado_update_id == 3
    assert entrada.respostas.get().tipo == EventoTelegram.Tipo.CODIGO
    assert not VinculoTelegram.objects.exists()
    assert confirmar(client, codigo(api)).status_code == 302
    assert VinculoTelegram.objects.get().participante == pessoa


@pytest.mark.parametrize("fila_invertida", [False, True])
@pytest.mark.parametrize("numero,atraso", [(1, 0), (3, 1)])
def test_start_com_token_atrasado_preserva_link(client, api, fila, fila_invertida, numero, atraso):
    comando = gerar(client, participante_ativo())
    data = int(timezone.now().timestamp())
    if fila_invertida:
        assert entregar(mensagem(numero, comando, date=data - atraso)) == 200
    assert entregar(bloqueio(2, data)) == 200
    fila.reverse()
    executar(fila)
    if not fila_invertida:
        interagir(fila, numero, comando, date=data - atraso)
    pedido = SolicitacaoVinculo.objects.get()
    assert not pedido.usada_em and not pedido.id_usuario_telegram and pedido.token_cifrado and not pedido.hmac_codigo
    assert ConversaTelegram.objects.get().bloqueado
    entrada = EventoTelegram.objects.get(id_atualizacao_telegram=numero)
    assert entrada.resultado == EventoTelegram.Resultado.SUPRIMIDO and not entrada.solicitacao_vinculo_id
    api.send_message.assert_not_called()
    assert interagir(fila, 4, comando, date=data).respostas.get().tipo == EventoTelegram.Tipo.CODIGO


@pytest.mark.parametrize("com_token", [True, False])
def test_retomada_nao_revalida_codigo_anterior_ao_bloqueio(client, api, fila, monkeypatch, com_token):
    monkeypatch.setattr("falae.lembrete.ativar", Mock())
    interagir(fila, 1, gerar(client, participante_ativo()))
    antigo = codigo(api)
    data = int(timezone.now().timestamp())
    assert entregar(bloqueio(2, data)) == 200
    executar(fila)
    outra_conta = Client(HTTP_USER_AGENT="teste")
    comando = gerar(outra_conta, participante_ativo()) if com_token else "/start"
    interagir(fila, 3, comando, date=data)
    confirmar(client, antigo)
    assert not VinculoTelegram.objects.exists()
    if com_token:
        assert confirmar(outra_conta, codigo(api)).status_code == 302


def test_start_com_token_anterior_ao_403_na_fila_nao_consume_link(client, api, fila):
    from project.contrib.telegram import TelegramBotBlocked

    comando = gerar(client, participante_ativo())
    assert entregar(mensagem(1, comando)) == 200
    assert entregar(mensagem(2, "/ajuda")) == 200
    api.send_message.side_effect = TelegramBotBlocked("sendMessage", 403)
    fila.reverse()
    executar(fila)
    assert ConversaTelegram.objects.get().bloqueado
    assert not SolicitacaoVinculo.objects.get().usada_em
    api.send_message.side_effect = None
    assert interagir(fila, 3, comando).respostas.get().tipo == EventoTelegram.Tipo.CODIGO


def test_start_com_token_preserva_primeira_conta_com_fila_invertida(client, api, fila):
    comando = gerar(client, participante_ativo())
    assert entregar(mensagem(1, comando)) == 200
    assert entregar(mensagem(2, comando, USUARIO + 1)) == 200
    fila.reverse()
    executar(fila)
    assert SolicitacaoVinculo.objects.get().id_usuario_telegram == USUARIO
    assert EventoTelegram.objects.get(tipo=EventoTelegram.Tipo.CODIGO).id_usuario_telegram == USUARIO


def test_start_com_token_nao_substitui_vinculo_nem_reativa_lembrete(client, api, fila, monkeypatch):
    vinculo = vincular()
    ativar = Mock()
    monkeypatch.setattr("falae.lembrete.ativar", ativar)
    comando = gerar(client, participante_ativo())
    data = int(timezone.now().timestamp())
    assert entregar(bloqueio(1, data)) == 200
    executar(fila)
    entrada = interagir(fila, 2, comando, date=data)
    assert entrada.respostas.get().tipo == EventoTelegram.Tipo.INSTRUCOES
    atual = VinculoTelegram.objects.get()
    assert atual.participante_id == vinculo.participante_id and not atual.bloqueado
    assert not SolicitacaoVinculo.objects.get().usada_em
    ativar.assert_not_called()


def test_substituicao_expiracao_e_quinta_falha(client, api, fila):
    pessoa = participante_ativo()
    antigo = gerar(client, pessoa)
    novo = gerar(client, pessoa)
    interagir(fila, 1, antigo)
    assert not re.search(r"\b\d{6}\b", str(api.send_message.call_args))
    assert entregar(mensagem(2, novo)) == 200
    SolicitacaoVinculo.objects.update(expira_em=timezone.now() - timedelta(seconds=1))
    executar(fila)
    assert not re.search(r"\b\d{6}\b", str(api.send_message.call_args))
    interagir(fila, 3, gerar(client, pessoa))
    senha = codigo(api)
    for _ in range(5):
        confirmar(client, "111111" if senha != "111111" else "222222")
    confirmar(client, senha)
    assert not VinculoTelegram.objects.exists() and SolicitacaoVinculo.objects.filter(tentativas_incorretas=5).exists()


def test_confirmacao_simultanea(client, api, fila, monkeypatch):
    monkeypatch.setattr("falae.lembrete.ativar", Mock())
    clientes = [client, Client(HTTP_USER_AGENT="test")]
    senhas = []
    for indice, cliente in enumerate(clientes, 1):
        interagir(fila, indice, gerar(cliente, participante_ativo()))
        senhas.append(codigo(api))
    paralelo(lambda item: confirmar(*item), *zip(clientes, senhas))
    assert VinculoTelegram.objects.count() == 1


def test_pausa_e_revogacao(client, api, fila):
    pessoa = participante_ativo()
    interagir(fila, 1, gerar(client, pessoa))
    senha = codigo(api)
    Piloto.objects.update(pausado=True)
    confirmar(client, senha)
    interagir(fila, 2, "/start")
    assert "pausa" in str(api.send_message.call_args)
    Piloto.objects.update(pausado=False)
    pessoa.usuario.groups.clear()
    confirmar(client, senha)
    assert not VinculoTelegram.objects.exists()


@pytest.mark.parametrize(
    "erro,resultado",
    [
        (400, EventoTelegram.Resultado.AUSENTE),
        (403, EventoTelegram.Resultado.BLOQUEADO),
        (500, EventoTelegram.Resultado.INCERTO),
    ],
)
def test_resposta_api_sem_reenvio(erro, resultado, fila, monkeypatch):
    pausar = Mock()
    monkeypatch.setattr("falae.lembrete.pausar", pausar)
    vinculo = vincular()
    resposta = requests.Response()
    resposta.status_code = erro
    resposta._content = (
        json.dumps(
            {"ok": False, "error_code": erro, "description": "bot was blocked by the user; replied message not found"}
        ).encode()
        if erro != 500
        else b""
    )
    resposta._content_consumed = True
    requisicao = Mock(return_value=resposta)
    monkeypatch.setattr("requests.Session.request", requisicao)
    entrada = interagir(fila, 1, "/ajuda")
    assert entrada.respostas.get().resultado == resultado
    assert entregar(mensagem(1, "/ajuda")) == 200
    executar(fila)
    assert requisicao.call_count == 1
    if erro == 403:
        pausar.assert_called_once_with(vinculo)
        assert not robo.enviar_lembrete(vinculo, "oi", "lembrete")
        assert requisicao.call_count == 1


def test_lembrete_idempotente(fila, api):
    vinculo = vincular()
    for _ in range(2):
        assert robo.enviar_lembrete(vinculo, "Convite", "hoje")
    assert api.send_message.call_count == 1
    assert EventoTelegram.objects.get().dados["texto"] == "Convite"


def test_configuracao_sem_segredos(api, capsys):
    api.me = {"username": "outro"}
    with pytest.raises(CommandError) as erro:
        call_command("configurar_robo_falae")
    assert "123:teste" not in str(erro.value) and not api.setup_webhook.called
    api.me = {"username": "falae_bot"}
    api.webhook_info.return_value = {
        "url": "https://example.org" + url(),
        "allowed_updates": ["message", "edited_message", "callback_query", "my_chat_member"],
    }
    api.commands.return_value = [{"command": "start"}, {"command": "ajuda"}]
    call_command("configurar_robo_falae")
    saida = capsys.readouterr().out
    assert SEGREDO not in saida and "/start e /ajuda." in saida
    api.commands.return_value = [{"command": "start"}, {"command": "ajudar"}]
    with pytest.raises(CommandError, match=r"/start e /ajuda\."):
        call_command("configurar_robo_falae", "--conferir")
    api.setup_webhook.assert_called_once_with("https://example.org" + url(), secret_token=SEGREDO)
    assert [item["command"] for item in api.set_commands.call_args.args[0]] == ["start", "ajuda"]


def test_admin_restrito_cronologico_sem_consultas_por_linha(client):
    equipe = baker.make("auth.User", is_active=True, is_staff=True)
    endereco = reverse("admin:falae_eventotelegram_changelist")
    client.force_login(equipe)
    assert client.get(endereco).status_code == 403
    equipe.is_superuser = True
    equipe.save()
    quantidades = []
    for total in [1, 12]:
        for _ in range(total):
            EventoTelegram.objects.create(
                tipo=EventoTelegram.Tipo.TEXTO,
                id_usuario_telegram=USUARIO,
                id_conversa_telegram=USUARIO,
                enviado_em=timezone.now(),
            )
        with CaptureQueriesContext(connection) as consultas:
            resposta = client.get(endereco, {"q": str(USUARIO)})
        assert resposta.status_code == 200 and resposta.context["cl"].result_count == EventoTelegram.objects.count()
        quantidades.append(len(consultas))
    assert quantidades[0] == quantidades[1]
    assert (
        client.post(
            reverse("admin:falae_eventotelegram_change", args=[EventoTelegram.objects.first().pk]), {}
        ).status_code
        == 403
    )


def test_citacao_da_api_sem_conteudo_anterior_e_sem_midia(fila, api):
    vincular()
    citada = {"date": 1, "message_id": 12, "text": "antes do aceite", "voice": {"file_id": "id-recuperavel"}}
    api.send_message.return_value = {"message_id": 13, "reply_to_message": citada}
    entrada = interagir(fila, 1, "mensagem posterior", reply_to_message=citada)
    for dados in (entrada.dados, entrada.respostas.get().dados):
        assert "antes do aceite" not in str(dados)
        assert "id-recuperavel" not in str(dados)
    assert entrada.id_mensagem_respondida == 12


@pytest.mark.parametrize("acao", ["suporte:sim", "suporte:nao", "desconhecida"])
def test_botao_antigo_ou_invalido_fica_no_historico_sem_alterar_participacao(acao, fila, api, alerta):
    mensagem_bot = mensagem()["message"]
    callback = {"id": "botao", "message": mensagem_bot, "from": mensagem_bot["from"], "data": acao}
    assert entregar({"update_id": 2, "callback_query": callback}) == 200
    assert not fila and not ConversaTelegram.objects.exists()
    evento = EventoTelegram.objects.get()
    assert evento.resultado == EventoTelegram.Resultado.SUPRIMIDO
    assert "callback_query" in evento.dados and "data" not in evento.dados["callback_query"]
    assert not Aceite.objects.exists() and not VinculoTelegram.objects.exists()
    api.answer_callback_query.assert_not_called()
    entrada = interagir(fila, 3, "/ajuda")
    assert entrada.tipo == entrada.respostas.get().tipo == EventoTelegram.Tipo.AJUDA
    assert entrada.dados["message"]["text"] == "/ajuda"
    assert not api.send_message.call_args.kwargs["reply_markup"]
    assert "/ajuda -" in entrada.respostas.get().dados["texto"]
    assert entrada.respostas.get().dados["texto"] == api.send_message.call_args.args[1]


def test_comando_antigo_nao_e_alternativa(fila, api):
    entrada = interagir(fila, 1, "/ajudar")
    assert entrada.tipo == EventoTelegram.Tipo.TEXTO and entrada.respostas.get().tipo == EventoTelegram.Tipo.ORIENTACAO
    assert "/ajudar" not in entrada.respostas.get().dados["texto"]
    assert interagir(fila, 2, "/ajuda@falae_bot").tipo == EventoTelegram.Tipo.AJUDA


def test_bloqueio_e_retomada_sem_reativacao(fila, api, monkeypatch):
    from project.contrib.telegram import TelegramBotBlocked

    vinculo = vincular()
    pausar = Mock()
    ativar = Mock()
    monkeypatch.setattr("falae.lembrete.pausar", pausar)
    monkeypatch.setattr("falae.lembrete.ativar", ativar)
    api.send_message.side_effect = [TelegramBotBlocked("sendMessage", 403), {"message_id": 15}]
    interagir(fila, 1, "/ajuda")
    agora = int(timezone.now().timestamp())
    ConversaTelegram.objects.update(
        bloqueada_em=timezone.datetime.fromtimestamp(agora, tz=fuso.utc) + timedelta(microseconds=1)
    )
    interagir(fila, 2, "/ajuda")
    assert api.send_message.call_count == 1
    interagir(fila, 3, "/start", date=agora)
    vinculo.refresh_from_db()
    assert not vinculo.bloqueado and api.send_message.call_count == 2
    assert pausar.call_count == 2 and not ativar.called


def test_falha_apos_redis_aceitar_nao_repete_resposta(fila, api):
    def aceitar_e_falhar(funcao, chave, **opcoes):
        fila.append((funcao, chave))
        raise ConnectionError()

    robo.fila().enqueue.side_effect = aceitar_e_falhar
    assert entregar(mensagem()) == 503
    assert entregar(mensagem()) == 503
    executar(fila)
    assert entregar(mensagem()) == 200
    assert api.send_message.call_count == 1


def test_nao_conserva_referencia_sem_vinculo_ou_apos_pausa(fila, api, monkeypatch):
    receber = Mock()
    monkeypatch.setattr("falae.audio.recepcao.receber", receber)
    assert entregar(mensagem(1, None, voice={"file_id": "voz"})) == 200
    assert not EventoTelegram.objects.get().id_arquivo_cifrado
    vincular()
    executar(fila)
    assert entregar(mensagem(2, None, voice={"file_id": "outra"})) == 200
    Piloto.objects.update(pausado=True)
    executar(fila)
    assert not receber.called and not EventoTelegram.objects.exclude(id_arquivo_cifrado="").exists()


def test_cota_geral_esgotada_nao_silencia_recusas_de_voz(fila, api, monkeypatch):
    vincular()
    monkeypatch.setattr("falae.audio.recepcao.receber", Mock(side_effect=Recusa("Gravação curta demais.")))
    interagir(fila, 1, "/desconhecido")
    interagir(fila, 2, None, animation={}, document={})
    interagir(fila, 3, None, photo=[{}])
    assert interagir(fila, 4, None, sticker={}).respostas.get().resultado == EventoTelegram.Resultado.SUPRIMIDO
    curta = interagir(fila, 5, None, voice={"file_id": "arquivo"})
    encaminhada = interagir(fila, 6, None, voice={"file_id": "voz"}, forward_origin={"type": "user"})
    assert curta.respostas.get().resultado == encaminhada.respostas.get().resultado == EventoTelegram.Resultado.ENVIADO
    assert "curta demais" in curta.respostas.get().dados["texto"]
    assert "encaminhad" in encaminhada.respostas.get().dados["texto"]
    assert api.send_message.call_count == 5


def test_dez_avisos_de_voz_nao_limitam_textos_comandos_nem_confirmacoes(fila, api, monkeypatch):
    vincular()
    receber = Mock(side_effect=[Recusa("Gravação curta demais.")] * 9 + ["Obrigado!"])
    monkeypatch.setattr("falae.audio.recepcao.receber", receber)
    for numero in range(1, 10):
        interagir(fila, numero, None, voice={"file_id": "arquivo"})
    encaminhada = {"voice": {"file_id": "voz"}, "forward_origin": {"type": "user"}}
    for numero in (10, 11):
        assert entregar(mensagem(numero, None, **encaminhada)) == 200
    paralelo(lambda item: item[0](item[1]), *fila.copy())
    fila.clear()
    assert api.send_message.call_count == 10
    suprimida = EventoTelegram.objects.get(resultado=EventoTelegram.Resultado.SUPRIMIDO)
    assert "dez" in suprimida.motivo and suprimida.tentativas == 0
    for numero in range(12, 15):
        assert interagir(fila, numero).respostas.get().resultado == EventoTelegram.Resultado.ENVIADO
    assert interagir(fila, 15).respostas.get().resultado == EventoTelegram.Resultado.SUPRIMIDO
    interagir(fila, 16, "/ajuda")
    interagir(fila, 17, None, voice={"file_id": "arquivo"})
    assert receber.call_count == 10
    assert api.send_message.call_count == 15 and "Obrigado!" in str(api.send_message.call_args)


def test_janela_de_voz_libera_uma_vaga_sem_reenviar_nem_contar_reentrega(fila, api):
    vincular()
    encaminhada = {"voice": {"file_id": "voz"}, "forward_origin": {"type": "user"}}
    primeira = interagir(fila, 1, None, **encaminhada)
    for numero in range(1, 12):
        interagir(fila, numero, None, **encaminhada)
    assert api.send_message.call_count == 10
    EventoTelegram.objects.filter(pk=primeira.respostas.get().pk).update(
        alterado_em=timezone.now() - timedelta(hours=1)
    )
    assert interagir(fila, 12, None, **encaminhada).respostas.get().resultado == EventoTelegram.Resultado.ENVIADO
    assert interagir(fila, 13, None, **encaminhada).respostas.get().resultado == EventoTelegram.Resultado.SUPRIMIDO
    assert (
        interagir(fila, 14, None, usuario=USUARIO + 1, **encaminhada).respostas.get().resultado
        == EventoTelegram.Resultado.ENVIADO
    )
    assert api.send_message.call_count == 12


def test_codigo_nao_reenviado_apos_expiracao(client, fila, api):
    api.send_message.side_effect = TelegramRateLimited("sendMessage", 60)
    entrada = interagir(fila, 1, gerar(client, participante_ativo()))
    passado = timezone.now() - timedelta(minutes=4)
    SolicitacaoVinculo.objects.update(expira_em=passado)
    EventoTelegram.objects.filter(pk=entrada.respostas.get().pk).update(proxima_tentativa_em=passado)
    robo.recuperar()
    executar(fila)
    assert api.send_message.call_count == 1
    assert not EventoTelegram.objects.get(pk=entrada.respostas.get().pk).conteudo_temporario_cifrado
    assert not SolicitacaoVinculo.objects.get().hmac_codigo


def test_lote_fila_cheia_e_tentativas_esgotadas(monkeypatch, fila, api):
    from project.contrib.telegram import TelegramTransientError

    relatar = Mock()
    monkeypatch.setattr("falae.robo.tarefa.report_error", relatar)
    api.send_message.side_effect = TelegramTransientError("sendMessage")
    entrada = interagir(fila, 1, "/ajuda")
    saida = entrada.respostas.get()
    assert saida.proxima_tentativa_em >= saida.alterado_em + timedelta(seconds=30)
    assert not robo.recuperar()
    EventoTelegram.objects.filter(pk=saida.pk).update(
        proxima_tentativa_em=timezone.now() - timedelta(minutes=2), tentativas=7
    )
    robo.fila().count = 500
    with pytest.raises(FalhaDeFila):
        robo.recuperar()
    robo.fila().count = 0
    robo.recuperar()
    executar(fila)
    assert relatar.call_count == 1 and "Maria" not in str(relatar.call_args)
    saida.refresh_from_db()
    assert not saida.conteudo_temporario_cifrado and saida.resultado == EventoTelegram.Resultado.FALHA


def test_pedido_e_codigo_concorrentes_mesma_pessoa(client, api, fila, monkeypatch):
    ativar = Mock()
    monkeypatch.setattr("falae.lembrete.ativar", ativar)
    pessoa = participante_ativo()
    outro = Client(HTTP_USER_AGENT="test")
    outro.force_login(pessoa.usuario)
    comando = gerar(client, pessoa)
    assert paralelo(entregar, mensagem(1, comando), mensagem(2, comando, USUARIO + 1)) == [200, 200]
    executar(fila)
    senhas = re.findall(r"\b\d{6}\b", str(api.send_message.call_args_list))
    assert len(senhas) == 1
    paralelo(lambda cliente: confirmar(cliente, senhas[0]), client, outro)
    assert VinculoTelegram.objects.count() == 1 and ativar.call_count == 1


def test_configuracao_so_conferencia(monkeypatch, capsys):
    chamadas = []

    def responder(metodo, endereco, **opcoes):
        operacao = endereco.rsplit("/", 1)[-1]
        chamadas.append(operacao)
        valores = {
            "getMe": {"username": "falae_bot"},
            "getWebhookInfo": {
                "url": "https://example.org" + url(),
                "allowed_updates": ["callback_query", "my_chat_member", "message", "edited_message"],
            },
            "getMyCommands": [{"command": "start"}, {"command": "ajuda"}],
        }
        resposta = requests.Response()
        resposta.status_code = 200
        resposta._content = json.dumps({"ok": True, "result": valores[operacao]}).encode()
        resposta._content_consumed = True
        return resposta

    monkeypatch.setattr("requests.Session.request", Mock(side_effect=responder))
    call_command("configurar_robo_falae", "--conferir")
    assert chamadas == ["getMe", "getWebhookInfo", "getMyCommands"]
    saida = capsys.readouterr().out
    assert SEGREDO not in saida and "/start e /ajuda." in saida


def test_comando_ajuda_durante_pausa(fila, api):
    Piloto.objects.update(pausado=True)
    interagir(fila, 1, "/ajuda")
    assert "pausa" in str(api.send_message.call_args) and "/start" in str(api.send_message.call_args)


def test_aviso_de_bloqueio_antes_do_proximo_envio(fila, api, monkeypatch):
    vinculo = vincular()
    pausar = Mock()
    monkeypatch.setattr("falae.lembrete.pausar", pausar)
    dados = mensagem(1)["message"]
    dados["new_chat_member"] = {"status": "kicked"}
    assert entregar({"update_id": 1, "my_chat_member": dados}) == 200
    executar(fila)
    interagir(fila, 2, "/ajuda")
    assert not api.send_message.called
    pausar.assert_called_once_with(vinculo)


def test_verificador_sobrevive_so_ate_vencimento_sem_redis(fila, api, client, monkeypatch):
    interagir(fila, 1, gerar(client, participante_ativo()))
    SolicitacaoVinculo.objects.update(expira_em=timezone.now() - timedelta(minutes=1))
    monkeypatch.setattr(robo, "fila", Mock(side_effect=ConnectionError()))
    robo.recuperar()
    assert not SolicitacaoVinculo.objects.get().hmac_codigo


def test_falha_de_banco_antes_de_enfileirar(fila, monkeypatch):
    monkeypatch.setattr(EventoTelegram, "save", Mock(side_effect=OperationalError()))
    assert entregar(mensagem()) == 503
    assert not fila


def test_comando_configuracao_sem_https(api, settings):
    settings.FALAE_URL = "http://example.org/falae/"
    with pytest.raises(CommandError):
        call_command("configurar_robo_falae")
    assert not api.setup_webhook.called


def test_erro_de_integracao_sem_repetir_para_sempre(fila, api, monkeypatch):
    vincular()
    monkeypatch.setattr("falae.audio.recepcao.receber", Mock(side_effect=RuntimeError("não compartilhar")))
    entrada = interagir(fila, 1, None, voice={"file_id": "descartavel"})
    assert entrada.resultado == EventoTelegram.Resultado.RECUPERAVEL and "não compartilhar" not in str(vars(entrada))
    assert entrada.id_arquivo_cifrado and entrada.respostas.get().tipo == EventoTelegram.Tipo.FALHA_AUDIO
    api.send_message.assert_called_once()
    assert "reenviar" in api.send_message.call_args.args[1] and "não compartilhar" not in str(
        api.send_message.call_args
    )


def test_midia_invalida_pede_nova_gravacao_sem_alerta(fila, api, monkeypatch):
    vincular()
    relatar = Mock()
    monkeypatch.setattr("falae.robo.tarefa.report_error", relatar)
    api.download_file.side_effect = lambda arquivo, caminho: caminho.write_bytes(b"invalido")
    entrada = interagir(fila, 1, None, voice={"file_id": "descartavel"}, date=int(timezone.now().timestamp()) + 1)
    assert (
        entrada.resultado == EventoTelegram.Resultado.PROCESSADO
        and entrada.respostas.get().tipo == EventoTelegram.Tipo.ORIENTACAO
    )
    api.send_message.assert_called_once()
    assert "Não conseguimos ler seu áudio. Pode gravar e enviar novamente?" in api.send_message.call_args.args[1]
    relatar.assert_not_called()


def test_nota_de_voz_sem_outros_tipos_de_midia(fila, api, monkeypatch):
    vincular()
    receber = Mock()
    monkeypatch.setattr("falae.audio.recepcao.receber", receber)
    for numero, campo in enumerate(("document", "audio", "video"), 1):
        entrada = interagir(fila, numero, None, caption="legenda", **{campo: {"file_id": "remover", "file_size": 1234}})
        assert "remover" not in str(vars(entrada)) and entrada.dados["message"]["caption"] == "legenda"
    assert not receber.called


def test_nao_reprocessa_evento_manual_quando_retomar(fila, api):
    EventoTelegram.objects.create(
        id_conversa_telegram=USUARIO,
        id_usuario_telegram=USUARIO,
        id_mensagem_telegram=1,
        id_atualizacao_telegram=100,
        tipo=EventoTelegram.Tipo.TEXTO,
        enviado_em=timezone.now(),
        recebido_em=timezone.now() - timedelta(minutes=5),
        dados={},
        resultado=EventoTelegram.Resultado.PROCESSADO,
    )
    assert not robo.recuperar() and not fila


def test_protege_codigo_no_primeiro_contato(client, api, fila):
    comando = gerar(client, participante_ativo())

    def eco(usuario, texto, **kwargs):
        return {"message_id": 22, "text": texto, "reply_to_message": {"message_id": 2, "text": comando}}

    api.send_message.side_effect = eco
    entrada = interagir(fila, 1, comando)
    senha = codigo(api)
    assert entrada.dados and entrada.respostas.get().dados
    for segredo in (comando.split()[1], senha):
        assert segredo not in str(entrada.dados) and segredo not in str(entrada.respostas.get().dados)
    assert not entrada.respostas.get().conteudo_temporario_cifrado


def test_expira_transitorio_sem_repetir_codigo_com_espera_maior_que_link(fila, client, api):
    api.send_message.side_effect = TelegramRateLimited("sendMessage", 3600)
    entrada = interagir(fila, 1, gerar(client, participante_ativo()))
    assert not entrada.respostas.get().conteudo_temporario_cifrado
    assert entrada.respostas.get().resultado == EventoTelegram.Resultado.SUPRIMIDO


def test_rejeita_voz_inconsistente_com_outra_midia(fila):
    vincular()
    assert entregar(mensagem(1, None, voice={"file_id": "voz"}, document={"file_id": "arquivo"})) == 200
    assert not fila


def test_guarda_perfil_em_resposta_a_comando_adiado_sem_vinculo(fila, api):
    assert entregar(mensagem(1, "/ajuda")) == 200
    api.send_message.return_value = {"message_id": 30, "chat": {"id": USUARIO, "first_name": "Maria"}}
    executar(fila)
    entrada = EventoTelegram.objects.get(id_atualizacao_telegram=1)
    assert entrada.dados["message"]["from"]["first_name"] == "Maria"
    assert entrada.respostas.get().dados["resposta"]["chat"]["first_name"] == "Maria"


def test_retomada_de_envio_interrompido_sem_reenvio(fila, api, monkeypatch):
    relatar = Mock()
    monkeypatch.setattr("falae.robo.tarefa.report_error", relatar)
    saida = interagir(fila, 1, "/start").respostas.get()
    EventoTelegram.objects.filter(pk=saida.pk).update(
        resultado=EventoTelegram.Resultado.ENVIANDO, alterado_em=timezone.now() - timedelta(minutes=13), enviado_em=None
    )
    robo.recuperar()
    executar(fila)
    saida.refresh_from_db()
    assert saida.resultado == EventoTelegram.Resultado.INCERTO and api.send_message.call_count == 1 and relatar.called


def test_confirmacao_atomica_da_gravacao(fila, api, monkeypatch):
    from django.db import transaction

    vincular()

    def receber(evento, vinculo, arquivo_id):
        with transaction.atomic():
            robo.confirmar_audio(evento, "Gravação guardada.")
            assert not api.send_message.called
        return "Gravação guardada."

    monkeypatch.setattr("falae.audio.recepcao.receber", receber)
    entrada = interagir(fila, 1, None, voice={"file_id": "arquivo"})
    assert entrada.resultado == EventoTelegram.Resultado.PROCESSADO and not entrada.id_arquivo_cifrado
    assert entrada.respostas.get().tipo == EventoTelegram.Tipo.CONFIRMACAO and api.send_message.call_count == 1
    assert "Gravação guardada." in str(api.send_message.call_args)


def test_recebimento_reprocessado_sem_reimportar_confirmacao_ja_reservada(fila, api, monkeypatch):
    vincular()

    def receber(evento, vinculo, arquivo_id):
        robo.confirmar_audio(evento, "Aceita.")
        raise RuntimeError("Interrupção após o commit do áudio")

    substituir = Mock(side_effect=receber)
    monkeypatch.setattr("falae.audio.recepcao.receber", substituir)
    entrada = interagir(fila, 1, None, voice={"file_id": "arquivo"})
    EventoTelegram.objects.filter(direcao=EventoTelegram.Direcao.SAIDA).update(
        recebido_em=timezone.now() - timedelta(minutes=3)
    )
    robo.recuperar()
    executar(fila)
    assert substituir.call_count == 1 and api.send_message.call_count == 1
    assert not entrada.id_arquivo_cifrado


def test_confirmacao_para_evento_sem_conversa_previa(fila, api):
    vincular()
    evento = EventoTelegram.objects.create(
        id_conversa_telegram=USUARIO,
        id_usuario_telegram=USUARIO,
        id_mensagem_telegram=3,
        id_atualizacao_telegram=1,
        tipo=EventoTelegram.Tipo.VOZ,
        enviado_em=timezone.now(),
        dados={},
    )
    resposta = robo.confirmar_audio(evento, "Gravação recebida.")
    assert not api.send_message.called and resposta.evento_origem == evento


def test_indisponibilidade_da_api_nao_e_recusa_da_voz(fila, api, monkeypatch):
    from project.contrib.telegram import TelegramTransientError

    vincular()
    receber = Mock(side_effect=[TelegramTransientError("getFile"), "Gravação aceita."])
    monkeypatch.setattr("falae.audio.recepcao.receber", receber)
    entrada = interagir(fila, 1, None, voice={"file_id": "arquivo"})
    assert entrada.resultado == EventoTelegram.Resultado.REPETIR and not api.send_message.called
    EventoTelegram.objects.filter(pk=entrada.pk).update(proxima_tentativa_em=timezone.now() - timedelta(minutes=1))
    robo.recuperar()
    executar(fila)
    entrada.refresh_from_db()
    assert not entrada.id_arquivo_cifrado and api.send_message.call_count == 1
    assert entrada.respostas.get().resultado == EventoTelegram.Resultado.ENVIADO


def test_pedido_nao_consume_link_de_participante_revogado(fila, api, client):
    pessoa = participante_ativo()
    comando = gerar(client, pessoa)
    pessoa.usuario.groups.clear()
    interagir(fila, 1, comando)
    assert not SolicitacaoVinculo.objects.get().usada_em
    assert not re.search(r"\b\d{6}\b", str(api.send_message.call_args))


def test_pedido_gerado_por_post_e_csrf_na_confirmacao(fila, api):
    cliente = Client(enforce_csrf_checks=True, HTTP_USER_AGENT="teste")
    pessoa = participante_ativo()
    cliente.force_login(pessoa.usuario)
    endereco = reverse("falae:telegram")
    assert cliente.get(endereco).status_code == 200 and not SolicitacaoVinculo.objects.exists()
    assert cliente.post(endereco, {"acao": "gerar"}).status_code == 403
    assert entregar(mensagem(), cliente) == 200


def test_configuracao_detecta_eventos_ausentes(api):
    api.me = {"username": "falae_bot"}
    api.webhook_info.return_value = {"url": "https://example.org" + url(), "allowed_updates": ["message"]}
    with pytest.raises(CommandError, match="eventos"):
        call_command("configurar_robo_falae", "--conferir")
    api.setup_webhook.assert_not_called()


def test_fila_de_entregas_nao_altera_conexoes_de_outras_tarefas(redis_isolado):
    antes = django_rq.get_queue("default").connection.connection_pool
    opcoes = antes.connection_kwargs.copy()
    entrega = robo.fila().connection
    assert entrega.ping()
    assert entrega.connection_pool.connection_kwargs["socket_timeout"] == 2
    assert entrega.connection_pool is not antes
    assert antes.connection_kwargs == opcoes
    assert django_rq.get_queue("default").connection.connection_pool.connection_kwargs == opcoes


def test_entregas_reutilizam_conexao_apenas_no_mesmo_processo(redis_isolado, settings):
    cliente = robo.fila().connection
    identificador = cliente.client_id()
    assert robo.fila().connection.client_id() == identificador

    def conferir_filho():
        primeira = robo.fila().connection.client_id()
        assert primeira != identificador
        assert robo.fila().connection.client_id() == primeira

    filho = multiprocessing.get_context("fork").Process(target=conferir_filho)
    filho.start()
    try:
        filho.join(timeout=5)
        assert filho.exitcode == 0
    finally:
        if filho.is_alive():
            filho.kill()
            filho.join(timeout=1)
    assert cliente.client_id() == identificador

    cliente.set("destino", "inicial")
    settings.REDIS_TASKS_URL = settings.REDIS_TASKS_URL.replace("?db=0", "?db=1")
    assert robo.fila().connection.get("destino") is None
    assert cliente.get("destino") == b"inicial"


def test_erro_interno_da_analise_nao_vira_texto_de_recusa(fila, api, monkeypatch):
    vincular()
    relatar = Mock()
    monkeypatch.setattr("falae.robo.tarefa.report_error", relatar)
    monkeypatch.setattr("falae.audio.recepcao.analisar", Mock(side_effect=ValueError("caminho privado")))
    entrada = interagir(fila, 1, None, voice={"file_id": "descartavel"}, date=int(timezone.now().timestamp()) + 1)
    assert (
        entrada.resultado == EventoTelegram.Resultado.RECUPERAVEL
        and entrada.respostas.get().tipo == EventoTelegram.Tipo.FALHA_AUDIO
    )
    relatar.assert_called_once()
    assert "reenviar" in api.send_message.call_args.args[1]
    assert "caminho privado" not in str(api.send_message.call_args) + str(relatar.call_args)


def test_falha_de_privacidade_apos_reserva_nao_confirma_nem_duplica_o_audio(fila, api, monkeypatch):
    from falae.audio.armazenamento import ErroPrivacidade
    from falae.models import Audio
    from falae.tests.test_audio import sintetico

    vincular()
    relatar = Mock()
    monkeypatch.setattr("falae.robo.tarefa.report_error", relatar)
    armazenar = Mock(side_effect=ErroPrivacidade("política privada"))
    monkeypatch.setattr("falae.audio.armazenamento.armazenar", armazenar)
    voz = sintetico("sine=frequency=600")
    api.download_file.side_effect = lambda arquivo, caminho: caminho.write_bytes(voz)
    dados = mensagem(1, None, voice={"file_id": "descartavel"}, date=int(timezone.now().timestamp()) + 1)
    for _ in range(2):
        assert entregar(dados) == 200
        executar(fila)
    entrada = EventoTelegram.objects.get(id_atualizacao_telegram=1)
    assert (
        entrada.resultado == EventoTelegram.Resultado.RECUPERAVEL
        and entrada.respostas.get().tipo == EventoTelegram.Tipo.FALHA_AUDIO
    )
    assert Audio.objects.get().estado == Audio.Estado.RESERVADO
    assert not Audio.objects.disponiveis().exists()
    armazenar.assert_called_once()
    relatar.assert_called_once()
    api.send_message.assert_called_once()
    assert "reenviar" in api.send_message.call_args.args[1]
    assert "política privada" not in str(api.send_message.call_args) + str(relatar.call_args)


def test_voz_repete_na_falae_e_entrega_uma_vez_na_telegram(redis_isolado, api, monkeypatch):
    from project.contrib.telegram import TelegramTransientError

    vincular()
    receber = Mock(side_effect=[TelegramTransientError("getFile"), "Recebida."])
    monkeypatch.setattr("falae.audio.recepcao.receber", receber)
    assert entregar(mensagem(1, None, voice={"file_id": "arquivo"})) == 200
    voz = django_rq.get_queue("falae")
    telegram = django_rq.get_queue("telegram")

    def consumir(fila):
        (tarefa,) = fila.jobs
        fila.remove(tarefa.id)
        tarefa.perform()
        tarefa.perform()

    assert entregar(mensagem(2, "/ajuda")) == 200
    consumir(telegram)
    assert api.send_message.call_count == 1 and not receber.called
    consumir(voz)
    evento = EventoTelegram.objects.get(id_atualizacao_telegram=1)
    assert evento.resultado == EventoTelegram.Resultado.REPETIR and not telegram.count
    EventoTelegram.objects.filter(pk=evento.pk).update(proxima_tentativa_em=timezone.now())
    assert robo.recuperar() == 1
    consumir(voz)
    assert receber.call_count == 2 and api.send_message.call_count == 1
    consumir(telegram)
    assert api.send_message.call_count == 2 and evento.respostas.get().resultado == EventoTelegram.Resultado.ENVIADO
    assert not django_rq.get_queue("default").count


def test_recusa_definitiva_alerta_uma_vez(fila, api, monkeypatch):
    from project.contrib.telegram import TelegramAPIError

    relatar = Mock()
    monkeypatch.setattr("falae.robo.tarefa.report_error", relatar)
    api.send_message.side_effect = TelegramAPIError("sendMessage", 400)
    saida = interagir(fila, 1, "/ajuda").respostas.get()
    assert saida.resultado == EventoTelegram.Resultado.FALHA and not robo.recuperar()
    relatar.assert_called_once()
    assert relatar.call_args.args[1]["evento"] == saida.pk


def test_confirmacao_recuperada_sem_reprocessar_voz(fila, api, monkeypatch):
    vincular()
    receber = Mock(return_value="Recebida.")
    monkeypatch.setattr("falae.audio.recepcao.receber", receber)
    assert entregar(mensagem(1, None, voice={"file_id": "arquivo"})) == 200
    robo.fila().count = 500
    executar(fila)
    api.send_message.assert_not_called()
    entrada = EventoTelegram.objects.get(id_atualizacao_telegram=1)
    assert (
        entrada.resultado == EventoTelegram.Resultado.PROCESSADO
        and entrada.respostas.get().resultado == EventoTelegram.Resultado.PENDENTE
    )
    robo.fila().count = 0
    EventoTelegram.objects.filter(evento_origem=entrada).update(recebido_em=timezone.now() - timedelta(minutes=2))
    assert robo.recuperar() == 1
    executar(fila)
    receber.assert_called_once()
    api.send_message.assert_called_once()
