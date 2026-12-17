import base64
import hmac

import pytest
from cryptography.fernet import Fernet, InvalidToken

from falae.robo.protecao import calcular_hmac, cifrar, decifrar


def test_le_cifra_anterior_sem_chave_propria(settings):
    chave = hmac.digest(settings.SECRET_KEY.encode(), b"falae:temporario:v1", "sha256")
    anterior = Fernet(base64.urlsafe_b64encode(chave)).encrypt(b"referencia").decode()
    assert decifrar(anterior) == "referencia"


def test_chave_propria_nao_altera_vinculo(settings):
    anterior = cifrar("referencia")
    settings.FALAE_FERNET_KEY = "outra-chave-exclusiva-para-testes"
    with pytest.raises(InvalidToken):
        decifrar(anterior)
    for escopo, valor in [("start", "chave"), ("23", "123456")]:
        esperado = hmac.digest(settings.SECRET_KEY.encode(), f"falae:{escopo}:{valor}".encode(), "sha256").hex()
        assert calcular_hmac(escopo, valor) == esperado
    novo = cifrar("referencia")
    settings.SECRET_KEY = "nova-chave-do-django"
    assert decifrar(novo) == "referencia"
