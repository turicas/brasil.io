"""Coordena o expurgo e as entregas sem criar uma conversa para cada autor de grupo.

As chaves positivas identificam usuários do Telegram. As negativas estão reservadas
às transferências de áudio. O PostgreSQL libera as travas ao concluir a transação.
"""

from django.db import OperationalError, connection


def reservar_entrega(telegram: int) -> None:
    """Em disputa, o remetente ou o executor precisa repetir a entrega após a transação."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock_shared(%s::bigint)", [telegram])
        if not cursor.fetchone()[0]:
            raise OperationalError("Exclusão em andamento para o remetente.")


def reservar_expurgo(telegram: int) -> bool:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(%s::bigint)", [telegram])
        return cursor.fetchone()[0]
