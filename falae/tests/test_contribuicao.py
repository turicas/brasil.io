from contextlib import closing
from datetime import timedelta
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
from botocore.exceptions import ClientError
from django.conf import settings
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from falae import robo
from falae.audio import armazenamento
from falae.models import Audio, EventoTelegram, PreferenciaLembrete
from falae.tests.apoio import participante_ativo
from falae.tests.test_audio import sintetico
from falae.tests.test_conversa import codigo, config, confirmar, entregar, gerar, mensagem, redis_isolado  # noqa: F401


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("config", "redis_isolado")
@pytest.mark.parametrize("falha_no_primeiro_envio", [False, True])
def test_vincula_contribui_ouve_e_exclui(client, monkeypatch, falha_no_primeiro_envio):
    if settings.ENV_TYPE != "development" or urlsplit(settings.AWS_S3_ENDPOINT_URL).hostname != "storage":
        pytest.skip("O teste de gravação exige o MinIO local do Compose.")
    cliente = armazenamento._cliente()
    armazenamento.preparar_bucket([item["Name"] for item in cliente.list_buckets()["Buckets"]])
    api = Mock()
    api.send_message.return_value = {"message_id": 17}
    original = sintetico("sine=frequency=450")
    api.download_file.side_effect = lambda arquivo_id, caminho: caminho.write_bytes(original)
    monkeypatch.setattr(robo, "bot", lambda: api)
    filas = (robo.fila("telegram"), robo.fila("falae"))

    def consumir():
        for _ in range(10):
            fila = next((fila for fila in filas if fila.count), None)
            if fila is None:
                return
            tarefa = fila.jobs[0]
            fila.remove(tarefa.id)
            tarefa.perform()
        pytest.fail("As tarefas de contribuição não terminaram.")

    pessoa = participante_ativo()
    comando = gerar(client, pessoa)
    assert entregar(mensagem(1, comando)) == 200
    consumir()
    assert confirmar(client, codigo(api)).status_code == 302
    consumir()
    assert PreferenciaLembrete.objects.get(participante=pessoa).ativa
    dados = mensagem(2, None, voice={"file_id": "voz-ficticia", "duration": 30})
    dados["message"]["date"] = int((timezone.now() + timedelta(seconds=2)).timestamp())
    assert entregar(dados) == entregar(dados) == 200
    chave = None
    try:
        if falha_no_primeiro_envio:
            erro = ClientError(
                {"Error": {"Code": "XAmzContentSHA256Mismatch"}, "ResponseMetadata": {"HTTPStatusCode": 400}},
                "PutObject",
            )
            with monkeypatch.context() as contexto:
                contexto.setattr(armazenamento, "armazenar", Mock(side_effect=erro))
                consumir()
            reserva = Audio.objects.get(participante=pessoa)
            chave = reserva.chave_arquivo
            assert reserva.estado == Audio.Estado.RESERVADO
            assert not armazenamento._versoes(cliente, chave)
            assert entregar(dados) == 200 and not any(fila.count for fila in filas)
            call_command("reprocessar_audios_falae", "--dry-run")
            assert not any(fila.count for fila in filas)
            call_command("reprocessar_audios_falae")
            assert filas[1].count == 1 and not filas[0].count
        consumir()
        gravacao = Audio.objects.disponiveis().get(participante=pessoa)
        if falha_no_primeiro_envio:
            assert gravacao.pk == reserva.pk and gravacao.chave_arquivo == chave
        chave = gravacao.chave_arquivo
        assert gravacao.duracao_ms == 30000
        assert (
            EventoTelegram.objects.get(id_atualizacao_telegram=2)
            .respostas.get(tipo=EventoTelegram.Tipo.CONFIRMACAO)
            .resultado
            == EventoTelegram.Resultado.ENVIADO
        )
        assert api.download_file.call_count == 1 + int(falha_no_primeiro_envio)
        ouvir = reverse("falae:ouvir", args=[gravacao.pk])
        with closing(client.get(ouvir)) as resposta:
            assert b"".join(resposta.streaming_content) == original
        assert client.post(reverse("falae:excluir", args=[gravacao.pk])).status_code == 302
        assert client.get(ouvir).status_code == 404
        consumir()
        gravacao.refresh_from_db()
        assert gravacao.estado == Audio.Estado.EXCLUIDO
        assert not armazenamento._versoes(cliente, chave)
    finally:
        if chave:
            armazenamento.remover(chave)
