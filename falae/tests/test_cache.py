import pytest
from cachalot.settings import cachalot_settings
from django.apps import apps
from django.contrib.auth.models import Group, User
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.test import override_settings
from django.urls import reverse
from model_bakery import baker

from falae.acesso import esta_convidado
from falae.models import EventoTelegram
from falae.tests.apoio import convidar
from falae.tests.test_conversa import redis_isolado  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def cache_ativo(redis_isolado, django_assert_num_queries):  # noqa: F811
    socket = redis_isolado.connection_pool.connection_kwargs["path"]
    caches = {
        "default": {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": f"unix://{socket}",
            "OPTIONS": {"SOCKET_TIMEOUT": 2, "SOCKET_CONNECT_TIMEOUT": 2},
        }
    }
    try:
        with override_settings(CACHES=caches, CACHALOT_ENABLED=True):
            cachalot_settings.reload()
            with django_assert_num_queries(1):
                Group.objects.count()
                Group.objects.count()
            assert redis_isolado.dbsize() > 0
            yield redis_isolado
    finally:
        cachalot_settings.reload()


def test_registros_do_falae_ficam_fora_do_redis(cache_ativo, django_assert_num_queries):
    chaves_antes = set(cache_ativo.scan_iter())
    evento = baker.make(
        EventoTelegram, dados={"texto": "mensagem privada"}, conteudo_temporario_cifrado="codigo-temporario"
    )
    with django_assert_num_queries(2):
        for _ in range(2):
            assert EventoTelegram.objects.get(pk=evento.pk).dados == evento.dados
    assert set(cache_ativo.scan_iter()) == chaves_antes


def test_cache_do_auth_continua_ativo_apos_erro_no_convite(cache_ativo, django_assert_num_queries):
    with pytest.raises(ValueError):
        esta_convidado(User(pk="invalido"))
    with django_assert_num_queries(0):
        Group.objects.count()


def test_tabelas_do_falae_e_historico_de_migracoes_ficam_fora_do_cache(cache_ativo, django_assert_num_queries):
    for modelo in (*apps.get_app_config("falae").get_models(), MigrationRecorder.Migration):
        with django_assert_num_queries(2):
            modelo.objects.count()
            modelo.objects.count()


def test_perde_acesso_mesmo_sem_invalidacao_do_cache(cache_ativo, client):
    usuario = baker.make(User)
    convidar(usuario)
    client.force_login(usuario)
    client.defaults["HTTP_USER_AGENT"] = "Navegador"
    caminho = reverse("falae:participacao")
    assert client.get(caminho).status_code == 200

    # Simula uma remoção feita fora do Django, sem invalidar o Redis.
    with connection.connection.cursor() as cursor:
        cursor.execute("DELETE FROM auth_user_groups WHERE user_id = %s", [usuario.pk])
    resposta = client.get(caminho)
    assert resposta.status_code == 302
    assert resposta.url == reverse("falae:inicio")
    convidar(usuario)
    assert client.get(caminho).status_code == 200


@pytest.mark.parametrize("habilitado", [True, False])
def test_convite_muda_sem_invalidar_cache(cache_ativo, habilitado, django_assert_num_queries):
    usuario = baker.make(User)
    grupo, _ = Group.objects.get_or_create(name="Falaê")
    with override_settings(CACHALOT_ENABLED=habilitado):
        cachalot_settings.reload()
        with django_assert_num_queries(1 if habilitado else 2):
            for _ in range(2):
                assert User.objects.get(pk=usuario.pk) == usuario

        def verificar(esperado):
            assert esta_convidado(usuario) is esperado
            assert usuario.groups.filter(pk=grupo.pk).exists() is esperado

        verificar(False)
        with connection.connection.cursor() as cursor:
            cursor.execute("INSERT INTO auth_user_groups (user_id, group_id) VALUES (%s, %s)", [usuario.pk, grupo.pk])
            verificar(True)
            cursor.execute("DELETE FROM auth_user_groups WHERE user_id = %s", [usuario.pk])
            verificar(False)
