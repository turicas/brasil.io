from django import template

from falae.acesso import convite_da_requisicao

register = template.Library()


@register.simple_tag(takes_context=True)
def convite_falae(context) -> bool:
    request = context.get("request")
    return bool(request and convite_da_requisicao(request))


MENU = {
    "painel": "Meu painel",
    "geral": "Painel geral",
    "perfil": "Perfil de fala",
    "lembretes": "Lembretes",
    "participacao": "Como participar",
}
TITULOS = {
    **MENU,
    "telegram": "Vincular Telegram",
    "privacidade": "Privacidade do robô",
    "excluir": "Excluir gravação",
    "excluir_todos": "Excluir gravações",
}


@register.inclusion_tag("falae/_navegacao.html")
def navegacao_falae(request, convidado):
    pagina = request.resolver_match.url_name
    participante = getattr(request.user, "participante_falae", None) if convidado else None
    vinculado = bool(getattr(participante, "vinculo", None))
    return {
        "pagina": pagina,
        "titulo": "Apresentação" if pagina == "inicio" and vinculado else TITULOS.get(pagina),
        "links": MENU.items() if vinculado else (),
    }
