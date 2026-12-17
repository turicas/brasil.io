import json
import resource
import secrets
import shutil
import subprocess
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter, time
from urllib.parse import urlsplit

import requests
from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings
from django.core.management.base import CommandError
from redis import Redis, RedisError
from redis.backoff import NoBackoff
from redis.retry import Retry
from rq import worker_registration
from rq.job import Job
from rq.results import Result
from rq_scheduler import Scheduler

from falae.audio import armazenamento
from falae.audio.analise import analisar
from falae.despacho import operacoes
from falae.management.comando import ComandoFalae
from falae.management.commands.agendar_falae import IDENTIFICADOR


def _ciclo(cliente: Redis, chave: bytes, dados: dict, agora: float, esperadas: set[str]) -> dict:
    idade = agora - int(chave.split(b"-")[0]) / 1000
    rq_ok = dados.get(b"type") == str(Result.Type.SUCCESSFUL.value).encode()
    retorno = None
    if rq_ok:
        retorno = Result.restore(IDENTIFICADOR, chave.decode(), dados, cliente).return_value
    # Não publicar valores arbitrários do Redis, nem aceitar o formato antigo que ocultava falhas.
    operacoes = {}
    if isinstance(retorno, dict):
        for nome in esperadas:
            item = retorno.get(nome)
            if isinstance(item, dict) and type(item.get("enfileiradas")) is int and item["enfileiradas"] >= 0:
                operacoes[nome] = {"ok": item.get("ok") is True, "enfileiradas": item["enfileiradas"]}
    ok = operacoes.keys() == esperadas and all(item["ok"] for item in operacoes.values())
    return {"ha_s": round(idade, 2), "rq_ok": rq_ok, "operacoes": operacoes, "ok": ok}


def _agenda(cliente: Redis) -> dict:
    """Consulta registros com validade e dois resultados, sem disparar ou remover tarefas."""
    prefixo = Scheduler.redis_scheduler_namespace_prefix
    agendadores = sum(
        cliente.ttl(chave) > 0 and cliente.hexists(chave, "birth") and not cliente.hexists(chave, "death")
        for chave in cliente.scan_iter(match=prefixo + "*", count=100)
    )
    filas = {}
    for nome in ("default", "telegram", "falae"):
        registros = cliente.smembers(worker_registration.WORKERS_BY_QUEUE_KEY % nome)
        workers = sum(cliente.ttl(chave) > 0 and not cliente.hexists(chave, "death") for chave in registros)
        filas[nome] = {"workers": workers, "pendentes": cliente.llen(f"rq:queue:{nome}")}
    proximo = cliente.zscore(Scheduler.scheduled_jobs_key, IDENTIFICADOR)
    destino = cliente.hget(Job.key_for(IDENTIFICADOR), "origin")
    ultimos = cliente.xrevrange(Result.get_key(IDENTIFICADOR), count=2)
    agora = time()
    esperadas = set(operacoes())
    ciclos = [_ciclo(cliente, chave, dados, agora, esperadas) for chave, dados in ultimos]
    return {
        "agendador": agendadores == 1,
        "agendadores": agendadores,
        "filas": filas,
        "despacho_na_falae": destino == b"falae",
        "proximo_despacho_s": round(proximo - agora, 2) if proximo is not None else None,
        "ultimo_sucesso_s": next((item["ha_s"] for item in ciclos if item["ok"]), None),
        "intervalo_s": round(ciclos[1]["ha_s"] - ciclos[0]["ha_s"], 2) if len(ciclos) == 2 else None,
        "ciclos": ciclos,
        "ok": (
            agendadores == 1
            and all(fila["workers"] > 0 for fila in filas.values())
            and proximo is not None
            and -120 <= proximo - agora <= 120
            and destino == b"falae"
            and len(ciclos) == 2
            and -5 <= ciclos[0]["ha_s"] <= 180
            and ciclos[1]["ha_s"] <= 300
            and all(item["ok"] for item in ciclos)
        ),
    }


def _cpu() -> float:
    consumo = resource.getrusage(resource.RUSAGE_CHILDREN)
    return consumo.ru_utime + consumo.ru_stime


def _audio() -> dict:
    with TemporaryDirectory() as pasta:
        caminho = Path(pasta) / "sinal.ogg"
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=60:sample_rate=48000",
                "-c:a",
                "libopus",
                "-b:a",
                "32k",
                "-vbr",
                "off",
                str(caminho),
            ],
            capture_output=True,
            check=True,
            timeout=20,
        )
        tamanho = caminho.stat().st_size
        inicio = perf_counter()
        cpu = _cpu()
        resultado = analisar(caminho)
        return {
            "analise_ms": round((perf_counter() - inicio) * 1000, 2),
            "cpu_ms": round((_cpu() - cpu) * 1000, 2),
            "duracao_ms": resultado.duracao_ms,
            "bytes": tamanho,
            "bytes_10h": tamanho * 600,
            "temporario_livre_bytes": shutil.disk_usage(pasta).free,
            "ok": not resultado.motivo and resultado.duracao_ms == 60000,
        }


