import json
import traceback
from io import BytesIO
from socket import gaierror
from unittest.mock import Mock

import pytest
import requests

from project.contrib import telegram
from project.contrib.telegram import (
    TelegramAPIError,
    TelegramBot,
    TelegramBotBlocked,
    TelegramDeliveryUncertain,
    TelegramFileTooLarge,
    TelegramFileTruncated,
    TelegramInvalidResponse,
    TelegramRateLimited,
    TelegramReplyNotFound,
    TelegramTransientError,
)

TOKEN = "123:segredo-do-robo"
WEBHOOK = "https://example.org/telegram/"
SEGREDO = "segredo-do-webhook"
BASE = f"https://api.telegram.org/bot{TOKEN}"
LIMITE = 20 * 1024 * 1024


def resposta(corpo, status=200, **cabecalhos):
    retorno = requests.Response()
    retorno.request = requests.Request("GET", BASE).prepare()
    retorno.status_code = status
    retorno.headers.update(cabecalhos)
    retorno.raw = BytesIO(corpo if isinstance(corpo, bytes) else json.dumps(corpo).encode())
    return retorno


def sucesso(resultado):
    return resposta({"ok": True, "result": resultado})


def falha(codigo, descricao, **parametros):
    return resposta({"ok": False, "error_code": codigo, "description": descricao, "parameters": parametros}, codigo)


@pytest.fixture
def http(monkeypatch):
    envio = Mock()
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", envio)
    return envio


@pytest.fixture
def bot(http):
    return TelegramBot(TOKEN)


def test_identificacao_do_robo(bot, http):
    dados = {"id": 123, "is_bot": True, "username": "exemplo_bot"}
    http.return_value = sucesso(dados)
    assert bot.me == dados
    requisicao = http.call_args.args[0]
    assert (requisicao.method, requisicao.url) == ("GET", f"{BASE}/getMe")
    assert http.call_args.kwargs["timeout"] == 5


def test_envia_texto_sem_escapar_nem_interpretar_formatacao(bot, http):
    texto = "Olá! _nome_ <b>sim</b> & [link](url)"
    mensagem = {"message_id": 42, "text": texto, "date": 1234}
    http.return_value = sucesso(mensagem)
    assert bot.send_message(9, texto) == mensagem
    requisicao = http.call_args.args[0]
    assert (requisicao.method, requisicao.url) == ("POST", f"{BASE}/sendMessage")
    assert json.loads(requisicao.body) == {"chat_id": 9, "text": texto}


def test_resposta_com_botao_nao_permite_envio_fora_de_contexto(bot, http):
    botoes = {"inline_keyboard": [[{"text": "Aceitar", "callback_data": "sim"}]]}
    http.return_value = sucesso({"message_id": 77})
    bot.send_message(12, "Confirma?", reply_to=43, reply_markup=botoes)
    assert json.loads(http.call_args.args[0].body) == {
        "chat_id": 12,
        "text": "Confirma?",
        "reply_parameters": {"message_id": 43, "allow_sending_without_reply": False},
        "reply_markup": botoes,
    }


def test_motivo_da_recusa_no_botao(bot, http):
    http.return_value = sucesso(True)
    assert bot.answer_callback_query("abc", text="Coleta pausada.") is True
    assert json.loads(http.call_args.args[0].body) == {"callback_query_id": "abc", "text": "Coleta pausada."}


def test_configuracao_e_confirmacao_de_botao(http):
    bot = TelegramBot(TOKEN, timeout=3)
    comandos = [{"command": "ajuda", "description": "Como usar o robô"}]
    http.side_effect = [sucesso(True), sucesso(True), sucesso(True)]
    assert bot.setup_webhook(WEBHOOK, SEGREDO) is True
    assert telegram.ALLOWED_UPDATES == ("message", "edited_message", "callback_query", "my_chat_member")
    assert bot.set_commands(comandos) is True
    assert bot.answer_callback_query("abc") is True
    assert [
        (chamada.args[0].method, chamada.args[0].url, json.loads(chamada.args[0].body), chamada.kwargs["timeout"])
        for chamada in http.call_args_list
    ] == [
        (
            "POST",
            f"{BASE}/setWebhook",
            {"url": WEBHOOK, "secret_token": SEGREDO, "allowed_updates": list(telegram.ALLOWED_UPDATES)},
            3,
        ),
        ("POST", f"{BASE}/setMyCommands", {"commands": comandos}, 3),
        ("POST", f"{BASE}/answerCallbackQuery", {"callback_query_id": "abc"}, 3),
    ]


