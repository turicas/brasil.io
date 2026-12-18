from contextlib import nullcontext

import pytest
from cachalot.api import cachalot_disabled
from django.contrib.auth.models import Group, Permission, User
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from lxml.html import fromstring
from model_bakery import baker

from falae import robo
from falae.acesso import esta_convidado
from falae.models import Participante, Piloto, PreferenciaLembrete, VinculoTelegram
from falae.tests.apoio import abrir_piloto, convidar, participante_ativo

pytestmark = pytest.mark.django_db
AVISO = "Você não está na lista de convidados do Falaê."


@pytest.fixture(autouse=True)
def navegador(client):
    client.defaults["HTTP_USER_AGENT"] = "Navegador"


@pytest.mark.parametrize("caminho", ["/falae", "/falae/"])
def test_visitante(client, caminho):
    pilotos_antes = Piloto.objects.count()
    with CaptureQueriesContext(connection) as consultas:
        resposta = client.get(caminho)
    assert resposta.status_code == 200
    pagina = resposta.content.decode()
    assert AVISO not in pagina and "Já recebeu um convite?" in pagina
    assert reverse("brasilio_auth:login") + "?next=/falae/" in pagina
    assert not fromstring(pagina).xpath("//main//form") and "Como participar" not in pagina
    assert "no-store" in resposta["Cache-Control"]
    assert not any("auth_group" in item["sql"] for item in consultas)
    assert Piloto.objects.count() == pilotos_antes


def test_sem_convite_nao_acessa_rotas(client):
    abrir_piloto()
    usuario = baker.make(User, is_staff=True, is_superuser=True)
    client.force_login(usuario)
    pagina = client.get("/falae/").content.decode()
    assert AVISO in pagina and "Já recebeu" not in pagina and not fromstring(pagina).xpath("//main//form")
    assert "/falae/audios/excluir/" not in pagina
    client.post("/falae/", {"maioridade": "on"})
    for caminho in ("participacao", "perfil"):
        for metodo in (client.get, client.post):
            resposta = metodo(f"/falae/{caminho}/", {"aceito": "on"})
            assert resposta.url == "/falae/" and b"Combinados" not in resposta.content
    assert not Participante.objects.exists()
    convidar(usuario)
    usuario.is_active = False
    usuario.save()
    assert not esta_convidado(usuario)
    assert AVISO not in client.get("/falae/").content.decode()


def test_menu_publico_e_acesso_revalidado_com_cache_aquecido(client, settings):
    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
    cache.clear()
    usuario = baker.make(User)
    client.force_login(usuario)
    link = 'href="/falae/"'
    assert client.get("/colabore/").content.decode().count(link) == 2
    convidar(usuario)
    with CaptureQueriesContext(connection) as consultas:
        resposta = client.get("/falae/")
    assert sum("auth_group" in item["sql"] for item in consultas) == 1
    assert resposta.content.decode().count(link) == 2
    assert "#participar" in resposta.content.decode()
    assert client.get("/colabore/").content.decode().count(link) == 2
    usuario.groups.clear()
    assert client.get("/colabore/").content.decode().count(link) == 2
    assert AVISO in client.get("/falae/").content.decode()


def test_pausa_e_retomada(client):
    participante = participante_ativo()
    assert participante.pode_contribuir()
    piloto = Piloto.atual()
    inicio = piloto.aberto_desde
    piloto.pausado = True
    piloto.save()
    assert not participante.pode_contribuir()
    outro = baker.make(User)
    convidar(outro)
    client.force_login(outro)
    assert "pausa" in client.post("/falae/", {"maioridade": "on"}).content.decode()
    assert not Participante.objects.filter(usuario=outro).exists()
    piloto.pausado = False
    piloto.save()
    assert piloto.aberto_desde > inicio and participante.pode_contribuir()
    participante.usuario.groups.clear()
    assert not participante.pode_contribuir()
    client.force_login(participante.usuario)
    assert reverse("falae:excluir_todos") in client.get("/falae/").content.decode()