def _acesso_anonimo(base: str, chave: str) -> dict:
    resultados = {}
    with requests.Session() as sessao:
        sessao.trust_env = False
        for nome, sufixo in [("leitura", f"/{chave}"), ("listagem", "?list-type=2&max-keys=1")]:
            sessao.cookies.clear()
            with sessao.get(
                f'{base.rstrip("/")}/{armazenamento.BUCKET}{sufixo}', stream=True, allow_redirects=False, timeout=(3, 8)
            ) as resposta:
                resultados[nome] = resposta.status_code
    return resultados


def _minio(externo: str | None, stderr) -> dict:
    if externo:
        url = urlsplit(externo)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or url.query
            or url.fragment
            or url.path not in ("", "/")
        ):
            raise CommandError("Use apenas a origem HTTPS da API S3, sem credenciais nem caminho.")
    armazenamento.verificar_privacidade()
    cliente = armazenamento._cliente()
    bucket = armazenamento.BUCKET
    chave = secrets.token_hex(32)
    if armazenamento._versoes(cliente, chave):
        raise CommandError("Colisão na chave de teste. Nenhuma escrita realizada.")
    resultado = {"versionamento": cliente.get_bucket_versioning(Bucket=bucket).get("Status", "inativo")}
    try:
        regras = cliente.get_bucket_encryption(Bucket=bucket)["ServerSideEncryptionConfiguration"]["Rules"]
        resultado["criptografia_padrao"] = [
            regra["ApplyServerSideEncryptionByDefault"]["SSEAlgorithm"] for regra in regras
        ]
    except ClientError as erro:
        resultado["criptografia_padrao"] = erro.response["Error"]["Code"]
    objeto = {"Bucket": bucket, "Key": chave}
    dados = secrets.token_bytes(64)
    stderr.write(f"Objeto sintético para reconciliação: {chave}")
    try:
        with TemporaryDirectory() as pasta:
            caminho = Path(pasta) / "amostra"
            caminho.write_bytes(dados)
            armazenamento.armazenar(chave, caminho)
        resposta = armazenamento.abrir(chave)
        with closing(resposta["Body"]) as corpo:
            resultado["leitura_autenticada"] = corpo.read() == dados
        resultado["criptografia_objeto"] = resposta.get("ServerSideEncryption")
        acessos = [_acesso_anonimo(settings.AWS_S3_ENDPOINT_URL, chave)]
        if externo:
            acessos.append(_acesso_anonimo(externo, chave))
        resultado["anonimo"] = acessos
    finally:
        armazenamento.remover(chave)
    try:
        cliente.head_object(**objeto)
    except ClientError as erro:
        if erro.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
            raise
    else:
        raise CommandError("O objeto sintético ainda existe. Confira a chave indicada.")
    resultado["removido"] = not armazenamento._versoes(cliente, chave)
    resultado["ok"] = (
        resultado["leitura_autenticada"]
        and resultado["removido"]
        and all(status == 403 for acesso in acessos for status in acesso.values())
    )
    return resultado


class Command(ComandoFalae):
    retomada = "Repita a verificação. No MinIO, confira se o objeto sintético indicado foi removido."
    help = "Confere o despacho RQ sem enviar mensagens, mede um áudio sintético ou testa o MinIO com um objeto temporário de 64 bytes."

    def add_arguments(self, parser):
        parser.add_argument("verificacao", choices=["rq", "audio", "minio"])
        parser.add_argument(
            "--externo", help="Somente minio: origem HTTPS adicional para testar leitura e listagem sem autenticação."
        )

    def handle(self, *args, **options):
        modo = options["verificacao"]
        externo = options["externo"]
        if externo and modo != "minio":
            raise CommandError("--externo só se aplica ao MinIO.")
        try:
            if modo == "rq":
                with Redis.from_url(
                    settings.REDIS_TASKS_URL, socket_timeout=3, socket_connect_timeout=3, retry=Retry(NoBackoff(), 0)
                ) as cliente:
                    resultado = _agenda(cliente)
            elif modo == "audio":
                resultado = _audio()
            else:
                resultado = _minio(externo, self.stderr)
        except (
            BotoCoreError,
            ClientError,
            RedisError,
            requests.RequestException,
            OSError,
            ValueError,
            subprocess.SubprocessError,
            RuntimeError,
        ) as erro:
            raise CommandError(f"Falha em {modo}: {type(erro).__name__}. Consulte falae/docs/verificacao.md.") from None
        self.stdout.write(json.dumps(resultado, ensure_ascii=False, indent=2))
        if not resultado["ok"]:
            raise CommandError(f"Verificação de {modo} não passou. Consulte falae/docs/verificacao.md.")
