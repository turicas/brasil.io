from contextlib import nullcontext

import pytest


@pytest.fixture
def cota_disponivel(monkeypatch):
    """Os testes de domínio simulam a passagem do tempo sem avançar o relógio do Redis."""
    monkeypatch.setattr("falae.robo.limite.envio", nullcontext)
