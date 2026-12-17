import os
import re
from functools import lru_cache
from pathlib import Path
from threading import Lock

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings

BUCKET = "falae"


class ErroPrivacidade(RuntimeError):
    """Não foi possível garantir um destino privado para o áudio."""


def diagnostico_s3(erro: Exception | None) -> dict:
    """Extrai só os campos de diagnóstico. A mensagem do serviço pode incluir a chave do arquivo."""
    if isinstance(erro, ErroPrivacidade):
        erro = erro.__cause__
    if not isinstance(erro, ClientError):
        return {}
    dados = {}
    codigo = erro.response.get("Error", {}).get("Code")
    status = erro.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    if erro.operation_name in {
        "PutObject",
        "GetObject",
        "DeleteObject",
        "ListObjectVersions",
        "GetBucketPolicy",
        "CreateBucket",
    }:
        dados["operacao"] = erro.operation_name
    if type(status) is int and 100 <= status <= 599:
        dados["http"] = status
    if isinstance(codigo, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", codigo):
        dados["codigo"] = codigo
    return {"s3": dados} if dados else {}


@lru_cache(maxsize=1)
def _criar_cliente(endereco: str, chave: str, segredo: str):
    return boto3.session.Session().client(
        "s3",
        endpoint_url=endereco,
        aws_access_key_id=chave,
        aws_secret_access_key=segredo,
        region_name="us-east-1",
        config=Config(connect_timeout=3, read_timeout=30, retries={"total_max_attempts": 2}),
    )


_trava = Lock()


def _apos_fork() -> None:
    # O filho não pode usar conexões do pai nem esperar por uma trava herdada.
    global _trava
    _trava = Lock()
    _criar_cliente.cache_clear()


os.register_at_fork(after_in_child=_apos_fork)


def _cliente():
    configuracao = (settings.AWS_S3_ENDPOINT_URL, settings.AWS_S3_ACCESS_KEY_ID, settings.AWS_S3_SECRET_ACCESS_KEY)
    if not all(configuracao):
        raise ErroPrivacidade("Faltam o endereço ou as credenciais do MinIO para falae.")
    with _trava:
        return _criar_cliente(*configuracao)


def _verificar_destino() -> None:
    if BUCKET in (settings.AWS_S3_DATASETS_BUCKET_NAME, settings.AWS_STORAGE_BUCKET_NAME):
        raise ErroPrivacidade("O bucket falae precisa ser exclusivo das gravações.")


def _cliente_privado(*, criar: bool = False):
    _verificar_destino()
    try:
        cliente = _cliente()
        if criar:
            cliente.create_bucket(Bucket=BUCKET)
    except (BotoCoreError, ClientError) as erro:
        raise ErroPrivacidade("Não foi possível preparar o bucket falae no MinIO.") from erro

    try:
        cliente.get_bucket_policy(Bucket=BUCKET)
    except ClientError as erro:
        codigo = erro.response.get("Error", {}).get("Code")
        status = erro.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if codigo == "NoSuchBucketPolicy" and status == 404:
            return cliente
        raise ErroPrivacidade("Não foi possível consultar a política do bucket falae.") from erro
    except BotoCoreError as erro:
        raise ErroPrivacidade("Não foi possível consultar a política do bucket falae.") from erro
    raise ErroPrivacidade("O bucket falae tem política explícita. Revise as permissões antes de liberar a coleta.")


def preparar_bucket(buckets: list[str]) -> None:
    """Cria apenas se ausente e verifica também instalações existentes."""
    _cliente_privado(criar=BUCKET not in buckets)


def verificar_privacidade() -> None:
    """Exige o padrão privado do MinIO, sem tentar interpretar políticas."""
    _cliente_privado()


def armazenar(chave: str, caminho: Path) -> None:
    cliente = _cliente_privado()
    with caminho.open("rb") as arquivo:
        cliente.put_object(Bucket=BUCKET, Key=chave, Body=arquivo)


def abrir(chave: str, intervalo: str | None = None) -> dict:
    """Retorna a resposta do S3. Quem consome o fluxo deve fechar Body."""
    parametros = {} if intervalo is None else {"Range": intervalo}
    return _cliente_privado().get_object(Bucket=BUCKET, Key=chave, **parametros)


def _versoes(cliente, chave: str) -> list[str]:
    paginas = cliente.get_paginator("list_object_versions").paginate(Bucket=BUCKET, Prefix=chave)
    versoes = []
    completa = False
    for pagina in paginas:
        completa = pagina.get("IsTruncated") is False
        for grupo in ("Versions", "DeleteMarkers"):
            for item in pagina.get(grupo, []):
                if item["Key"] == chave:
                    versoes.append(item["VersionId"])
    if not completa:
        raise RuntimeError("Listagem incompleta do MinIO. Não foi possível confirmar a exclusão.")
    return versoes


def remover(chave: str) -> None:
    """Permite o expurgo mesmo após uma falha na política de privacidade."""
    _verificar_destino()
    cliente = _cliente()
    versoes = _versoes(cliente, chave)
    if not versoes:
        return
    for versao in versoes:
        cliente.delete_object(Bucket=BUCKET, Key=chave, VersionId=versao)
    if _versoes(cliente, chave):
        raise RuntimeError("O MinIO não confirmou a exclusão de todas as versões da gravação.")
