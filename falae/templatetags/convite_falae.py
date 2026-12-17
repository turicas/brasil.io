from django import template

from falae.acesso import convite_da_requisicao

register = template.Library()


@register.simple_tag(takes_context=True)
def convite_falae(context) -> bool:
    request = context.get("request")
    return bool(request and convite_da_requisicao(request))
