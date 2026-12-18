import hashlib
from contextlib import nullcontext

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from falae.acesso import convite_da_requisicao, privada
from falae.models import Participante

from .exclusao import solicitar


def _voltar(request):
    pagina = request.GET.get("pagina", "")
    if not convite_da_requisicao(request):
        return reverse("falae:inicio")
    inicio = reverse("falae:painel")
    if pagina.isascii() and pagina.isdecimal() and 0 < len(pagina) <= 9:
        return f"{inicio}?pagina={int(pagina)}"
    return inicio


def _resumo(gravacoes):
    hash_selecao = hashlib.sha256()
    total = quantidade = 0
    for codigo, duracao_ms in gravacoes.order_by("pk").values_list("pk", "duracao_ms").iterator():
        hash_selecao.update(f"{codigo}:{duracao_ms};".encode())
        quantidade += 1
        total += duracao_ms
    return {"selecao": hash_selecao.hexdigest(), "total": total, "quantidade": quantidade}


@privada
@require_http_methods(["GET", "POST"])
def excluir(request, pk=None):
    if not request.user.is_authenticated or not request.user.is_active:
        return redirect("falae:inicio")
    confirmar = request.method == "POST"
    contexto = {"voltar": _voltar(request), "gravacao": None, "erro": ""}
    with transaction.atomic() if confirmar else nullcontext():
        titulares = Participante.objects.select_for_update() if confirmar else Participante.objects.all()
        participante = get_object_or_404(titulares, usuario=request.user)
        gravacoes = participante.audios.armazenadas()
        if pk is not None:
            contexto["gravacao"] = get_object_or_404(gravacoes, pk=pk)
        else:
            contexto.update(_resumo(gravacoes))
            if confirmar and request.POST.get("selecao") != contexto["selecao"]:
                contexto["erro"] = "A lista de gravações mudou. Confira os novos valores antes de confirmar."
            elif confirmar and request.POST.get("confirmacao") != "EXCLUIR":
                contexto["erro"] = "Digite EXCLUIR em letras maiúsculas para confirmar."
        if confirmar and not contexto["erro"]:
            if not solicitar(participante, pk):
                raise Http404
            messages.success(request, "Acesso removido e totais atualizados. A exclusão dos arquivos está pendente.")
            return redirect(contexto["voltar"])
    return render(request, "falae/excluir_audio.html", contexto)
