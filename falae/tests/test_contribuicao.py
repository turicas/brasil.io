from contextlib import closing
from datetime import timedelta
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
from django.conf import settings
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
def test_vincula_contribui_ouve_e_exclui(client, monkeypatch):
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
        consumir()
        gravacao = Audio.objects.disponiveis().get(participante=pessoa)
        chave = gravacao.chave_arquivo
        assert gravacao.duracao_ms == 30000
        assert (
            EventoTelegram.objects.get(id_atualizacao_telegram=2).resposta.resultado == EventoTelegram.Resultado.ENVIADO
        )
        assert api.download_file.call_count == 1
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
