from functools import wraps

from django.contrib.auth import get_user_model
from django.http import HttpRequest
from django.shortcuts import redirect
from django.views.decorators.cache import never_cache

from core.middlewares import disable_non_logged_user_cache

GRUPO = "Falaê"


def esta_convidado(usuario) -> bool:
    if not usuario or not usuario.is_authenticated or not usuario.is_active:
        return False
    return get_user_model().objects.filter(pk=usuario.pk, is_active=True, groups__name=GRUPO).exists()


def convite_da_requisicao(request: HttpRequest) -> bool:
    if not hasattr(request, "_convite_falae"):
        request._convite_falae = esta_convidado(getattr(request, "user", None))
    return request._convite_falae


def privada(view):
    return disable_non_logged_user_cache(never_cache(view))


def convidado(view):
    @privada
    @wraps(view)
    def verificar(request, *args, **kwargs):
        if not convite_da_requisicao(request):
            return redirect("falae:inicio")
        return view(request, *args, **kwargs)

    return verificar


def vinculado(view):
    """A consulta continua disponível durante pausa ou renovação do aceite."""

    @convidado
    @wraps(view)
    def verificar(request, *args, **kwargs):
        participante = getattr(request.user, "participante_falae", None)
        if not getattr(participante, "vinculo", None):
            return redirect("falae:inicio")
        return view(request, *args, **kwargs)

    return verificar
