import multiprocessing
from io import BytesIO, StringIO
from unittest.mock import Mock

import boto3
import pytest
from botocore.exceptions import ClientError, ReadTimeoutError
from botocore.response import StreamingBody
from botocore.stub import ANY, Stubber
from django.core.management.base import CommandError
from django.test import override_settings

from core.management.commands import create_buckets
from falae.audio import armazenamento as arquivos

BUCKET = {"Bucket": "falae"}
CHAVE = "49c8a66021d344998c75aebecf93d16b"
OBJETO = {**BUCKET, "Key": CHAVE}


@pytest.fixture
def alerta(monkeypatch):
    relatar = Mock()
    monkeypatch.setattr(create_buckets, "report_error", relatar)
    return relatar


@pytest.fixture
def s3(monkeypatch, alerta):
    cliente = boto3.client(
        "s3",
        region_name="us-east-1",
        endpoint_url="http://localhost:9000",
        aws_access_key_id="teste",
        aws_secret_access_key="teste",
    )
    monkeypatch.setattr(arquivos, "_cliente", lambda: cliente)
    monkeypatch.setattr(create_buckets.storage, "client", cliente)
    with override_settings(AWS_S3_DATASETS_BUCKET_NAME="dataset", AWS_STORAGE_BUCKET_NAME="main"), Stubber(
        cliente
    ) as stub:
        yield stub
        stub.assert_no_pending_responses()


def sem_politica(s3):
    s3.add_client_error("get_bucket_policy", "NoSuchBucketPolicy", http_status_code=404, expected_params=BUCKET)


def listar_buckets(s3, *nomes):
    s3.add_response("list_buckets", {"Buckets": [{"Name": nome} for nome in nomes]}, {})


def test_instalacao_vazia_e_reexecucao(s3):
    listar_buckets(s3)
    s3.add_response("create_bucket", {}, BUCKET)
    sem_politica(s3)
    for nome in ("dataset", "main"):
        s3.add_response("create_bucket", {}, {"Bucket": nome})
    create_buckets.Command().handle()
    listar_buckets(s3, "dataset", "main", "falae")
    sem_politica(s3)
    create_buckets.Command().handle()


def test_tenta_todos_os_buckets_e_relata_falhas_sem_dados_sensiveis(s3, alerta):
    listar_buckets(s3)
    for nome in ("falae", "dataset"):
        s3.add_client_error(
            "create_bucket",
            "AccessDenied",
            service_message="SEGREDO",
            http_status_code=403,
            expected_params={"Bucket": nome},
        )
    s3.add_response("create_bucket", {}, {"Bucket": "main"})
    saida = StringIO()
    with pytest.raises(CommandError, match="falae") as erro:
        create_buckets.Command(stdout=saida, stderr=saida).handle()
    alerta.assert_called_once()
    assert "SEGREDO" not in f"{alerta.call_args} {erro.value} {saida.getvalue()}"
    assert erro.value.__context__ is None


def test_falha_na_listagem_avisa_sem_expor_erro_do_minio(s3, alerta):
    s3.add_client_error("list_buckets", "AccessDenied", service_message="SEGREDO", http_status_code=403)
    with pytest.raises(CommandError) as erro:
        create_buckets.Command().handle()
    alerta.assert_called_once()
    assert "SEGREDO" not in f"{alerta.call_args} {erro.value}"


def test_falha_apenas_no_bucket_do_site_tambem_retorna_erro(s3, alerta):
    listar_buckets(s3, "dataset", "falae")
    sem_politica(s3)
    s3.add_client_error("create_bucket", "AccessDenied", http_status_code=403, expected_params={"Bucket": "main"})
    with pytest.raises(CommandError):
        create_buckets.Command().handle()
    alerta.assert_called_once()


@pytest.fixture(params=["AWS_STORAGE_BUCKET_NAME", "AWS_S3_DATASETS_BUCKET_NAME"])
def s3_em_conflito(request, monkeypatch, alerta):
    cliente = Mock()
    cliente.list_buckets.return_value = {"Buckets": []}
    monkeypatch.setattr(arquivos, "_cliente", lambda: cliente)
    monkeypatch.setattr(create_buckets.storage, "client", cliente)
    destinos = {"AWS_STORAGE_BUCKET_NAME": "outro", "AWS_S3_DATASETS_BUCKET_NAME": "outro"}
    destinos[request.param] = "falae"
    with override_settings(**destinos):
        yield cliente


