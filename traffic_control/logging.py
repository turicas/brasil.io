from ipaddress import ip_address

from django.conf import settings
from django.urls import is_valid_path

from traffic_control.blocked_list import blocked_requests


def sensivel(texto: str) -> bool:
    return settings.TRAFFIC_CONTROL_SENSITIVE(texto)


def rota_privada(request) -> bool:
    # O bloqueio por agente pode ocorrer antes de o Django preencher resolver_match.
    match = request.resolver_match or is_valid_path(request.path_info, getattr(request, "urlconf", None))
    return bool(match and match.view_name in settings.TRAFFIC_CONTROL_PRIVATE_VIEWS)


def _ip(valor: str) -> str:
    try:
        return str(ip_address(valor.split(",")[0].strip().split("%")[0]))
    except ValueError:
        return ""


def format_request(request, response_status_code):
    caminho = settings.TRAFFIC_CONTROL_SAFE_PATH(request.path)
    if rota_privada(request) or sensivel(request.path):
        headers = []
        for nome in ("CF-Connecting-IP", "X-Forwarded-For"):
            endereco = _ip(request.headers.get(nome, ""))
            if endereco:
                headers.append((nome, endereco))
        return {
            "path": caminho,
            "headers": headers,
            "query_string": [],
            "response_status_code": response_status_code,
            "user_id": None,
            "http": {"remote-addr": _ip(request.META.get("REMOTE_ADDR", ""))},
        }

    user = getattr(request, "user", None)

    request_data = {
        "query_string": [
            (key, value) for key, value in request.GET.items() if not sensivel(key) and not sensivel(value)
        ],
        "path": caminho,
        "headers": [
            (key, value) for key, value in request.headers.items() if not sensivel(key) and not sensivel(str(value))
        ],
        "response_status_code": response_status_code,
        "user_id": getattr(user, "id", None),
        "http": {
            key: value
            for key, value in request.META.items()
            if key.lower().startswith("http_") and not sensivel(key) and not sensivel(str(value))
        },
    }
    request_data["http"]["remote-addr"] = request.META.get("REMOTE_ADDR", "").strip()
    return request_data


def log_blocked_request(request, response_status_code, extra: dict | None = None):
    """
    Enfileira um request bloqueado para persistência posterior em `BlockedRequest`.

    Reentregas automáticas em rotas privadas não devem penalizar o IP de saída.
    """
    if rota_privada(request):
        return
    request_data = format_request(request, response_status_code)
    if extra and not sensivel(request.path) and not sensivel(str(extra)):
        request_data.update(extra)
    blocked_requests.lpush(request_data)
