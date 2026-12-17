from functools import cache
from zoneinfo import available_timezones

from django.db import connection

FUSOS = available_timezones() - {"Factory", "localtime"}


@cache
def fusos_disponiveis() -> tuple[str, ...]:
    """Consulta o catálogo só no primeiro uso em cada processo, nunca ao importar a aplicação."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT name FROM pg_timezone_names")
        return tuple(sorted(nome for (nome,) in cursor if nome in FUSOS))
