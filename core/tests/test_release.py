import subprocess
from pathlib import Path

import pytest

RELEASE = Path(__file__).resolve().parents[2] / "bin/release.sh"
COMANDOS = ["migrate --no-input", "schedule_traffic_control_jobs", "create_buckets", "agendar_falae"]


@pytest.mark.parametrize(
    "falha,comandos,retorno",
    [
        ("", COMANDOS, 0),
        ("create_buckets", COMANDOS, 0),
        ("migrate", COMANDOS[:1], 17),
        ("schedule_traffic_control_jobs", COMANDOS[:2], 17),
        ("agendar_falae", COMANDOS, 17),
    ],
)
def test_release_so_tolera_falha_de_create_buckets(tmp_path, falha, comandos, retorno):
    simulador = tmp_path / "python"
    simulador.write_text(
        """#!/bin/bash
[[ $1 == manage.py ]] || exit 99
shift
echo "$*"
if [[ $1 == "$FALHA" ]]; then exit 17; fi
"""
    )
    simulador.chmod(0o700)
    try:
        resultado = subprocess.run(
            ["/bin/bash", RELEASE],
            cwd=tmp_path,
            env={"PATH": str(tmp_path), "FALHA": falha},
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
        )
    except subprocess.CalledProcessError as erro:
        resultado = erro
    assert resultado.returncode == retorno
    assert resultado.stdout.splitlines() == comandos
    aviso = "Falha em create_buckets. O release continua; verifique o MinIO.\n"
    assert resultado.stderr == (aviso if falha == "create_buckets" else "")
