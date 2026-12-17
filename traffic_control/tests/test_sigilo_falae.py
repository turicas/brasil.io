import pytest
from django.test import RequestFactory

from traffic_control.blocked_list import blocked_requests
from traffic_control.logging import format_request, log_blocked_request
from traffic_control.models import BlockedRequest

SEGREDO = "credencial-ficticia-para-teste-de-sigilo"
CAMINHO = "/falae/webhook/telegram/"


@pytest.fixture(autouse=True)
def configurar(settings):
    settings.FALAE_TELEGRAM_WEBHOOK_TOKEN = SEGREDO
    settings.FALAE_TELEGRAM_BOT_TOKEN = "123:ficticio"
    settings.FALAE_TELEGRAM_BOT_USERNAME = "teste_bot"
    settings.BLOCKED_WEB_AGENTS = ["bloqueado"]


def test_token_incorreto_na_fila_e_no_registro_persistido():
    caminho = CAMINHO + "outro-valor/"
    pedido = RequestFactory().get(caminho, HTTP_CF_CONNECTING_IP="192.0.2.1")
    log_blocked_request(pedido, 429, extra={"path": caminho, "detalhe": "outro-valor"})
    dados = blocked_requests.lpop()
    assert "outro-valor" not in str(dados)
    registro = BlockedRequest.from_request_data(dados)
    assert registro.source_ip == "192.0.2.1"
    assert registro.status_code == 429
    assert "outro-valor" not in str(registro.request_data)


def test_referencia_em_outra_rota():
    anterior = CAMINHO + SEGREDO + "/"
    pedido = RequestFactory().get("/outra/", {"next": anterior}, HTTP_REFERER=anterior)
    dados = format_request(pedido, 404)
    assert dados["path"] == "/outra/"
    assert SEGREDO not in str(dados)


def test_protege_cabecalho_e_bot_api_em_outra_rota():
    url = "https://api.telegram.org/file/bot456:outro/arquivo-privado"
    pedido = RequestFactory().get(
        "/outra/",
        {"next": url},
        HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="segredo-incorreto",
        HTTP_REFERER=url,
        HTTP_USER_AGENT="teste",
    )
    log_blocked_request(pedido, 429, extra={"destino": url})
    dados = blocked_requests.lpop()
    assert dados["path"] == "/outra/"
    assert dict(dados["headers"]).get("User-Agent") == "teste"
    assert "segredo-incorreto" not in str(dados)
    assert "arquivo-privado" not in str(dados) and "456:outro" not in str(dados)


def test_contexto_do_timeout():
    from falae.sigilo import caminho_seguro

    assert SEGREDO not in caminho_seguro(CAMINHO + SEGREDO + "/")
    assert caminho_seguro("/outra/") == "/outra/"


def test_erro_do_webhook_mantem_diagnostico_sem_corpo_ou_cabecalhos():
    from falae.sigilo import filtrar_sentry

    evento = {
        "request": {
            "url": "https://example.org" + CAMINHO,
            "data": {"texto": "privado"},
            "headers": {"X-Telegram-Bot-Api-Secret-Token": SEGREDO},
        },
        "exception": {
            "values": [
                {
                    "type": "ValueError",
                    "value": "privado",
                    "stacktrace": {"frames": [{"filename": "entrada.py", "lineno": 19, "vars": {"token": SEGREDO}}]},
                }
            ]
        },
        "level": "error",
        "contexts": {"operacao": {"evento": 14, "erro": "ValueError"}},
    }
    resultado = filtrar_sentry(evento, {})
    assert resultado and resultado["level"] == "error"
    assert "ValueError" in str(resultado) and "entrada.py" in str(resultado)
    assert "privado" not in str(resultado) and SEGREDO not in str(resultado)


def test_filtro_mascara_credenciais_sem_descartar_o_registro():
    import logging

    from falae.sigilo import FiltroSigilo, filtrar_sentry

    url = "https://api.telegram.org/bot123:ficticio/sendMessage"
    registro = logging.LogRecord("cliente", logging.ERROR, "", 0, "Falha em %s", (url,), None)
    assert FiltroSigilo().filter(registro)
    assert "Falha" in registro.getMessage() and "123:ficticio" not in registro.getMessage()
    dados = {
        "message": "Falha em " + url,
        "request": {"url": "/outra/", "headers": {"X-Telegram-Bot-Api-Secret-Token": "valor-errado"}},
    }
    saida = filtrar_sentry(dados, {})
    assert saida and "Falha" in saida["message"]
    assert "123:ficticio" not in str(saida) and "valor-errado" not in str(saida)
    assert filtrar_sentry({"message": "erro de outro módulo"}, {}) == {"message": "erro de outro módulo"}


def test_sentry_distingue_alertas_e_nao_envia_cabecalhos_em_pares():
    from falae.sigilo import filtrar_sentry

    alerta = {
        "request": {"url": "https://exemplo.org" + CAMINHO},
        "message": "Falaê: verificar tarefa do Telegram",
        "contexts": {"context": {"evento": 8, "operacao": "registrar", "erro": "RuntimeError", "extra": "privado"}},
    }
    saida = filtrar_sentry(alerta, {})
    assert saida["contexts"]["context"] == {"evento": 8, "operacao": "registrar", "erro": "RuntimeError"}
    assert "privado" not in str(saida)
    outro = {"request": {"headers": [["X-Telegram-Bot-Api-Secret-Token", "privado"], ["User-Agent", "Firefox"]]}}
    resultado = str(filtrar_sentry(outro, {}))
    assert "privado" not in resultado and "Firefox" in resultado


def test_nome_sensivel_de_cabecalho_tambem_fica_fora_dos_registros():
    pedido = RequestFactory().get("/outra/", HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN_ANTIGO="segredo-antigo")
    assert "segredo-antigo" not in str(format_request(pedido, 404))