def test_consulta_webhook_e_comandos(bot, http):
    dados = {"url": WEBHOOK, "pending_update_count": 2}
    comandos = [{"command": "ajuda", "description": "Como usar o robô"}]
    http.side_effect = [sucesso(dados), sucesso(comandos), sucesso([])]
    assert bot.webhook_info() == dados
    assert bot.commands() == comandos
    assert bot.commands() == []
    assert [(chamada.args[0].method, chamada.args[0].url) for chamada in http.call_args_list] == [
        ("GET", f"{BASE}/getWebhookInfo"),
        ("GET", f"{BASE}/getMyCommands"),
        ("GET", f"{BASE}/getMyCommands"),
    ]


def test_rejeita_webhook_sem_dicionario(bot, http):
    http.return_value = sucesso([])
    with pytest.raises(TelegramInvalidResponse) as erro:
        bot.webhook_info()
    assert erro.value.path == "getWebhookInfo"


@pytest.mark.parametrize("resultado", [None, {}, [{}, "ajuda"]])
def test_rejeita_comandos_fora_do_formato(bot, http, resultado):
    http.return_value = sucesso(resultado)
    with pytest.raises(TelegramInvalidResponse) as erro:
        bot.commands()
    assert erro.value.path == "getMyCommands"


@pytest.mark.parametrize("segredo", [None, "", "x" * 257, "inválido", "a:b"])
def test_nao_configura_webhook_com_segredo_invalido(bot, http, segredo):
    with pytest.raises(ValueError) as erro:
        bot.setup_webhook(WEBHOOK, segredo)
    if segredo:
        assert segredo not in str(erro.value)
    http.assert_not_called()


@pytest.mark.parametrize("timeout", [None, 0, -1, float("inf"), float("nan")])
def test_rejeita_tempo_de_espera_invalido(timeout):
    with pytest.raises(ValueError):
        TelegramBot(TOKEN, timeout=timeout)


def test_nao_configura_robo_sem_token_ou_sem_https(bot, http):
    with pytest.raises(ValueError):
        TelegramBot(" ")
    with pytest.raises(ValueError):
        bot.setup_webhook("http://example.org/telegram/", SEGREDO)
    http.assert_not_called()


@pytest.mark.parametrize(
    "descricao", ["Bad Request: replied message not found", "Bad Request: message to be replied not found"]
)
def test_mensagem_apagada_nao_gera_segundo_envio(bot, http, descricao):
    http.return_value = falha(400, descricao)
    with pytest.raises(TelegramReplyNotFound) as erro:
        bot.send_message(4, "Olá!", reply_to=88)
    assert erro.value.error_code == 400
    http.assert_called_once()


def test_bloqueio_explicito_do_robo(bot, http):
    http.return_value = falha(403, "Forbidden: bot was blocked by the user")
    with pytest.raises(TelegramBotBlocked) as erro:
        bot.send_message(4, "Olá!")
    assert erro.value.error_code == 403
    http.assert_called_once()


@pytest.mark.parametrize(
    "codigo, descricao", [(400, "Bad Request: chat not found"), (403, "Forbidden: user is deactivated")]
)
def test_demais_recusas_nao_significam_bloqueio_ou_mensagem_apagada(bot, http, codigo, descricao):
    http.return_value = falha(codigo, descricao)
    with pytest.raises(TelegramAPIError) as erro:
        bot.send_message(4, "Olá!", reply_to=1)
    assert type(erro.value) is TelegramAPIError
    assert (erro.value.path, erro.value.error_code) == ("sendMessage", codigo)


@pytest.mark.parametrize("parametros, espera", [({"retry_after": 42}, 42), ({}, 5), ({"retry_after": "x"}, 5)])
def test_429_informa_espera_sem_dormir_nem_repetir(bot, http, parametros, espera):
    http.return_value = falha(429, "Too Many Requests", **parametros)
    with pytest.raises(TelegramRateLimited) as erro:
        bot.send_message(4, "Olá!")
    assert erro.value.retry_after == espera
    assert erro.value.error_code == 429
    assert isinstance(erro.value, TelegramAPIError)
    http.assert_called_once()


