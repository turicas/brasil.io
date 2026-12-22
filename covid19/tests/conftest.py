from tempfile import TemporaryDirectory

import pytest


@pytest.fixture(autouse=True)
def midia_temporaria(settings):
    with TemporaryDirectory() as diretorio:
        settings.MEDIA_ROOT = diretorio
        settings.STORAGES = {
            **settings.STORAGES,
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        }
        yield
