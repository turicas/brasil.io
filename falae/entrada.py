from ipaddress import IPv6Address, ip_address

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from falae import robo
from falae.acesso import convidado, convite_da_requisicao, esta_convidado, privada
from falae.combinados import blocos
from falae.formulario import Confirmacao, Maioridade, PerfilDeFala
from falae.models import Aceite, CondicoesParticipacao, Participante, Perfil, Piloto
from traffic_control.util import get_ip


def _ip_do_aceite(request) -> str | None:
    try:
        endereco = ip_address(get_ip(request).strip())
    except ValueError:
        return None
    if isinstance(endereco, IPv6Address):
        if endereco.scope_id:
            return None
        endereco = endereco.ipv4_mapped or endereco
    if endereco.is_unspecified or endereco.is_multicast:
        return None
    return str(endereco)


def _piloto_aberto() -> bool:
    return Piloto.objects.select_for_update().filter(pk=1, pausado=False).exists()


@privada
@require_http_methods(["GET", "POST"])
def inicio(request):
    usuario = request.user
    participante = getattr(usuario, "participante_falae", None) if usuario.is_active else None
    if not convite_da_requisicao(request):
        return render(request, "falae/inicio.html", {"participou": participante is not None})
    if getattr(participante, "vinculo", None):
        return render(request, "falae/inicio.html")
    etapa = "maioridade"
    form = None
    if Piloto.atual().pausado:
        etapa = "pausa"
    elif participante is None:
        form = Maioridade(request.POST if request.method == "POST" else None)
        if form.is_valid():
            with transaction.atomic():
                conta = get_user_model().objects.select_for_update().get(pk=usuario.pk)
                if not esta_convidado(conta) or not _piloto_aberto():
                    return redirect("falae:inicio")
                Participante.objects.get_or_create(usuario=usuario, defaults={"maioridade_em": timezone.now()})
            return redirect("falae:participacao")
    elif not participante.aceite_valido():
        etapa = "aceite"
    elif not participante.perfis.exists():
        etapa = "perfil"
    else:
        etapa = "telegram"
    nome_robo = settings.FALAE_TELEGRAM_BOT_USERNAME if robo.configurado() else ""
    return render(request, "falae/inicio.html", {"form": form, "etapa": etapa, "robo": nome_robo})


def _confirmacao(request, condicoes: CondicoesParticipacao) -> Confirmacao:
    inicial = Confirmacao(initial={"condicoes": condicoes.pk})
    if request.method != "POST":
        return inicial
    if request.POST.get("condicoes") != str(condicoes.pk):
        messages.warning(request, "Os combinados mudaram. Leia a nova versão e confirme de novo.")
        return inicial
    return Confirmacao(request.POST)


@convidado
@require_http_methods(["GET", "POST"])
def participacao(request):
    participante = getattr(request.user, "participante_falae", None)
    with transaction.atomic():
        if request.method == "POST":
            pausado = not _piloto_aberto()
            if participante:
                participante = Participante.objects.select_for_update().filter(pk=participante.pk).first()
                if not participante or not esta_convidado(request.user):
                    return redirect("falae:inicio")
        else:
            pausado = Piloto.atual().pausado
        condicoes = CondicoesParticipacao.vigente()
        aceitou = participante and participante.aceite_valido()
        pode_aceitar = participante and not aceitou and not pausado and condicoes
        form = _confirmacao(request, condicoes) if pode_aceitar else None
        if form and form.is_valid():
            ip = _ip_do_aceite(request)
            if ip:
                Aceite.objects.get_or_create(participante=participante, condicoes=condicoes, defaults={"ip_origem": ip})
                messages.success(request, "Aceite registrado.")
                if getattr(participante, "vinculo", None):
                    return redirect("falae:painel")
                return redirect("falae:inicio" if participante.perfis.exists() else "falae:perfil")
            form.add_error(
                None,
                "Não foi possível verificar o IP de origem. O aceite não foi registrado. "
                "Tente de novo ou escreva para contato@brasil.io.",
            )
    contexto = {
        "blocos": blocos(condicoes.texto) if condicoes else [],
        "condicoes": condicoes,
        "form": form,
        "pausado": pausado,
        "aceitou": aceitou,
    }
    return render(request, "falae/participacao.html", contexto)


@privada
@require_safe
def privacidade(request):
    return render(request, "falae/privacidade.html")


@convidado
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def perfil(request):
    participante = getattr(request.user, "participante_falae", None)
    if not participante or not participante.aceite_valido():
        return redirect("falae:inicio")
    atual = participante.perfis.first()
    if not atual and Piloto.atual().pausado:
        return redirect("falae:inicio")
    inicial = {campo: getattr(atual, campo) for campo in Perfil.CAMPOS} if atual else {}
    form = PerfilDeFala(request.POST if request.method == "POST" else None, initial=inicial)
    if form.is_valid():
        try:
            versao, mudou = participante.registrar_perfil(request=request, **form.cleaned_data)
        except PermissionDenied:
            return redirect("falae:inicio")
        messages.success(request, "Perfil salvo." if mudou else "Seu perfil já estava atualizado.")
        if getattr(participante, "vinculo", None):
            return redirect("falae:painel")
        return redirect("falae:telegram" if mudou and versao.versao == 1 else "falae:inicio")
    return render(request, "falae/perfil.html", {"form": form, "edicao": bool(atual)})