def dados_usuario(usuario):
    return {"username": usuario.username, "is_active": "on", "date_joined_0": "2020-01-01", "date_joined_1": "12:00:00"}


@pytest.fixture
def equipe_admin(client):
    equipe = baker.make(User, is_staff=True)
    equipe.user_permissions.add(*Permission.objects.filter(content_type__app_label="auth"))
    client.force_login(equipe)


@pytest.mark.parametrize("conta", ["convidado", "participante_sem_convite", "superusuario"])
def test_equipe_nao_redefine_senha_de_conta_protegida(client, conta):
    equipe = baker.make(User, is_staff=True)
    equipe.user_permissions.add(Permission.objects.get(content_type__app_label="auth", codename="change_user"))
    client.force_login(equipe)
    usuario = baker.make(User, is_superuser=conta == "superusuario")
    if conta == "convidado":
        convidar(usuario)
    elif conta == "participante_sem_convite":
        participante_ativo(usuario)
        usuario.groups.clear()
    senha_anterior = usuario.password
    url = reverse("admin:auth_user_password_change", args=[usuario.pk])
    dados = {"password1": "Caju-azul-351!", "password2": "Caju-azul-351!"}
    assert client.post(url, dados).status_code == 403
    assert client.get(url).status_code == 403
    usuario.refresh_from_db()
    assert usuario.password == senha_anterior
    assert client.post(reverse("admin:auth_user_change", args=[usuario.pk]), dados_usuario(usuario)).status_code == 403
    client.force_login(baker.make(User, is_staff=True, is_superuser=True))
    assert client.post(url, dados).status_code == 302
    usuario.refresh_from_db()
    assert usuario.check_password(dados["password1"])


def test_equipe_nao_exclui_participante_sem_convite(client, equipe_admin):
    usuario = participante_ativo().usuario
    usuario.groups.clear()
    assert client.post(reverse("admin:auth_user_delete", args=[usuario.pk]), {"post": "yes"}).status_code == 403
    resposta = client.post(
        reverse("admin:auth_user_changelist"), {"action": "delete_selected", "_selected_action": [usuario.pk]}
    )
    assert User._meta.verbose_name in resposta.context["perms_lacking"]


@pytest.mark.parametrize("modelo", [User, Group])
def test_admin_exclusao_em_massa_e_listagem_sem_consultas_por_item(client, equipe_admin, modelo, settings):
    url = reverse(f"admin:auth_{modelo._meta.model_name}_changelist")
    comum = baker.make(modelo)
    convidado = baker.make(User)
    convidar(convidado)
    protegido = convidado if modelo == User else convidado.groups.get()
    dados = {"action": "delete_selected", "_selected_action": [protegido.pk, comum.pk]}
    assert client.post(url, {**dados, "post": "yes"}).status_code == 403
    assert modelo.objects.filter(pk__in=dados["_selected_action"]).count() == 2

    def consultas():
        with CaptureQueriesContext(connection) as listagem:
            assert client.get(url).status_code == 200
        with CaptureQueriesContext(connection) as exclusao:
            assert client.post(url, dados).status_code == 200
        return len(listagem), len(exclusao)

    # Medir consultas por item sem comparar uma leitura em cache com outra após a invalidação.
    with cachalot_disabled() if settings.CACHALOT_ENABLED else nullcontext():
        consultas()
        poucas = consultas()
        dados["_selected_action"].extend(objeto.pk for objeto in baker.make(modelo, _quantity=4))
        muitas = consultas()
    assert muitas == poucas
    dados.update(_selected_action=[comum.pk], post="yes")
    assert client.post(url, dados).status_code == 302
    assert not modelo.objects.filter(pk=comum.pk).exists()


