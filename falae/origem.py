from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network

from django.conf import settings
from django.http import HttpRequest


def _endereco(valor: str) -> IPv4Address | IPv6Address:
    endereco = ip_address(valor)
    if isinstance(endereco, IPv6Address):
        if endereco.scope_id:
            raise ValueError("IPv6 com identificador de escopo")
        endereco = endereco.ipv4_mapped or endereco
    if endereco.is_unspecified or endereco.is_multicast:
        raise ValueError("IP de origem inválido")
    return endereco


def ip_de_origem(request: HttpRequest) -> str | None:
    """Só aceita encaminhamento se o último proxy substituir X-Forwarded-For por um único IP verificado."""
    meta = request.META
    try:
        redes = [ip_network(rede) for rede in settings.FALAE_PROXIES_CONFIAVEIS]
        remoto = _endereco(meta.get("REMOTE_ADDR", ""))
        if any(remoto in rede for rede in redes):
            origem = _endereco(meta.get("HTTP_X_FORWARDED_FOR", ""))
            if any(origem in rede for rede in redes):
                return None
        elif any(
            chave in meta
            for chave in ("HTTP_X_FORWARDED_FOR", "HTTP_CF_CONNECTING_IP", "HTTP_FORWARDED", "HTTP_X_REAL_IP")
        ):
            return None
        else:
            origem = remoto
    except ValueError:
        return None
    return str(origem)
