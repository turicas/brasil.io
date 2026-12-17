import pytest
from django.core.management import call_command
from django.db import connection
from django.db.migrations.loader import MigrationLoader


@pytest.mark.django_db(transaction=True)
def test_carga_preserva_edicoes_e_desativacoes(django_db_use_migrations):
    if not django_db_use_migrations:
        pytest.skip("A carga exige as migrações do Falaê.")
    loader = MigrationLoader(connection)
    migracoes = [migracao for (app, _), migracao in loader.graph.nodes.items() if app == "falae"]
    operacoes = [
        operacao
        for migration in migracoes
        for operacao in migration.operations
        if getattr(getattr(operacao, "code", None), "__name__", None) == "carregar_perguntas"
    ]
    [carga] = operacoes
    apps = loader.project_state().apps
    pergunta = apps.get_model("falae", "Pergunta")
    pergunta.objects.all().delete()
    with connection.schema_editor() as editor:
        carga.code(apps, editor)
    assert pergunta.objects.filter(ativa=True).count() == 80
    assert set(pergunta.objects.values_list("numero_catalogo_inicial", flat=True)) == set(range(1, 81))
    pergunta_60 = pergunta.objects.get(numero_catalogo_inicial=60)
    assert (
        pergunta_60.texto
        == "Pensa numa coisa que você faz todo dia sem perceber. Como seria passar um dia sem fazer isso?"
    )
    assert pergunta.objects.get(numero_catalogo_inicial=61).texto.startswith("Você costuma fazer backups")
    assert pergunta.objects.get(numero_catalogo_inicial=80).texto.endswith("viver sem dinheiro em espécie? Por quê?")
    pergunta.objects.filter(numero_catalogo_inicial__gt=60).delete()
    pergunta.objects.filter(pk=pergunta_60.pk).update(ativa=False)
    original = pergunta.objects.get(numero_catalogo_inicial=1)
    assert original.texto == "Qual foi a última coisa que você aprendeu e ficou com vontade de contar pra alguém?"
    pergunta.objects.filter(pk=original.pk).update(texto="O que você aprendeu ontem?", ativa=False)
    with connection.schema_editor() as editor:
        carga.code(apps, editor)
    call_command("migrate", interactive=False, verbosity=0)
    assert pergunta.objects.count() == 80
    assert pergunta.objects.filter(numero_catalogo_inicial__gt=60, ativa=True).count() == 20
    pergunta_60.refresh_from_db()
    assert not pergunta_60.ativa
    original.refresh_from_db()
    assert not original.ativa and original.texto == "O que você aprendeu ontem?"