def test_admin_protege_convite_e_grupo(client, equipe_admin):
    usuario = baker.make(User)
    grupo, _ = Group.objects.get_or_create(name="Falaê")
    url = reverse("admin:auth_user_change", args=[usuario.pk])
    client.post(url, {**dados_usuario(usuario), "groups": [grupo.pk], "is_superuser": "on"})
    usuario.refresh_from_db()
    assert not esta_convidado(usuario) and not usuario.is_superuser
    convidar(usuario)
    client.post(url, dados_usuario(usuario))
    assert esta_convidado(usuario)
    client.post(reverse("admin:auth_group_change", args=[grupo.pk]), {"name": "Outro"})
    client.post(reverse("admin:auth_group_delete", args=[grupo.pk]), {"post": "yes"})
    assert esta_convidado(usuario)
    client.force_login(baker.make(User, is_staff=True, is_superuser=True))
    assert client.post(url, dados_usuario(usuario)).status_code == 302
    assert not esta_convidado(usuario)
    assert client.post(url, {**dados_usuario(usuario), "groups": [grupo.pk]}).status_code == 302
    assert esta_convidado(usuario)


def test_autorizacao_de_tarefa_usa_estado_atual_da_conta():
    participante = participante_ativo()
    User.objects.filter(pk=participante.usuario_id).update(is_active=False)
    assert not participante.pode_contribuir()


def test_equipe_nao_cria_grupo_reservado(client, equipe_admin):
    Group.objects.filter(name="Falaê").delete()
    url = reverse("admin:auth_group_add")
    assert client.post(url, {"name": "Falaê"}).status_code == 200
    assert not Group.objects.filter(name="Falaê").exists()
    assert client.post(url, {"name": "Outro"}).status_code == 302
    outro = Group.objects.get(name="Outro")
    client.post(reverse("admin:auth_group_change", args=[outro.pk]), {"name": "Falaê"})
    outro.refresh_from_db()
    assert outro.name == "Outro"


@pytest.mark.parametrize("token,segredo", [("", ""), ("", "a" * 32), ("123:teste", "")])
def test_nome_padrao_nao_basta_para_configurar_robo(client, settings, token, segredo):
    settings.FALAE_TELEGRAM_BOT_USERNAME = "brasil_io_bot"
    settings.FALAE_TELEGRAM_BOT_TOKEN = token
    settings.FALAE_TELEGRAM_WEBHOOK_TOKEN = segredo
    assert not robo.configurado()
    client.force_login(participante_ativo().usuario)
    pagina = client.get("/falae/").content.decode()
    assert "@brasil_io_bot" not in pagina and "Vincular Telegram" not in pagina
    assert client.get(reverse("falae:telegram")).url == reverse("falae:inicio")


def test_pagina_da_vinculacao_exibe_nome_do_robo(client, settings):
    settings.FALAE_TELEGRAM_BOT_TOKEN = "123:teste"
    settings.FALAE_TELEGRAM_WEBHOOK_TOKEN = "a" * 32
    settings.FALAE_TELEGRAM_BOT_USERNAME = "teste_bot"
    participante = participante_ativo()
    client.force_login(participante.usuario)
    pagina = client.get("/falae/").content.decode()
    assert "Vincular Telegram" in pagina and "@teste_bot" in pagina
    assert "Como participar do Falaê" in pagina


def test_sem_acesso_apos_perder_grupo(client):
    participante = participante_ativo()
    client.force_login(participante.usuario)
    assert "Combinados do piloto" in client.get("/falae/participacao/").content.decode()
    participante.usuario.groups.clear()
    resposta = client.get("/falae/participacao/", follow=True)
    assert AVISO in resposta.content.decode() and "Combinados do piloto" not in resposta.content.decode()
    assert client.get("/falae/perfil/").url == "/falae/"


def test_admin_preserva_edicao_de_usuario_fora_do_grupo(client, equipe_admin):
    usuario = baker.make(User)
    grupo = Group.objects.create(name="Grupo comum")
    url = reverse("admin:auth_user_change", args=[usuario.pk])
    assert client.post(url, {**dados_usuario(usuario), "groups": [grupo.pk], "is_superuser": "on"}).status_code == 302
    usuario.refresh_from_db()
    assert not usuario.is_superuser and usuario.groups.get() == grupo
    url = reverse("admin:auth_user_password_change", args=[usuario.pk])
    dados = {"password1": "Caju-azul-351!", "password2": "Caju-azul-351!"}
    assert client.post(url, dados).status_code == 302
    usuario.refresh_from_db()
    assert usuario.check_password(dados["password1"])


