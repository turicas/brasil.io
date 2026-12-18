import base64
import hmac
import io
import re
import secrets
from datetime import timedelta

import qrcode
from cryptography.fernet import InvalidToken
from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods
from qrcode.image.svg import SvgPathImage

from falae import lembrete, robo
from falae.acesso import convidado
from falae.lembrete.fuso import fusos_disponiveis
from falae.models import ConversaTelegram, Participante, SolicitacaoVinculo, VinculoTelegram
from falae.models.conversa import Tipo
from falae.models.lembrete import BRASILIA

from . import texto
from .protecao import calcular_hmac, cifrar, decifrar
from .resposta import saida
from .tarefa import enfileirar


def abertas(pessoa: Participante):
    return SolicitacaoVinculo.objects.filter(participante=pessoa, invalidada_em=None, concluida_em=None)


@sensitive_variables()
def gerar(pessoa: Participante):
    agora = timezone.now()
    abertas(pessoa).update(invalidada_em=agora, token_cifrado="", hmac_codigo="")
    chave = secrets.token_urlsafe(32)
    SolicitacaoVinculo.objects.create(
        participante=pessoa,
        criada_em=agora,
        expira_em=agora + timedelta(minutes=10),
        hmac_token=calcular_hmac("start", chave),
        token_cifrado=cifrar(chave),
    )


@sensitive_variables()
def confirmar(pessoa: Participante, senha: str, fuso: str) -> str:
    pedido = abertas(pessoa).select_for_update().first()
    if not pedido or not pedido.vigente():
        return "Seu link venceu. Gere outro para começar de novo."
    if not pedido.usada_em or not pedido.hmac_codigo:
        return "Abra o link e aguarde o código do robô."
    confere = hmac.compare_digest(calcular_hmac(str(pedido.pk), senha), pedido.hmac_codigo)
    if not confere or not re.fullmatch("[0-9]{6}", senha):
        pedido.tentativas_incorretas += 1
        if pedido.tentativas_incorretas >= 5:
            pedido.invalidada_em = timezone.now()
            pedido.hmac_codigo = ""
        pedido.save()
        return (
            "Código incorreto. Confira a mensagem do robô."
            if pedido.tentativas_incorretas < 5
            else "Cinco tentativas sem sucesso. Gere outro link."
        )
    conversa = ConversaTelegram.objects.select_for_update().get(id_usuario_telegram=pedido.id_usuario_telegram)
    if conversa.bloqueado or VinculoTelegram.objects.filter(id_usuario_telegram=pedido.id_usuario_telegram).exists():
        return "Não é possível vincular essa conta do Telegram."
    if not pedido.vigente():
        return "Seu link venceu. Gere outro para começar de novo."
    agora = timezone.now()
    vinculo = VinculoTelegram.objects.create(
        participante=pessoa,
        id_usuario_telegram=pedido.id_usuario_telegram,
        id_conversa_telegram=pedido.id_conversa_telegram,
        criado_em=agora,
    )
    pedido.concluida_em = agora
    pedido.hmac_codigo = ""
    pedido.save()
    lembrete.ativar(vinculo, fuso)
    evento = saida(conversa, Tipo.BOAS_VINDAS, texto.instrucoes(), f"boas-vindas:{vinculo.pk}")
    transaction.on_commit(lambda: enfileirar(evento.pk), robust=True)
    return ""


@transaction.atomic
@sensitive_variables()
def alterar(usuario, acao: str, senha: str, fuso: str) -> str:
    pessoa = Participante.objects.select_for_update().filter(usuario=usuario).first()
    if not pessoa or not pessoa.pode_contribuir() or VinculoTelegram.objects.filter(participante=pessoa).exists():
        return "indisponivel"
    if acao == "gerar":
        gerar(pessoa)
        return ""
    if acao != "confirmar":
        return "Ação inválida."
    if fuso not in fusos_disponiveis():
        return "Escolha um fuso horário da lista."
    return confirmar(pessoa, senha, fuso)


@sensitive_variables()
def apresentar(pessoa):
    pedido = abertas(pessoa).first()
    if not pedido or not pedido.vigente():
        return {"expirou": bool(pedido or pessoa.solicitacaovinculo_set.exists())}
    if pedido.usada_em:
        return {"pedido": pedido}
    try:
        chave = decifrar(pedido.token_cifrado)
    except InvalidToken:
        return {"expirou": True}
    link = f"https://t.me/{settings.FALAE_TELEGRAM_BOT_USERNAME}?start={chave}"
    imagem = io.BytesIO()
    qrcode.make(link, image_factory=SvgPathImage).save(imagem)
    return {
        "pedido": pedido,
        "comando": f"/start {chave}",
        "link": link,
        "qr": base64.b64encode(imagem.getvalue()).decode(),
    }


@never_cache
@convidado
@sensitive_post_parameters("codigo")
@sensitive_variables()
@require_http_methods(["GET", "POST"])
def telegram(request):
    pessoa = Participante.objects.filter(usuario=request.user).first()
    if not pessoa or not pessoa.pode_contribuir() or VinculoTelegram.objects.filter(participante=pessoa).exists():
        return redirect("falae:inicio")
    if not robo.configurado():
        messages.error(request, "O robô ainda não está configurado.")
        return redirect("falae:inicio")
    erro = ""
    fuso = request.POST.get("fuso_horario", BRASILIA)
    if request.method == "POST":
        acao = request.POST.get("acao")
        erro = alterar(request.user, acao, request.POST.get("codigo", "").strip(), fuso)
        if erro == "indisponivel":
            return redirect("falae:inicio")
        if not erro:
            if acao == "confirmar":
                messages.success(request, "Telegram vinculado. Já pode enviar sua primeira gravação!")
                return redirect("falae:painel")
            return redirect("falae:telegram")
    fusos = fusos_disponiveis()
    resposta = render(
        request,
        "falae/telegram.html",
        {
            "nome_robo": settings.FALAE_TELEGRAM_BOT_USERNAME,
            "erro": erro,
            "fuso_horario": fuso if fuso in fusos else BRASILIA,
            "fusos": fusos,
            **apresentar(pessoa),
        },
    )
    resposta["Referrer-Policy"] = "same-origin"
    return resposta