def test_destino_em_conflito_cria_apenas_o_outro_bucket(s3_em_conflito):
    with pytest.raises(CommandError, match="falae"):
        create_buckets.Command().handle()
    s3_em_conflito.create_bucket.assert_called_once_with(Bucket="outro")


def test_nao_altera_politica_existente(s3):
    listar_buckets(s3, "dataset", "main", "falae")
    s3.add_response(
        "get_bucket_policy",
        {"Policy": '{"Statement":[{"Effect":"Allow","Principal":"*","Action":"s3:*","Resource":"*"}]}'},
        BUCKET,
    )
    with pytest.raises(CommandError, match="falae"):
        create_buckets.Command().handle()


def test_sem_permissao_para_criar(s3):
    listar_buckets(s3, "dataset", "main")
    s3.add_client_error("create_bucket", "AccessDenied", http_status_code=403, expected_params=BUCKET)
    with pytest.raises(CommandError, match="falae"):
        create_buckets.Command().handle()


@pytest.mark.parametrize(
    "codigo,status", [("AccessDenied", 403), ("NoSuchBucket", 404), ("404", 404), ("NoSuchBucketPolicy", 403)]
)
def test_erro_de_consulta_bloqueia_armazenamento(s3, tmp_path, codigo, status):
    caminho = tmp_path / "teste"
    caminho.write_bytes(b"teste")
    s3.add_client_error("get_bucket_policy", codigo, http_status_code=status, expected_params=BUCKET)
    with pytest.raises(arquivos.ErroPrivacidade):
        arquivos.armazenar(CHAVE, caminho)


@pytest.mark.parametrize("politica", [{}, {"Policy": "?"}, {"Policy": '{"Statement":[]}'}])
def test_verifica_novamente_antes_de_ler(s3, politica):
    sem_politica(s3)
    arquivos.verificar_privacidade()
    s3.add_response("get_bucket_policy", politica, BUCKET)
    with pytest.raises(arquivos.ErroPrivacidade):
        arquivos.abrir(CHAVE)


def test_tempo_esgotado_bloqueia_acesso(s3, monkeypatch):
    def indisponivel(**kwargs):
        raise ReadTimeoutError(endpoint_url="http://localhost:9000")

    monkeypatch.setattr(arquivos._cliente(), "get_bucket_policy", indisponivel)
    with pytest.raises(arquivos.ErroPrivacidade):
        arquivos.verificar_privacidade()


def test_nao_compartilha_destino_com_outros_arquivos(s3_em_conflito):
    with pytest.raises(arquivos.ErroPrivacidade, match="precisa ser exclusivo"):
        arquivos.verificar_privacidade()
    assert not s3_em_conflito.mock_calls


def test_nao_remove_gravacao_de_bucket_compartilhado(s3_em_conflito):
    with pytest.raises(arquivos.ErroPrivacidade, match="precisa ser exclusivo"):
        arquivos.remover(CHAVE)
    assert not s3_em_conflito.mock_calls


def test_grava_original_sem_url_e_revalida_politica(s3, tmp_path):
    caminho = tmp_path / "original"
    caminho.write_bytes(b"som")
    sem_politica(s3)
    s3.add_response("put_object", {}, {**OBJETO, "Body": ANY})
    assert arquivos.armazenar(CHAVE, caminho) is None
    s3.add_response("get_bucket_policy", {"Policy": "{}"}, BUCKET)
    with pytest.raises(arquivos.ErroPrivacidade):
        arquivos.armazenar(CHAVE, caminho)


@pytest.mark.parametrize("intervalo", [None, "bytes=0-2"])
def test_leitura_em_fluxo_preserva_resposta(s3, intervalo):
    sem_politica(s3)
    resposta = {"Body": StreamingBody(BytesIO(b"som"), 3), "ContentLength": 3}
    parametros = OBJETO.copy()
    if intervalo:
        parametros["Range"] = intervalo
        resposta["ContentRange"] = "bytes 0-2/10"
    s3.add_response("get_object", resposta, parametros)
    leitura = arquivos.abrir(CHAVE, intervalo)
    assert leitura == resposta
    with leitura["Body"] as corpo:
        assert corpo.read() == b"som"


def listar_versoes(s3, resposta, **marcadores):
    s3.add_response(
        "list_object_versions", {"IsTruncated": False, **resposta}, {**BUCKET, "Prefix": CHAVE, **marcadores}
    )