def test_entrada_nao_desativa_csrf():
    navegador = Client(HTTP_USER_AGENT="Teste", enforce_csrf_checks=True)
    usuario = baker.make(User)
    convidar(usuario)
    abrir_piloto()
    navegador.force_login(usuario)
    for caminho in ("/falae/", "/falae/participacao/", "/falae/perfil/"):
        assert navegador.post(caminho, {"maioridade": "on"}).status_code == 403
    assert not Participante.objects.exists()


@pytest.mark.parametrize("caminho", ["/home/", "/colabore/"])
def test_menu_e_rodape_principais(client, caminho):
    html = client.get(caminho).content.decode()
    assert "Receba nossas novidades" in html and html.count('href="/falae/">Falaê</a>') == 2
    usuario = baker.make(User)
    convidar(usuario)
    client.force_login(usuario)
    html = client.get(caminho).content.decode()
    assert "Receba nossas novidades" in html and html.count(">Falaê</a>") == 2


@pytest.mark.parametrize("caminho", ["/falae/", "/falae/privacidade-do-robo/", "/falae/painel/", "/falae/lembretes/"])
def test_rodape_do_falae_preserva_as_duas_colunas_do_site(client, caminho):
    if caminho in ("/falae/painel/", "/falae/lembretes/"):
        pessoa = participante_ativo()
        baker.make(VinculoTelegram, participante=pessoa)
        PreferenciaLembrete.objects.create(participante=pessoa)
        client.force_login(pessoa.usuario)
    resposta = client.get(caminho)
    assert resposta.status_code == 200
    [rodape] = fromstring(resposta.content.decode()).xpath("//footer")
    assert rodape.xpath(".//h5/text()") == ["Receba nossas novidades", "Links"]
    assert rodape.xpath('.//form//input[@type="email"]')
    assert rodape.xpath(".//a[@href=$url]", url=reverse("core:contact"))


@pytest.mark.parametrize("acesso", ["visitante", "sem_convite", "convidado", "vinculado", "revogado"])
def test_apresentacao_publica_preserva_texto_e_links(client, acesso):
    if acesso != "visitante":
        usuario = baker.make(User, is_active=True)
        if acesso == "convidado":
            convidar(usuario)
            abrir_piloto()
        elif acesso in {"vinculado", "revogado"}:
            pessoa = participante_ativo(usuario)
            baker.make(VinculoTelegram, participante=pessoa)
            if acesso == "revogado":
                usuario.groups.clear()
        client.force_login(usuario)
    for url in ("/falae/", "/falae"):
        resposta = client.get(url)
        assert resposta.status_code == 200
        html = resposta.content.decode()
        assert "1.000 horas de gravações de 2.000 pessoas" in html
        assert (AVISO in html) == (acesso in {"sem_convite", "revogado"})
        pagina = fromstring(html)
        [artigo] = pagina.xpath("//main//article")
        assert artigo.xpath("./h1/text()") == ["Falaê"]
        assert artigo.xpath("./ul/li/strong/text()") == [
            "Fase 0: 10 horas.",
            "Fase 1: 100 horas.",
            "Fase 2: 1.000 horas.",
        ]
        assert artigo.xpath(".//a/@href") == [
            "https://en.wikipedia.org/wiki/List_of_languages_by_number_of_native_speakers",
            "https://commonvoice.mozilla.org/pt",
            "https://sites.google.com/view/tarsila-c4ai/coraa-versions",
            "https://blog.brasil.io/",
            "https://t.me/brasil_io",
            "https://brasil.io/contato/",
        ]
        assert len(pagina.xpath("//main//h1")) == 1
        assert not pagina.xpath("//main//audio") and "Contribuições disponíveis" not in html
        assert ('href="/falae/painel/"' in html) == (acesso == "vinculado")
        assert ('name="maioridade"' in html) == (acesso == "convidado")
        assert ('href="/falae/audios/excluir/"' in html) == (acesso == "revogado")
        assert "no-store" in resposta["Cache-Control"]
