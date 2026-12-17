import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from falae.audio.analise import MidiaInvalida, analisar


def gerar(caminho: Path, sinal: str) -> None:
    codec = ["-c:a", "libopus"] if caminho.suffix == ".ogg" else []
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", sinal, *codec, caminho],
        capture_output=True,
        check=True,
        timeout=10,
    )


@pytest.mark.parametrize("extensao", ["wav", "ogg"])
@pytest.mark.parametrize(
    ("duracao_ms", "motivo"),
    [(29999, "30 segundos"), (30000, ""), (180000, ""), (180001, "3 minutos")],
)
def test_limites_inclusivos(tmp_path, extensao, duracao_ms, motivo):
    caminho = tmp_path / f"tom.{extensao}"
    gerar(caminho, f"sine=r=48000:d={duracao_ms / 1000}")
    original = caminho.read_bytes()

    resultado = analisar(caminho)

    assert caminho.read_bytes() == original
    assert isinstance(resultado.duracao_ms, int)
    assert resultado.duracao_ms == duracao_ms
    assert -20 < resultado.pico_db < -15
    if motivo:
        assert motivo in resultado.motivo
        assert "grave" in resultado.motivo.lower()
    else:
        assert resultado.motivo == ""


def test_silencio_digital(tmp_path):
    caminho = tmp_path / "silencio.ogg"
    gerar(caminho, "anullsrc=r=48000:cl=mono:d=30")
    resultado = analisar(caminho)
    assert resultado.pico_db < -85
    assert "microfone" in resultado.motivo


@pytest.mark.parametrize(
    "sinal",
    [
        "sine=r=48000:d=30,volume=-68dB",
        "sine=r=48000:d=30,volume=-72dB",
        "sine=r=48000:d=0.2,adelay=29800",
        "anoisesrc=d=30:r=48000:amplitude=0.001:seed=42",
    ],
)
def test_preserva_sinal_fraco_pausas_e_ruido(tmp_path, sinal):
    caminho = tmp_path / "sinal.ogg"
    gerar(caminho, sinal)
    assert analisar(caminho).motivo == ""


@pytest.mark.parametrize("extensao", ["wav", "ogg"])
def test_truncado_nao_e_silencio(tmp_path, extensao):
    caminho = tmp_path / f"incompleto.{extensao}"
    gerar(caminho, "sine=r=48000:d=35")
    caminho.write_bytes(caminho.read_bytes()[:-1000])
    with pytest.raises(MidiaInvalida, match="incompleto"):
        analisar(caminho)


def test_pagina_ogg_corrompida_nao_e_ignorada(tmp_path):
    caminho = tmp_path / "corrompido.ogg"
    gerar(caminho, "sine=r=48000:d=30")
    dados = bytearray(caminho.read_bytes())
    dados[len(dados) // 2] ^= 0xFF
    caminho.write_bytes(dados)
    with pytest.raises(MidiaInvalida, match="corrompido"):
        analisar(caminho)


def test_sem_faixa_de_audio(tmp_path):
    caminho = tmp_path / "video.mp4"
    gerar(caminho, "color=size=16x16:d=0.1")
    with pytest.raises(MidiaInvalida, match="sem faixa de áudio"):
        analisar(caminho)


@pytest.mark.parametrize("dados", [b"", b"nao e audio"])
def test_arquivo_invalido(tmp_path, dados):
    caminho = tmp_path / "quebrado.ogg"
    caminho.write_bytes(dados)
    with pytest.raises(MidiaInvalida, match="inválido"):
        analisar(caminho)


def test_arquivo_ausente_e_falha_de_infraestrutura(tmp_path):
    with pytest.raises(FileNotFoundError):
        analisar(tmp_path / "ausente")


def test_falta_de_binario_nao_recusa_participante(tmp_path, monkeypatch):
    caminho = tmp_path / "arquivo"
    caminho.touch()
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(FileNotFoundError):
        analisar(caminho)


@pytest.mark.parametrize("erro", [subprocess.TimeoutExpired("ffprobe", 1), subprocess.CalledProcessError(1, "ffprobe")])
def test_falha_de_execucao_nao_recusa_participante(tmp_path, monkeypatch, erro):
    caminho = tmp_path / "arquivo"
    caminho.touch()

    def falhar(*args, **kwargs):
        raise erro

    monkeypatch.setattr(subprocess, "run", falhar)
    with pytest.raises(type(erro)):
        analisar(caminho)


def test_amostras_locais_so_em_agregado(tmp_path):
    gerar(tmp_path / "pessoal.ogg", "sine=r=48000:d=30")
    gerar(tmp_path / "pessoal.wav", "anullsrc=r=48000:cl=mono:d=30")
    (tmp_path / "pessoal-corrompido").write_bytes(b"corrompido")

    processo = subprocess.run(
        [sys.executable, "-m", "falae.audio.analise", "amostras", tmp_path, "aceitar"],
        env={nome: valor for nome, valor in os.environ.items() if nome != "DJANGO_SETTINGS_MODULE"},
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    assert "pessoal" not in processo.stdout + processo.stderr
    assert str(tmp_path) not in processo.stdout + processo.stderr
    resumo = json.loads(processo.stdout)
    assert resumo["total"] == 3
    assert resumo["aceitos"] == resumo["recusados"] == resumo["invalidos"] == 1
    assert resumo["recusas_indevidas"] == 2
    assert resumo["duracao_ms"] == [30000, 30000]
    assert resumo["pico_db"][0] < resumo["pico_db"][1]
    assert resumo["tempo_ms"][0] > 0
