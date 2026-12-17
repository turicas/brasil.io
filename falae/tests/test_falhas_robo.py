from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from subprocess import CalledProcessError
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from django.db import connections
from django.utils import timezone
from model_bakery import baker

from falae import lembrete, robo
from falae.audio import recepcao
from falae.audio.armazenamento import ErroPrivacidade
from falae.audio.bloqueio import transferencia
from falae.lembrete.agenda import reservar
from falae.lembrete.envio import enviar
from falae.models import Audio, ConversaTelegram, EventoTelegram, Lembrete, Piloto, VinculoTelegram
from falae.robo import tarefa, texto
from falae.robo.protecao import cifrar
from falae.tests.apoio import participante_ativo
from project.contrib.telegram import TelegramRateLimited, TelegramTransientError

pytestmark = pytest.mark.django_db(transaction=True)
Resultado = EventoTelegram.Resultado
AGORA = datetime(2034, 1, 2, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def api(monkeypatch, settings, cota_disponivel):
    settings.FALAE_TELEGRAM_BOT_TOKEN = "123:teste"
    settings.FALAE_TELEGRAM_WEBHOOK_TOKEN = "x" * 32
    settings.FALAE_TELEGRAM_BOT_USERNAME = "falae_bot"
    settings.FALAE_URL = "https://example.org/falae/"
    monkeypatch.setattr(timezone, "now", lambda: AGORA)
    cliente = Mock()
    cliente.send_message.return_value = {"message_id": 91}
    monkeypatch.setattr(robo, "bot", lambda: cliente)
    fila = Mock(count=0)
    fila.enqueue.side_effect = lambda funcao, chave, **opcoes: funcao(chave)
    monkeypatch.setattr(robo, "fila", lambda nome="telegram": fila)
    monkeypatch.setattr(recepcao, "receber", Mock(side_effect=TelegramTransientError("getFile")))
    return cliente.send_message


@pytest.fixture(autouse=True)
def alerta(monkeypatch):
    relatar = Mock()
    monkeypatch.setattr(tarefa, "report_error", relatar)
    return relatar


@pytest.fixture
def vinculo():
    return VinculoTelegram.objects.create(
        participante=participante_ativo(), id_usuario_telegram=123, id_conversa_telegram=123
    )


@pytest.fixture
def entrada(vinculo):
    ConversaTelegram.objects.create(id_usuario_telegram=123, id_conversa_telegram=123, aviso_em=AGORA)
    return EventoTelegram.objects.create(
        id_usuario_telegram=123,
        id_conversa_telegram=123,
        enviado_em=AGORA,
        recebido_em=AGORA,
        id_mensagem_telegram=90,
        tipo=EventoTelegram.Tipo.VOZ,
        id_arquivo_cifrado=cifrar("privado"),
        tentativas=tarefa.LIMITE - 1,
    )


@pytest.mark.parametrize("data", [None, 0, "inválida", 10**30, int(AGORA.timestamp()) - 60])
def test_relogio_da_entrega(vinculo, api, data):
    lembrete.ativar(vinculo, "America/Sao_Paulo")
    [identificador] = reservar(AGORA, 1)
    if data is not None:
        api.return_value["date"] = data
    enviar(identificador)
    enviar(identificador)
    esperado = AGORA - timedelta(minutes=1) if data == int(AGORA.timestamp()) - 60 else AGORA
    assert EventoTelegram.objects.get().enviado_em == Lembrete.objects.get().enviado_em == esperado
    api.assert_called_once()


def test_cota_usa_relogio_local(entrada, api):
    api.return_value["date"] = int((AGORA - timedelta(hours=2)).timestamp())
    for _ in range(4):
        evento = EventoTelegram.objects.create(
            id_usuario_telegram=123, id_conversa_telegram=123, tipo=EventoTelegram.Tipo.TEXTO
        )
        tarefa.processar(evento.pk)
    assert api.call_count == 3
    assert EventoTelegram.objects.filter(resultado=Resultado.SUPRIMIDO).count() == 1


def test_ajuda_sem_boas_vindas(entrada, api):
    EventoTelegram.objects.update(tipo=EventoTelegram.Tipo.AJUDA)
    tarefa.processar(entrada.pk)
    mensagem = api.call_args.args[1]
    assert texto.instrucoes().startswith("Que bom ter você no Falaê!")
    assert "Que bom ter você" not in mensagem
    assert "/start" in mensagem and "30 segundos" in mensagem


@pytest.mark.parametrize("erro", [TypeError, RuntimeError, KeyError, ValueError])
def test_primeira_falha_inesperada_preserva_referencia_sem_expor_conteudo(entrada, api, alerta, erro):
    EventoTelegram.objects.update(tentativas=0)
    recepcao.receber.side_effect = erro("segredo")
    tarefa.processar(entrada.pk)
    tarefa.processar(entrada.pk)
    entrada.refresh_from_db()
    assert entrada.resultado == Resultado.RECUPERAVEL and entrada.tentativas == 1
    assert entrada.id_arquivo_cifrado and not entrada.proxima_tentativa_em
    assert entrada.motivo == erro.__name__
    alerta.assert_called_once_with(
        "Falaê: verificar tarefa do Telegram",
        {
            "evento": entrada.pk,
            "operacao": "responder",
            "erro": erro.__name__,
        },
        "error",
    )
    api.assert_called_once()
    assert "reenviar" in api.call_args.args[1] and "segredo" not in str(api.call_args)
    assert (
        entrada.respostas.get().tipo == EventoTelegram.Tipo.FALHA_AUDIO
        and entrada.respostas.get().motivo != "Tentativas esgotadas"
    )


@pytest.mark.parametrize("erro", [ErroPrivacidade("privado"), CalledProcessError(1, "ffmpeg", stderr="privado")])
def test_falha_recuperavel_orienta_uma_vez_sem_pedir_outra_gravacao(entrada, api, alerta, erro):
    EventoTelegram.objects.update(tentativas=0)
    recepcao.receber.side_effect = erro
    tarefa.processar(entrada.pk)
    tarefa.processar(entrada.pk)
    entrada.refresh_from_db()
    assert entrada.resultado == Resultado.RECUPERAVEL and entrada.motivo == type(erro).__name__
    assert entrada.id_arquivo_cifrado and not entrada.proxima_tentativa_em
    alerta.assert_called_once()
    api.assert_called_once()
    assert api.call_args.kwargs["reply_to"] == entrada.id_mensagem_telegram
    texto_aviso = api.call_args.args[1].lower()
    assert "sistema" in texto_aviso and "equipe" in texto_aviso and "reenviar" in texto_aviso
    assert "grave" not in texto_aviso and "privado" not in str(api.call_args) + str(alerta.call_args)
    assert entrada.respostas.get().resultado == Resultado.ENVIADO


@pytest.mark.parametrize("preparacao", [True, False])
def test_falha_na_saida_nao_altera_entrada(entrada, api, alerta, monkeypatch, preparacao):
    recepcao.receber.side_effect = None
    recepcao.receber.return_value = "Recebida."
    if preparacao:
        monkeypatch.setattr("falae.robo.envio.preparar", Mock(side_effect=TypeError("segredo")))
    else:
        api.side_effect = TypeError("segredo")
    tarefa.processar(entrada.pk)
    entrada.refresh_from_db()
    saida = entrada.respostas.get()
    tarefa.processar(saida.pk)
    assert entrada.resultado == Resultado.PROCESSADO
    assert saida.resultado == (Resultado.FALHA if preparacao else Resultado.INCERTO)
    assert saida.motivo == "TypeError" and not saida.conteudo_temporario_cifrado
    alerta.assert_called_once()
    assert alerta.call_args.args[1] == {"evento": saida.pk, "operacao": "enviar", "erro": "TypeError"}
    assert "segredo" not in str(alerta.call_args)


@pytest.mark.parametrize(
    "erro",
    [
        TelegramTransientError("getFile"),
        TelegramRateLimited("getFile", 72),
        TimeoutError(),
        EndpointConnectionError(endpoint_url="privado"),
        ClientError({"ResponseMetadata": {"HTTPStatusCode": 503}}, "PutObject"),
    ],
)
def test_transitoria_preserva_arquivo_sem_alerta(entrada, api, alerta, erro):
    EventoTelegram.objects.update(tentativas=0)
    recepcao.receber.side_effect = erro
    tarefa.processar(entrada.pk)
    entrada.refresh_from_db()
    assert entrada.resultado == Resultado.REPETIR and entrada.id_arquivo_cifrado
    assert entrada.proxima_tentativa_em == AGORA + timedelta(seconds=getattr(erro, "retry_after", 30))
    alerta.assert_not_called()
    api.assert_not_called()


def test_aviso_unico_ao_esgotar_sem_recursao(entrada, api, alerta):
    api.side_effect = TelegramTransientError("sendMessage")
    tarefa.processar(entrada.pk)
    tarefa.processar(entrada.pk)
    entrada.refresh_from_db()
    assert entrada.resultado == Resultado.RECUPERAVEL and entrada.id_arquivo_cifrado
    alerta.assert_called_once()
    assert alerta.call_args.args[1]["operacao"] == "entrada"
    api.assert_called_once()
    assert api.call_args.kwargs["reply_to"] == entrada.id_mensagem_telegram
    assert "reenviar" in api.call_args.args[1].lower() and "privado" not in str(api.call_args)
    assert entrada.respostas.get().resultado == Resultado.REPETIR
    EventoTelegram.objects.filter(evento_origem=entrada).update(resultado=Resultado.FILA, tentativas=tarefa.LIMITE - 1)
    tarefa.processar(entrada.respostas.get().pk)
    assert EventoTelegram.objects.get(evento_origem=entrada).resultado == Resultado.FALHA
    assert alerta.call_args.args[1]["operacao"] == "saida"
    assert EventoTelegram.objects.count() == 2 and recepcao.receber.call_count == 1


def test_espera_429_tambem_no_ultimo_download(entrada, api):
    recepcao.receber.side_effect = TelegramRateLimited("getFile", 120)
    tarefa.processar(entrada.pk)
    api.assert_not_called()
    aviso = EventoTelegram.objects.get(evento_origem=entrada)
    assert aviso.resultado == Resultado.REPETIR and aviso.proxima_tentativa_em == AGORA + timedelta(seconds=120)


@pytest.mark.parametrize("situacao", ["bloqueio", "expurgo", "revogacao", "pausa", "sucesso", "exclusao"])
@pytest.mark.parametrize("imediata", [True, False])
def test_revalida_aviso_antes_de_repetir(entrada, vinculo, api, situacao, imediata):
    if imediata:
        recepcao.receber.side_effect = ErroPrivacidade("privado")
    api.side_effect = TelegramRateLimited("sendMessage", 30)
    tarefa.processar(entrada.pk)
    aviso = EventoTelegram.objects.get(evento_origem=entrada)
    assert aviso.resultado == Resultado.REPETIR
    if situacao == "bloqueio":
        ConversaTelegram.objects.update(bloqueado=True)
    elif situacao == "expurgo":
        ConversaTelegram.objects.update(expurgo_pendente=True)
    elif situacao == "revogacao":
        vinculo.participante.usuario.groups.clear()
    elif situacao == "pausa":
        Piloto.objects.update(pausado=True)
    else:
        estado = Audio.Estado.DISPONIVEL if situacao == "sucesso" else Audio.Estado.EXCLUIDO
        baker.make(
            Audio,
            participante=vinculo.participante,
            perfil=vinculo.participante.perfis.get(),
            evento=entrada,
            estado=estado,
        )
    EventoTelegram.objects.filter(pk=aviso.pk).update(resultado=Resultado.FILA)
    tarefa.processar(aviso.pk)
    aviso.refresh_from_db()
    assert aviso.resultado in (Resultado.SUPRIMIDO, Resultado.BLOQUEADO)
    api.assert_called_once()


def test_recupera_ultima_tentativa_interrompida(entrada, api):
    EventoTelegram.objects.update(
        resultado=Resultado.PROCESSANDO, tentativas=tarefa.LIMITE, alterado_em=AGORA - tarefa.ABANDONO
    )
    assert robo.recuperar() == 1
    aviso = EventoTelegram.objects.get(evento_origem=entrada)
    tarefa.processar(aviso.pk)
    assert robo.recuperar() == 0
    api.assert_called_once()


@pytest.mark.parametrize("tentativas", [1, tarefa.LIMITE])
def test_nao_recupera_audio_em_transferencia(entrada, tentativas, api, alerta):
    EventoTelegram.objects.update(
        resultado=Resultado.PROCESSANDO, tentativas=tentativas, alterado_em=AGORA - tarefa.ABANDONO
    )

    def retomar():
        try:
            return robo.recuperar()
        finally:
            connections.close_all()

    with transferencia(entrada.pk) as adquirido, ThreadPoolExecutor(max_workers=1) as executor:
        assert adquirido
        assert executor.submit(retomar).result(timeout=4) == 0
    entrada.refresh_from_db()
    assert entrada.resultado == Resultado.PROCESSANDO and entrada.id_arquivo_cifrado
    assert EventoTelegram.objects.count() == 1
    api.assert_not_called()
    alerta.assert_not_called()


def test_falha_apos_confirmacao_preserva_resposta(entrada, api, alerta):
    def confirmar(evento, vinculo, arquivo):
        robo.confirmar_audio(evento, "Recebida.")
        raise TypeError("privado")

    recepcao.receber.side_effect = confirmar
    tarefa.processar(entrada.pk)
    entrada.refresh_from_db()
    assert entrada.resultado == Resultado.PROCESSADO and entrada.respostas.get().tipo == EventoTelegram.Tipo.CONFIRMACAO
    assert EventoTelegram.objects.count() == 2
    alerta.assert_called_once()
    assert "privado" not in str(alerta.call_args)
    api.assert_not_called()


@pytest.mark.parametrize(
    "tipo,quantidade,esperado",
    [(EventoTelegram.Tipo.TEXTO, 3, Resultado.ENVIADO), (EventoTelegram.Tipo.ENCAMINHADA, 10, Resultado.SUPRIMIDO)],
)
def test_falha_de_processamento_usa_apenas_a_cota_de_voz(entrada, api, tipo, quantidade, esperado):
    for _ in range(quantidade):
        evento = EventoTelegram.objects.create(id_usuario_telegram=123, id_conversa_telegram=123, tipo=tipo)
        tarefa.processar(evento.pk)
    tarefa.processar(entrada.pk)
    assert entrada.respostas.get().resultado == esperado
    assert api.call_count == quantidade + (esperado == Resultado.ENVIADO)


def test_nome_de_excecao_invalido_nao_vaza(entrada, alerta):
    recepcao.receber.side_effect = type("privado:123", (Exception,), {})("privado")
    tarefa.processar(entrada.pk)
    entrada.refresh_from_db()
    assert entrada.motivo == "Exception" and "privado" not in str(alerta.call_args)


def test_erro_inesperado_ao_enfileirar(entrada, alerta):
    robo.fila().enqueue.side_effect = KeyError("privado")
    assert not tarefa.enfileirar(entrada.pk)
    alerta.assert_called_once()
    assert alerta.call_args.args[1] == {"evento": entrada.pk, "operacao": "enfileirar", "erro": "KeyError"}
    assert "privado" not in str(alerta.call_args)


@pytest.mark.parametrize("politica,esgotar", [(False, False), (True, False), (False, True)])
def test_alerta_s3_identifica_operacao_sem_expor_a_resposta(entrada, api, alerta, politica, esgotar):
    http = 503 if esgotar else 403 if politica else 400
    operacao = "GetBucketPolicy" if politica else "PutObject"
    codigo = "SlowDown" if esgotar else "AccessDenied" if politica else "XAmzContentSHA256Mismatch"
    erro = ClientError(
        {
            "Error": {"Code": codigo, "Message": "privado", "Key": "privado"},
            "ResponseMetadata": {"HTTPStatusCode": http, "HTTPHeaders": {"authorization": "privado"}},
        },
        operacao,
    )
    if politica:
        causa = erro
        erro = ErroPrivacidade("privado")
        erro.__cause__ = causa
    recepcao.receber.side_effect = erro
    tarefa.processar(entrada.pk)
    alerta.assert_called_once()
    contexto = alerta.call_args.args[1]
    assert contexto["evento"] == entrada.pk
    assert contexto["s3"] == {"operacao": operacao, "http": http, "codigo": codigo}
    assert "privado" not in str(alerta.call_args) + str(api.call_args)


def test_alerta_s3_descarta_campos_inesperados(entrada, alerta):
    recepcao.receber.side_effect = ClientError(
        {"Error": {"Code": "https://privado/segredo"}, "ResponseMetadata": {"HTTPStatusCode": "privado"}},
        "operacao/privada",
    )
    tarefa.processar(entrada.pk)
    alerta.assert_called_once()
    assert "privad" not in str(alerta.call_args) and "segredo" not in str(alerta.call_args)
