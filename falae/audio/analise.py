"""Mede a primeira faixa de áudio sem alterar o arquivo nem registrar dados pessoais."""

import argparse
import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

LIMIAR_DB = -90.5
ENTRADA = ["-protocol_whitelist", "file", "-format_whitelist", "ogg,wav,mp3,mov"]
INCOMPLETO = "Áudio incompleto ou corrompido. Grave e envie outra mensagem de voz."
INVALIDO = "Formato de áudio inválido. Grave outra mensagem de voz no Telegram."


class MidiaInvalida(ValueError):
    """O arquivo não pôde ser lido como áudio. A falha não é do serviço de análise."""


@dataclass(frozen=True)
class Analise:
    duracao_ms: int
    pico_db: float
    motivo: str


def _executar(comando: list[str | Path]) -> subprocess.CompletedProcess:
    try:
        processo = subprocess.run(comando, capture_output=True, check=True, timeout=30, text=True, errors="replace")
    except subprocess.CalledProcessError as erro:
        diagnostico = erro.stderr or ""
        if erro.returncode > 0:
            if any(
                texto in diagnostico
                for texto in ("Packet corrupt", "CRC mismatch", "corrupt input", "Input buffer exhausted")
            ):
                raise MidiaInvalida(INCOMPLETO) from None
            if any(
                texto in diagnostico
                for texto in ("Invalid data found", "not on whitelist", "moov atom not found", "End of file")
            ):
                raise MidiaInvalida(INVALIDO) from None
        raise
    if "CRC mismatch" in processo.stderr:
        raise MidiaInvalida(INCOMPLETO)
    return processo


def _verificar_fim_ogg(caminho: Path) -> None:
    # Mesmo com -xerror, o FFmpeg pode ignorar a última página se a transferência parar no meio dela.
    tamanho = caminho.stat().st_size
    with caminho.open("rb") as arquivo:
        arquivo.seek(max(0, tamanho - 65307))  # Cabeçalho de 27 bytes e até 255 segmentos de 255 bytes cada.
        final = arquivo.read()
    inicio = final.rfind(b"OggS\x00")
    if inicio == -1:
        raise MidiaInvalida(INCOMPLETO)
    pagina = final[inicio:]
    if len(pagina) < 27 or not pagina[5] & 4:
        raise MidiaInvalida(INCOMPLETO)
    cabecalho = 27 + pagina[26]
    if cabecalho + sum(pagina[27:cabecalho]) != len(pagina):
        raise MidiaInvalida(INCOMPLETO)


def _duracao(caminho: Path) -> float:
    processo = _executar(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-read_intervals",
            "%+#1",
            "-show_entries",
            "stream=duration,sample_rate,codec_name:format=format_name:packet_side_data=skip_samples",
            "-of",
            "json",
            *ENTRADA,
            "-i",
            caminho,
        ]
    )
    try:
        dados = json.loads(processo.stdout)
    except json.JSONDecodeError as erro:
        raise RuntimeError("Resposta inválida do ffprobe.") from erro
    if not dados.get("streams"):
        raise MidiaInvalida("Arquivo sem faixa de áudio. Grave uma mensagem de voz no Telegram.")
    faixa = dados["streams"][0]
    if not dados.get("packets") or "duration" not in faixa:
        raise MidiaInvalida(INVALIDO)
    segundos = float(faixa["duration"])
    if dados["format"]["format_name"] == "ogg":
        _verificar_fim_ogg(caminho)
        if faixa.get("codec_name") == "opus":
            # O tempo do contêiner inclui as amostras iniciais descartadas pelo decodificador.
            for dado in dados["packets"][0].get("side_data_list", []):
                segundos -= dado.get("skip_samples", 0) / int(faixa["sample_rate"])
    if segundos <= 0:
        raise MidiaInvalida(INVALIDO)
    return segundos * 1000


def _pico(caminho: Path) -> float:
    processo = _executar(
        [
            "ffmpeg",
            "-nostdin",
            "-nostats",
            "-hide_banner",
            "-xerror",
            "-err_detect",
            "explode",
            *ENTRADA,
            "-i",
            caminho,
            "-map",
            "0:a:0",
            "-af",
            "volumedetect",
            "-f",
            "null",
            "-",
        ]
    )
    pico = re.search(r"^\[Parsed_volumedetect_\d+ @ [^\]]+\] max_volume: (-?[\d.]+) dB$", processo.stderr, re.MULTILINE)
    if not pico:
        raise RuntimeError("O FFmpeg não informou o pico da gravação.")
    return float(pico[1])