def test_429_sem_json_respeita_cabecalho(bot, http):
    http.return_value = resposta(b"", 429, **{"Retry-After": "13"})
    with pytest.raises(TelegramRateLimited) as erro:
        bot.me
    assert erro.value.retry_after == 13


@pytest.mark.parametrize("retorno", [falha(503, "Service Unavailable"), requests.ConnectTimeout(TOKEN)])
def test_falha_transitoria_antes_da_conexao_ou_com_recusa_explicita(bot, http, retorno):
    http.side_effect = [retorno]
    with pytest.raises(TelegramTransientError):
        bot.send_message(5, "Olá!")
    http.assert_called_once()


@pytest.mark.parametrize("falha_conexao", [gaierror(TOKEN), ConnectionRefusedError(TOKEN)])
@pytest.mark.parametrize("via_proxy", [False, True])
def test_falha_ao_abrir_conexao_permite_reagendar_sem_expor_excecoes(monkeypatch, falha_conexao, via_proxy):
    conectar = Mock(side_effect=falha_conexao)
    monkeypatch.setattr("urllib3.util.connection.create_connection", conectar)
    bot = TelegramBot(TOKEN)
    bot.session.trust_env = False
    if via_proxy:
        bot.session.proxies["https"] = "http://proxy.example.org"
    with pytest.raises(TelegramTransientError) as erro:
        bot.send_message(5, SEGREDO)
    conectar.assert_called_once()
    assert erro.value.path == "sendMessage"
    assert erro.value.__context__ is erro.value.__cause__ is None
    detalhes = "".join(traceback.format_exception(erro.value))
    assert TOKEN not in detalhes and SEGREDO not in detalhes
    assert "urllib3/" not in detalhes and "requests/" not in detalhes


def test_queda_durante_requisicao_nao_permite_reagendar(monkeypatch):
    enviar = Mock(side_effect=ConnectionResetError(TOKEN))
    monkeypatch.setattr("urllib3.connectionpool.HTTPSConnectionPool._validate_conn", Mock())
    monkeypatch.setattr("urllib3.connection.HTTPSConnection.request", enviar)
    bot = TelegramBot(TOKEN)
    bot.session.trust_env = False
    with pytest.raises(TelegramDeliveryUncertain) as erro:
        bot.send_message(5, SEGREDO)
    enviar.assert_called_once()
    assert erro.value.__context__ is erro.value.__cause__ is None
    assert TOKEN not in "".join(traceback.format_exception(erro.value))


@pytest.mark.parametrize(
    "retorno",
    [
        requests.ReadTimeout(TOKEN),
        requests.ConnectionError(TOKEN),
        resposta(b"proxy", 502),
        resposta(b"<html>"),
        sucesso({}),
        resposta({"ok": False}),
    ],
)
def test_sem_confirmacao_nao_repete_envio(bot, http, retorno):
    http.side_effect = [retorno]
    with pytest.raises(TelegramDeliveryUncertain) as erro:
        bot.send_message(4, "Olá!")
    assert not isinstance(erro.value, TelegramTransientError)
    assert erro.value.__context__ is None
    http.assert_called_once()


@pytest.mark.parametrize(
    "corpo", [b"nao-json", [], {"ok": True}, {"ok": True, "result": []}, {"ok": "true", "result": {}}]
)
def test_resposta_invalida_na_consulta(bot, http, corpo):
    http.return_value = resposta(corpo)
    with pytest.raises(TelegramInvalidResponse):
        bot.me


def test_erro_de_servidor_sem_json_na_consulta(bot, http):
    http.return_value = resposta(b"indisponivel", 502)
    with pytest.raises(TelegramTransientError) as erro:
        bot.me
    assert erro.value.error_code == 502


