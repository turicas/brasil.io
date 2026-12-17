import json
from io import StringIO
from unittest.mock import Mock

import django_rq
import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django_rq.settings import QUEUES
from rq import SimpleWorker

from falae.tests.test_conversa import redis_isolado  # noqa: F401


def verificar(*argumentos):
    saida = StringIO()
    call_command("verificar_falae", *argumentos, stdout=saida)
    return json.loads(saida.getvalue())


@pytest.mark.django_db
@pytest.mark.usefixtures("redis_isolado")
def test_agenda_nao_prova_execucao(monkeypatch, settings):
    settings.FALAE_TELEGRAM_BOT_TOKEN = ""
    monkeypatch.setitem(QUEUES["falae"], "ASYNC", True)
    fila = django_rq.get_queue("falae")
    monkeypatch.setattr(
        "falae.management.commands.verificar_falae.Redis.from_url", lambda *args, **kwargs: fila.connection
    )
    agenda = django_rq.get_scheduler("default")
    call_command("agendar_falae")
    agenda.register_birth()
    processos = {}
    for nome in ("default", "telegram", "falae"):
        processos[nome] = SimpleWorker([django_rq.get_queue(nome)], connection=fila.connection)
        processos[nome].register_birth()

    def ciclo():
        agenda.connection.zadd(agenda.scheduled_jobs_key, {"falae-despacho": 0})
        agenda.enqueue_jobs()
        assert SimpleWorker([fila], connection=fila.connection).work(burst=True, max_jobs=1)

    def nao_passou():
        saida = StringIO()
        with pytest.raises(CommandError, match="rq"):
            call_command("verificar_falae", "rq", stdout=saida)
        return json.loads(saida.getvalue())

    assert not nao_passou()["ciclos"]
    ciclo()
    assert len(nao_passou()["ciclos"]) == 1
    ciclo()
    resultado = verificar("rq")
    assert resultado["agendador"] and resultado["ultimo_sucesso_s"] < 30
    assert len(resultado["ciclos"]) == 2 and all(item["ok"] for item in resultado["ciclos"])
    assert fila.count == 0 and "falae-despacho" in agenda
    for nome, processo in processos.items():
        processo.register_death()
        filas = nao_passou()["filas"]
        assert [chave for chave, dados in filas.items() if not dados["workers"]] == [nome]
        SimpleWorker([django_rq.get_queue(nome)], connection=fila.connection).register_birth()
    with monkeypatch.context() as contexto:
        contexto.setattr("falae.despacho.recuperar", Mock(side_effect=RuntimeError("segredo")))
        ciclo()
        ultimo = nao_passou()["ciclos"][0]
        assert ultimo["rq_ok"] and not ultimo["ok"]
        assert not ultimo["operacoes"]["audio.recuperar"]["ok"] and "segredo" not in str(ultimo)
    ciclo()
    ciclo()
    assert verificar("rq")["ok"]
    agenda.register_death()
    assert not nao_passou()["agendador"]


def test_diagnostico_nao_imprime_segredos(settings, monkeypatch):
    settings.REDIS_TASKS_URL = "redis://:nao-expor@localhost:1"
    monkeypatch.setattr(
        "falae.management.commands.verificar_falae.Redis.from_url",
        Mock(side_effect=ValueError(settings.REDIS_TASKS_URL)),
    )
    saida = StringIO()
    with pytest.raises(CommandError, match="rq") as erro:
        call_command("verificar_falae", "rq", stdout=saida)
    assert "nao-expor" not in saida.getvalue() + str(erro.value)


def test_prova_de_audio_sem_telegram():
    dados = verificar("audio")
    assert dados["duracao_ms"] == 60000
    assert dados["bytes"] > 0 and dados["analise_ms"] > 0
    assert dados["bytes_10h"] == dados["bytes"] * 600


@pytest.mark.parametrize("status", [200, 302, 403, 404])
def test_prova_minio_remove_apenas_o_objeto_sintetico(monkeypatch, status):
    from io import BytesIO

    from botocore.exceptions import ClientError

    from falae.management.commands import verificar_falae

    armazenamento = Mock(BUCKET="falae")
    armazenamento._versoes.return_value = []
    cliente = armazenamento._cliente.return_value
    cliente.get_bucket_versioning.return_value = {}
    cliente.get_bucket_encryption.return_value = {"ServerSideEncryptionConfiguration": {"Rules": []}}
    cliente.head_object.side_effect = ClientError(
        {"ResponseMetadata": {"HTTPStatusCode": 404}, "Error": {"Code": "404"}}, "HeadObject"
    )

    def gravar(chave, caminho):
        assert len(caminho.read_bytes()) == 64
        armazenamento.abrir.return_value = {"Body": BytesIO(caminho.read_bytes())}

    armazenamento.armazenar.side_effect = gravar
    monkeypatch.setattr(verificar_falae, "armazenamento", armazenamento)
    acessos = Mock(side_effect=[{"leitura": 403, "listagem": 403}, {"leitura": status, "listagem": 403}])
    monkeypatch.setattr(verificar_falae, "_acesso_anonimo", acessos)
    argumentos = ("minio", "--externo", "https://storage.example.org")
    if status == 403:
        resultado = verificar(*argumentos)
        assert resultado["removido"] and resultado["criptografia_objeto"] is None
    else:
        with pytest.raises(CommandError, match="minio"):
            verificar(*argumentos)
    chave = armazenamento.armazenar.call_args.args[0]
    assert len(chave) == 64
    armazenamento.remover.assert_called_once_with(chave)
    cliente.head_object.assert_called_once_with(Bucket="falae", Key=chave)


@pytest.mark.parametrize(
    "origem",
    ["http://storage.example.org", "https://usuario:segredo@storage.example.org", "https://storage.example.org/falae"],
)
def test_endereco_externo_invalido_nao_escreve(monkeypatch, origem):
    from falae.management.commands import verificar_falae

    armazenamento = Mock()
    monkeypatch.setattr(verificar_falae, "armazenamento", armazenamento)
    with pytest.raises(CommandError, match="HTTPS"):
        verificar("minio", "--externo", origem)
    armazenamento.armazenar.assert_not_called()


@pytest.mark.parametrize(
    "argumentos,alvo,instrucao",
    [
        (("agendar_falae", "--executar"), "agendar_falae.executar", "--executar"),
        (("configurar_robo_falae",), "configurar_robo_falae.robo.configurado", "--conferir"),
        (("excluir_dados_falae", "usuario", "123"), "excluir_dados_falae.expurgar", "--confirmar"),
        (("verificar_falae", "audio"), "verificar_falae._audio", "Repita"),
    ],
)
def test_interrupcao_orienta_retomada(argumentos, alvo, instrucao, monkeypatch):
    monkeypatch.setattr(f"falae.management.commands.{alvo}", Mock(side_effect=KeyboardInterrupt))
    with pytest.raises(CommandError) as erro:
        call_command(*argumentos)
    assert erro.value.returncode == 130 and instrucao in str(erro.value)
