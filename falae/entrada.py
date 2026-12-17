from django.shortcuts import render
from django.views.decorators.http import require_safe

from falae.acesso import convite_da_requisicao, privada


@privada
@require_safe
def inicio(request):
    if not convite_da_requisicao(request):
        return render(request, "falae/restrito.html")
    return render(request, "falae/inicio.html")
