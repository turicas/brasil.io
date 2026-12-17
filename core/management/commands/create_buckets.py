from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from falae.audio.armazenamento import BUCKET, preparar_bucket
from project.storage import storage
from project.utils.errors import report_error


class Command(BaseCommand):
    help = "Create base buckets"

    def handle(self, *args, **kwargs):
        falhas = []
        try:
            buckets = storage.buckets()
        except Exception:
            falhas.append("listagem")
        else:
            try:
                preparar_bucket(buckets)
            except Exception:
                falhas.append("falae")

            for destino, bucket in (
                ("conjuntos de dados", settings.AWS_S3_DATASETS_BUCKET_NAME),
                ("arquivos do site", settings.AWS_STORAGE_BUCKET_NAME),
            ):
                if bucket == BUCKET or bucket in buckets:
                    continue
                try:
                    storage.create_bucket(bucket)
                except Exception:
                    falhas.append(destino)

        if falhas:
            mensagem = "Falha ao preparar os buckets do MinIO."
            report_error(mensagem, {"falhas": falhas}, "error")
            raise CommandError(f"{mensagem} Verifique: {', '.join(falhas)}.")