@pytest.mark.parametrize(
    "retorno",
    [requests.ConnectionError(f"{BASE} {SEGREDO}"), falha(400, SEGREDO, detalhe=TOKEN), resposta(SEGREDO.encode())],
)
def test_erro_nao_retem_segredos_do_webhook_ou_do_robo(bot, http, retorno):
    http.side_effect = [retorno]
    with pytest.raises(TelegramAPIError) as erro:
        bot.setup_webhook(WEBHOOK, SEGREDO)
    assert erro.value.__context__ is erro.value.__cause__ is None
    detalhes = repr(vars(erro.value)) + repr(erro.value) + "".join(traceback.format_exception(erro.value))
    assert TOKEN not in detalhes
    assert SEGREDO not in detalhes


def arquivo(**metadados):
    return sucesso({"file_path": "voice/arquivo.oga", **metadados})


def test_baixa_em_blocos_no_destino_escolhido(http, tmp_path):
    destino = tmp_path / "voz"
    dados = b"1234" * 40000
    http.side_effect = [arquivo(file_size=len(dados)), resposta(dados)]
    assert TelegramBot(TOKEN, timeout=7).download_file("abc", destino) == destino
    assert destino.read_bytes() == dados
    consulta, transferencia = http.call_args_list
    assert consulta.args[0].url == f"{BASE}/getFile?file_id=abc"
    assert transferencia.args[0].url == f"https://api.telegram.org/file/bot{TOKEN}/voice/arquivo.oga"
    assert transferencia.kwargs["stream"] is True
    assert consulta.kwargs["timeout"] == transferencia.kwargs["timeout"] == 7
    assert list(tmp_path.iterdir()) == [destino]


@pytest.mark.parametrize("extra", [0, 1])
def test_conta_bytes_sem_tamanho_declarado(bot, http, tmp_path, extra):
    def blocos(chunk_size):
        quantidade, resto = divmod(LIMITE + extra, chunk_size)
        yield from [b"a" * chunk_size] * quantidade
        if resto:
            yield b"a" * resto

    conteudo = resposta(b"")
    conteudo.iter_content = blocos
    http.side_effect = [arquivo(), conteudo]
    destino = tmp_path / "voz"
    if extra:
        with pytest.raises(TelegramFileTooLarge):
            bot.download_file("abc", destino)
        assert not list(tmp_path.iterdir())
    else:
        assert bot.download_file("abc", destino).stat().st_size == LIMITE


@pytest.mark.parametrize("consulta", [arquivo(file_size=LIMITE + 1), falha(400, "Bad Request: file is too big")])
def test_nao_inicia_transferencia_acima_do_limite(bot, http, tmp_path, consulta):
    http.return_value = consulta
    with pytest.raises(TelegramFileTooLarge):
        bot.download_file("abc", tmp_path / "voz")
    http.assert_called_once()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("caminho", [None, "../segredo", "https://example.org/audio", ""])
def test_caminho_ausente_ou_invalido_nao_inicia_transferencia(bot, http, tmp_path, caminho):
    http.return_value = sucesso({"file_path": caminho})
    with pytest.raises(TelegramInvalidResponse):
        bot.download_file("abc", tmp_path / "voz")
    http.assert_called_once()


@pytest.mark.parametrize(
    "tamanho, conteudo, erro",
    [
        (None, resposta(b"", **{"Content-Length": str(LIMITE + 1)}), TelegramFileTooLarge),
        (9, resposta(b"curto"), TelegramFileTruncated),
        (2, resposta(b"longo"), TelegramInvalidResponse),
        (None, resposta(b"curto", **{"Content-Length": "9"}), TelegramFileTruncated),
        (None, resposta(b""), TelegramFileTruncated),
        (None, resposta(b"", 503), TelegramTransientError),
        (None, resposta(b"", 302, Location="https://example.org/"), TelegramInvalidResponse),
    ],
)
def test_falha_na_transferencia_preserva_destino_e_remove_temporario(bot, http, tmp_path, tamanho, conteudo, erro):
    destino = tmp_path / "voz"
    destino.write_bytes(b"original")
    http.side_effect = [arquivo(file_size=tamanho), conteudo]
    with pytest.raises(erro):
        bot.download_file("abc", destino)
    assert destino.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [destino]
    assert http.call_count == 2