def test_remove_versoes_e_marcadores_somente_da_chave_exata(s3):
    listar_versoes(
        s3,
        {
            "Versions": [{"Key": CHAVE, "VersionId": "atual"}],
            "IsTruncated": True,
            "NextKeyMarker": CHAVE,
            "NextVersionIdMarker": "atual",
        },
    )
    listar_versoes(
        s3,
        {
            "Versions": [{"Key": CHAVE, "VersionId": "null"}, {"Key": CHAVE + "-outra", "VersionId": "vizinha"}],
            "DeleteMarkers": [{"Key": CHAVE, "VersionId": "marcador"}],
        },
        KeyMarker=CHAVE,
        VersionIdMarker="atual",
    )
    for versao in ("atual", "null", "marcador"):
        s3.add_response("delete_object", {}, {**OBJETO, "VersionId": versao})
    listar_versoes(s3, {})
    arquivos.remover(CHAVE)
    listar_versoes(s3, {})
    arquivos.remover(CHAVE)


def test_recusa_exclusao_incompleta(s3):
    versoes = {"Versions": [{"Key": CHAVE, "VersionId": "retida"}]}
    listar_versoes(s3, versoes)
    s3.add_response("delete_object", {}, {**OBJETO, "VersionId": "retida"})
    listar_versoes(s3, versoes)
    with pytest.raises(RuntimeError, match="exclusão"):
        arquivos.remover(CHAVE)


def test_nao_confunde_falta_de_permissao_com_chave_ausente(s3):
    s3.add_client_error("list_object_versions", "AccessDenied", http_status_code=403)
    with pytest.raises(ClientError):
        arquivos.remover(CHAVE)


@pytest.mark.parametrize("resposta", [{}, {"IsTruncated": True}])
def test_listagem_inconclusiva_nao_confirma_exclusao(s3, resposta):
    s3.add_response("list_object_versions", resposta, {**BUCKET, "Prefix": CHAVE})
    with pytest.raises(RuntimeError, match="exclusão"):
        arquivos.remover(CHAVE)


@pytest.fixture
def cliente_local():
    with override_settings(
        AWS_S3_ENDPOINT_URL="https://minio.invalid", AWS_S3_ACCESS_KEY_ID="teste", AWS_S3_SECRET_ACCESS_KEY="teste"
    ):
        yield arquivos._cliente()


@pytest.mark.parametrize(
    "campo,valor",
    [
        ("AWS_S3_ENDPOINT_URL", "https://outro.invalid"),
        ("AWS_S3_ACCESS_KEY_ID", "outra-chave"),
        ("AWS_S3_SECRET_ACCESS_KEY", "outro-segredo"),
    ],
)
def test_reutiliza_cliente_somente_com_a_mesma_configuracao(cliente_local, campo, valor):
    assert arquivos._cliente() is cliente_local
    config = cliente_local.meta.config
    assert (config.connect_timeout, config.read_timeout, config.retries["total_max_attempts"]) == (3, 30, 2)
    with override_settings(**{campo: valor}):
        outro = arquivos._cliente()
        assert outro is not cliente_local
        assert arquivos._cliente() is outro
    assert arquivos._cliente() is not outro
    with override_settings(**{campo: ""}), pytest.raises(arquivos.ErroPrivacidade):
        arquivos._cliente()


def test_fork_nao_reutiliza_conexoes_do_pai(cliente_local):
    def conferir_cliente():
        cliente = arquivos._cliente()
        assert cliente is not cliente_local
        assert arquivos._cliente() is cliente

    filho = multiprocessing.get_context("fork").Process(target=conferir_cliente)
    filho.start()
    try:
        filho.join(timeout=3)
        assert filho.exitcode == 0
    finally:
        if filho.is_alive():
            filho.kill()
            filho.join(timeout=1)
    assert arquivos._cliente() is cliente_local


def test_reuso_do_cliente_nao_dispensa_consulta_por_intervalo_ou_gravacao(cliente_local, tmp_path):
    assert arquivos._cliente() is cliente_local
    with Stubber(cliente_local) as stub:
        sem_politica(stub)
        stub.add_response("get_object", {}, {**OBJETO, "Range": "bytes=0-1"})
        arquivos.abrir(CHAVE, "bytes=0-1")
        stub.add_response("get_bucket_policy", {"Policy": "{}"}, BUCKET)
        with pytest.raises(arquivos.ErroPrivacidade):
            arquivos.abrir(CHAVE, "bytes=2-3")
        stub.add_client_error("get_bucket_policy", "AccessDenied", http_status_code=403, expected_params=BUCKET)
        with pytest.raises(arquivos.ErroPrivacidade):
            arquivos.armazenar(CHAVE, tmp_path / "audio")
        stub.assert_no_pending_responses()
