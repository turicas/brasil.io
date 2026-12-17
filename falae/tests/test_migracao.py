import pytest
from django.apps import apps
from django.db import connection


@pytest.mark.django_db
def test_campos_fixos_em_ordem_decrescente_antes_dos_variaveis():
    with connection.cursor() as cursor:
        for modelo in apps.get_app_config("falae").get_models():
            tabela = modelo._meta.db_table
            cursor.execute(
                """SELECT attlen FROM pg_attribute WHERE attrelid = %s::regclass
                              AND attnum > 0 AND NOT attisdropped ORDER BY attnum""",
                [tabela],
            )
            tamanhos = [tamanho for tamanho, in cursor.fetchall()]
            assert tamanhos == sorted(tamanhos, reverse=True), tabela


def test_rotulos_e_ajuda_dos_modelos_do_piloto():
    for modelo in apps.get_app_config("falae").get_models():
        meta = modelo._meta
        assert meta.ordering, meta.label
        for rotulo in (meta.verbose_name, meta.verbose_name_plural):
            assert rotulo[0].isupper(), (meta.label, rotulo)
        for campo in meta.local_fields:
            assert campo.verbose_name[0].isupper(), (meta.label, campo.name)
            if not campo.auto_created and campo.name != "id":
                assert campo.help_text and campo.help_text[0].isupper(), (meta.label, campo.name)
