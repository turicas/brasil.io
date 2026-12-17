import sys
from contextlib import contextmanager

from django.db import Error, connection


@contextmanager
def transferencia(evento_id: int):
    """Impede PUT e expurgo simultâneos, sem manter uma transação durante o I/O."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s::bigint)", [-evento_id])
        (adquirido,) = cursor.fetchone()
        try:
            yield adquirido
        finally:
            if adquirido:
                erro_original = sys.exception()
                try:
                    cursor.execute("SELECT pg_advisory_unlock(%s::bigint)", [-evento_id])
                except Error:
                    # O fim da sessão libera a trava. Não mascarar o erro da transferência.
                    connection.close()
                    if erro_original is None:
                        raise