def test_interrupcao_no_meio_do_arquivo_nao_expoe_url_nem_deixa_parcial(bot, http, tmp_path):
    def blocos(chunk_size):
        assert 0 < chunk_size < LIMITE
        yield b"inicio"
        raise requests.ConnectionError(f"erro em /file/bot{TOKEN}/voice/arquivo.oga")

    conteudo = resposta(b"")
    conteudo.iter_content = blocos
    http.side_effect = [arquivo(), conteudo]
    with pytest.raises(TelegramTransientError) as erro:
        bot.download_file("abc", tmp_path / "voz")
    assert erro.value.__context__ is None
    assert TOKEN not in repr(erro.value)
    assert not list(tmp_path.iterdir())


def test_interrompe_transferencia_lenta_mesmo_recebendo_blocos(bot, http, tmp_path, monkeypatch):
    relogio = Mock(return_value=0)
    monkeypatch.setattr(telegram.time, "perf_counter", relogio)

    def blocos(chunk_size):
        yield b"inicio"
        relogio.return_value = 120
        yield b"fim"

    conteudo = resposta(b"")
    conteudo.iter_content = blocos
    http.side_effect = [arquivo(), conteudo]
    with pytest.raises(TelegramTransientError):
        bot.download_file("abc", tmp_path / "voz")
    assert not list(tmp_path.iterdir())


def test_conteudo_parcial_detectado_pelo_requests(bot, http, tmp_path):
    def blocos(chunk_size):
        yield b"inicio"
        raise requests.exceptions.ChunkedEncodingError(TOKEN)

    conteudo = resposta(b"")
    conteudo.iter_content = blocos
    http.side_effect = [arquivo(), conteudo]
    with pytest.raises(TelegramFileTruncated) as erro:
        bot.download_file("abc", tmp_path / "voz")
    assert erro.value.__context__ is None
    assert not list(tmp_path.iterdir())


def test_arquivo_no_destino_nao_e_alterado_se_houver_interrupcao(bot, http, tmp_path):
    def blocos(chunk_size):
        yield b"inicio"
        raise KeyboardInterrupt

    conteudo = resposta(b"")
    conteudo.iter_content = blocos
    http.side_effect = [arquivo(), conteudo]
    with pytest.raises(KeyboardInterrupt):
        bot.download_file("abc", tmp_path / "voz")
    assert not list(tmp_path.iterdir())


def test_webhook_malformado_nao_expoe_segredo(bot, http):
    with pytest.raises(ValueError) as erro:
        bot.setup_webhook("https://[segredo-da-rota]/", SEGREDO)
    assert "segredo-da-rota" not in str(erro.value)
    assert erro.value.__context__ is None
    http.assert_not_called()


@pytest.mark.parametrize("codigo", [401, 404])
def test_erro_http_sem_corpo_json_preserva_codigo(bot, http, codigo):
    http.return_value = resposta(b"", codigo)
    with pytest.raises(TelegramAPIError) as erro:
        bot.me
    assert erro.value.error_code == codigo


def test_comando_sem_confirmacao_e_erro(bot, http):
    http.return_value = sucesso(False)
    with pytest.raises(TelegramInvalidResponse):
        bot.set_commands([])


def test_consulta_lenta_nao_inicia_download_depois_do_prazo(bot, http, tmp_path, monkeypatch):
    monkeypatch.setattr(telegram.time, "perf_counter", Mock(side_effect=[0, 61]))
    http.side_effect = [arquivo()]
    with pytest.raises(TelegramTransientError):
        bot.download_file("abc", tmp_path / "voz")
    http.assert_called_once()
    assert not list(tmp_path.iterdir())


def test_recusa_429_no_download_preserva_espera(bot, http, tmp_path):
    http.side_effect = [arquivo(), resposta(b"", 429, **{"Retry-After": "7"})]
    with pytest.raises(TelegramRateLimited) as erro:
        bot.download_file("abc", tmp_path / "voz")
    assert erro.value.retry_after == 7
    assert not list(tmp_path.iterdir())


def test_erro_429_no_json_mesmo_com_http_200(bot, http):
    http.return_value = resposta({"ok": False, "error_code": 429, "parameters": {"retry_after": 31}})
    with pytest.raises(TelegramRateLimited) as erro:
        bot.me
    assert erro.value.retry_after == 31


def test_resposta_sem_identificacao_do_robo(bot, http):
    http.return_value = sucesso({})
    with pytest.raises(TelegramInvalidResponse):
        bot.me
