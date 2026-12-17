import re
from contextlib import closing

from django.http import HttpResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from falae.acesso import vinculado
from falae.audio import armazenamento
from falae.models import Audio


def _intervalo(valor: str, tamanho: int) -> tuple[int, int] | None:
    partes = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", valor, re.I)
    if not partes:
        return None
    primeiro, ultimo = partes.groups()
    if primeiro:
        inicio = int(primeiro)
        fim = min(int(ultimo), tamanho - 1) if ultimo else tamanho - 1
    elif ultimo:
        inicio = max(0, tamanho - int(ultimo))
        fim = tamanho - 1
    else:
        return None
    if inicio <= fim:
        return inicio, fim
    return None


class Fluxo:
    """Fecha a conexão inclusive quando o navegador cancela antes de ler o primeiro bloco."""

    def __init__(self, corpo):
        self.corpo = corpo

    def __iter__(self):
        with closing(self.corpo):
            while bloco := self.corpo.read(65536):
                yield bloco

    def close(self):
        self.corpo.close()


def reproduzir(request, gravacoes, pk):
    gravacao = get_object_or_404(gravacoes.disponiveis(), pk=pk)
    tamanho = gravacao.tamanho_bytes
    cabecalhos = {"Accept-Ranges": "bytes", "X-Content-Type-Options": "nosniff"}
    intervalo = None
    if request.method == "GET" and "Range" in request.headers:
        limites = _intervalo(request.headers["Range"], tamanho)
        if not limites:
            cabecalhos["Content-Range"] = f"bytes */{tamanho}"
            return HttpResponse(status=416, headers=cabecalhos)
        inicio, fim = limites
        intervalo = f"bytes={inicio}-{fim}"
        cabecalhos["Content-Range"] = f"bytes {inicio}-{fim}/{tamanho}"
        tamanho = fim - inicio + 1
    cabecalhos.update(
        {"Content-Type": gravacao.tipo_midia, "Content-Length": str(tamanho), "Content-Disposition": "inline"}
    )
    if request.method == "HEAD":
        return HttpResponse(headers=cabecalhos)
    try:
        corpo = armazenamento.abrir(gravacao.chave_arquivo, intervalo)["Body"]
    except Exception:
        return HttpResponse("Não foi possível ouvir a gravação. Tente de novo mais tarde.", status=503)
    return StreamingHttpResponse(Fluxo(corpo), status=206 if intervalo else 200, headers=cabecalhos)


@never_cache
@require_safe
@vinculado
def ouvir(request, pk):
    return reproduzir(request, Audio.objects.filter(participante__usuario=request.user), pk)