def analisar(caminho: Path) -> Analise:
    """Retorna o motivo da recusa ou uma string vazia. Mídia inválida gera MidiaInvalida; falhas externas propagam."""
    caminho = caminho.resolve(strict=True)
    duracao_ms = round(_duracao(caminho))
    pico_db = _pico(caminho)
    motivo = ""
    if duracao_ms < 30000:
        motivo = "O áudio ficou curto. Grave outra mensagem com pelo menos 30 segundos."
    elif duracao_ms > 180000:
        motivo = "O áudio ficou longo. Grave outra mensagem de até 3 minutos."
    elif pico_db < LIMIAR_DB:
        motivo = "Não deu para ouvir o áudio. Confira o microfone e grave outra mensagem."
    return Analise(duracao_ms, pico_db, motivo)


def _intervalo(valores: list[float]) -> list[float]:
    return [min(valores), max(valores)] if valores else []


def _resumo(caminhos: list[Path], aceitar: bool) -> dict:
    duracoes, picos, tempos = [], [], []
    aceitos = invalidos = 0
    inicio_grupo = time.perf_counter()
    total = len(caminhos)
    for indice, caminho in enumerate(caminhos, 1):
        inicio = time.perf_counter()
        try:
            resultado = analisar(caminho)
        except MidiaInvalida:
            invalidos += 1
        else:
            duracoes.append(resultado.duracao_ms)
            picos.append(resultado.pico_db)
            aceitos += not resultado.motivo
        tempos.append(round((time.perf_counter() - inicio) * 1000, 2))
        if total > 2:
            taxa = indice / (time.perf_counter() - inicio_grupo)
            print(
                f"{indice}/{total} ({indice / total:.0%}), {taxa:.1f}/s ETA: {(total - indice) / taxa:.1f}s",
                file=sys.stderr,
            )
    return {
        "total": total,
        "aceitos": aceitos,
        "recusados": total - invalidos - aceitos,
        "invalidos": invalidos,
        "recusas_indevidas": total - aceitos if aceitar else 0,
        "aceites_indevidos": 0 if aceitar else aceitos,
        "duracao_ms": _intervalo(duracoes),
        "pico_db": _intervalo(picos),
        "tempo_ms": _intervalo(tempos),
    }


def _sinteticos() -> dict:
    casos = {
        "29.999 s": ("sine=r=48000:d=29.999", False),
        "30 s": ("sine=r=48000:d=30", True),
        "180 s": ("sine=r=48000:d=180", True),
        "180.001 s": ("sine=r=48000:d=180.001", False),
        "silêncio": ("anullsrc=r=48000:cl=mono:d=30", False),
        "tom baixo": ("sine=r=48000:d=30,volume=-68dB", True),
        "tom no menor nível não nulo": ("sine=r=48000:d=30,volume=-72dB", True),
        "pausa longa": ("sine=r=48000:d=0.2,adelay=29800", True),
        "ruído": ("anoisesrc=d=30:r=48000:amplitude=0.001:seed=42", True),
        "tom com ruído": ("sine=r=48000:d=30[t];anoisesrc=d=30:r=48000:amplitude=0.1:seed=42[r];[t][r]amix", True),
    }
    resumo = {}
    with TemporaryDirectory() as pasta:
        for indice, (nome, (sinal, aceitar)) in enumerate(casos.items()):
            caminhos = [Path(pasta) / f"{indice}.{extensao}" for extensao in ("wav", "ogg")]
            _executar(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    sinal,
                    caminhos[0],
                    "-c:a",
                    "libopus",
                    caminhos[1],
                ]
            )
            resumo[nome] = _resumo(caminhos, aceitar)
        corrompido = Path(pasta) / "corrompido.ogg"
        corrompido.write_bytes(b"arquivo corrompido")
        resumo["corrompido"] = _resumo([corrompido], False)
    return resumo


def main() -> int:
    parser = argparse.ArgumentParser(description="Mede duração, pico, tempo e recusas por grupo sem exibir nomes.")
    comandos = parser.add_subparsers(dest="modo", required=True)
    comandos.add_parser("sinteticos", help="Gera e mede sinais temporários em WAV e Ogg/Opus.")
    amostras = comandos.add_parser("amostras", help="Mede um grupo de gravações locais autorizadas.")
    amostras.add_argument(
        "pasta", type=Path, help="Pasta contendo apenas arquivos de áudio com o mesmo resultado esperado."
    )
    amostras.add_argument("esperado", choices=["aceitar", "recusar"], help="Resultado esperado para todo o grupo.")
    argumentos = parser.parse_args()
    try:
        if argumentos.modo == "sinteticos":
            resumo = _sinteticos()
        else:
            arquivos = [arquivo for arquivo in argumentos.pasta.iterdir() if arquivo.is_file()]
            if not arquivos:
                parser.error("A pasta não contém arquivos.")
            resumo = _resumo(arquivos, argumentos.esperado == "aceitar")
    except KeyboardInterrupt:
        return 130
    except (OSError, subprocess.SubprocessError, RuntimeError) as erro:
        print(f"Falha ao medir o grupo ({type(erro).__name__}). Verifique os arquivos e o FFmpeg.", file=sys.stderr)
        return 1
    print(json.dumps(resumo, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
