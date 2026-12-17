import pytest
from django.contrib.auth.models import Permission, User
from django.core.exceptions import ValidationError
from django.urls import reverse
from model_bakery import baker

from falae.combinados import TEXTO_INICIAL
from falae.models import Aceite, CondicoesParticipacao, Participante, Piloto
from falae.tests.apoio import abrir_piloto, convidar, participante_ativo

pytestmark = pytest.mark.django_db


@pytest.fixture
def convite(client):
    client.defaults["HTTP_USER_AGENT"] = "Teste"
    usuario = baker.make(User)
    convidar(usuario)
    client.force_login(usuario)
    return usuario


def test_aviso_publico_separado(client):
    client.defaults["HTTP_USER_AGENT"] = "Teste"
    condicoes = abrir_piloto()
    aviso = client.get("/falae/privacidade-do-robo/").content.decode()
    assert condicoes.texto not in aviso and "Como participar" not in aviso and "<form" not in aviso
    assert "contato@brasil.io" in aviso and "Telegram" in aviso
    assert "desde o primeiro contato" in aviso and "mesmo sem convite" in aviso
    assert "acompanhar o uso do robô" in aviso and "prestar suporte" in aviso
    assert "nome de usuário" in aviso and "idioma" in aviso and "edições" in aviso
    assert "enquanto for necessário" in aviso and "superusuários" in aviso
    assert "sua autorização" not in aviso and "exclusão" in aviso
    assert client.post(reverse("falae:privacidade")).status_code == 405


def test_ordem_das_etapas(client, convite):
    versao = abrir_piloto()
    assert "maioridade" in client.get("/falae/").content.decode()
    client.post("/falae/", {})
    assert not Participante.objects.exists()
    pagina = client.get("/falae/participacao/").content.decode()
    assert versao.texto in pagina and "<form" not in pagina
    dados = {"condicoes": versao.pk, "aceito": "on"}
    client.post("/falae/participacao/", dados)
    assert not Aceite.objects.exists()
    assert client.post("/falae/", {"maioridade": "on"}).url == "/falae/participacao/"
    participante = Participante.objects.get(usuario=convite)
    assert participante.maioridade_em
    assert client.get("/falae/perfil/").status_code == 302
    assert client.post("/falae/perfil/", {}).status_code == 302
    pagina = client.get("/falae/participacao/").content.decode()
    assert 'name="condicoes"' in pagina
    assert 'name="aceito"' in pagina and "checked" not in pagina
    client.post("/falae/participacao/", {"condicoes": versao.pk})
    assert not Aceite.objects.exists()
    assert client.post("/falae/participacao/", dados).url == "/falae/perfil/"
    client.post("/falae/participacao/", dados)
    assert Aceite.objects.get().condicoes == versao and participante.aceite_valido()
    assert not participante.pode_contribuir()
    pagina = client.get("/falae/participacao/").content.decode()
    assert versao.texto in pagina and "<form" not in pagina


def test_renovacao_e_troca_durante_leitura(client, convite):
    participante = participante_ativo(convite)
    admin = baker.make(User, is_superuser=True)

    def publicar(obrigatoria):
        versao = CondicoesParticipacao.objects.create(texto="Texto novo", exige_aceite=obrigatoria)
        versao.publicar(admin)
        return versao

    publicar(False)
    assert participante.pode_contribuir()
    antiga = publicar(True)
    atual = publicar(False)
    assert not participante.aceite_valido() and not participante.pode_contribuir()
    resposta = client.post("/falae/participacao/", {"condicoes": antiga.pk, "aceito": "on"})
    assert "mudaram" in resposta.content.decode() and f'value="{atual.pk}"' in resposta.content.decode()
    assert participante.aceites.count() == 1
    client.post("/falae/participacao/", {"condicoes": atual.pk, "aceito": "on"})
    assert participante.aceite_valido() and participante.aceites.count() == 2
    atual.texto = "Substituição"
    with pytest.raises(ValidationError):
        atual.save()
    assert CondicoesParticipacao.vigente().texto == "Texto novo"


@pytest.mark.parametrize(
    "remoto,encaminhado,esperado",
    [
        ("127.0.0.1", None, "127.0.0.1"),
        ("::1", None, "::1"),
        ("invalido", None, None),
        ("127.0.0.1", "192.0.2.1", None),
        ("10.1.1.1", "2001:db8::3", "2001:db8::3"),
        ("10.1.1.1", "192.0.2.3", "192.0.2.3"),
        ("10.1.1.1", "192.0.2.1, 192.0.2.2", None),
        ("10.1.1.1", None, None),
        ("10.1.1.1", "abc", None),
        ("10.1.1.1", "10.1.1.2", None),
        ("::ffff:192.0.2.3", None, "192.0.2.3"),
        ("::ffff:10.1.1.1", None, None),
        ("::ffff:10.1.1.1", "192.0.2.3", "192.0.2.3"),
        ("10.1.1.1", "::ffff:192.0.2.3", "192.0.2.3"),
        ("10.1.1.1", "::ffff:10.1.1.2", None),
        ("::ffff:0.0.0.0", None, None),
        ("::ffff:224.0.0.1", None, None),
        ("10.1.1.1", "::ffff:0.0.0.0", None),
        ("10.1.1.1", "::ffff:224.0.0.1", None),
        ("::ffff:192.0.2.3%eth0", None, None),
        ("10.1.1.1", "::ffff:192.0.2.3%eth0", None),
    ],
)
def test_ip_de_origem(client, convite, settings, remoto, encaminhado, esperado):
    settings.FALAE_PROXIES_CONFIAVEIS = ["10.1.1.0/24"]
    versao = abrir_piloto()
    client.post("/falae/", {"maioridade": "on"})
    meta = {"REMOTE_ADDR": remoto}
    if encaminhado is not None:
        meta["HTTP_X_FORWARDED_FOR"] = encaminhado
        meta["HTTP_CF_CONNECTING_IP"] = "192.0.2.10"
    resposta = client.post("/falae/participacao/", {"condicoes": versao.pk, "aceito": "on"}, **meta)
    if esperado:
        assert Aceite.objects.get().ip_origem == esperado
    else:
        assert "IP" in resposta.content.decode() and not Aceite.objects.exists()


def test_piloto_exige_publicacao(client):
    client.defaults["HTTP_USER_AGENT"] = "Teste"
    admin = baker.make(User, is_staff=True, is_superuser=True)
    client.force_login(admin)
    piloto = Piloto.atual()
    assert piloto.pausado
    piloto.pausado = False
    with pytest.raises(ValidationError):
        piloto.save()
    url = reverse("admin:falae_condicoesparticipacao_add")
    pagina = client.get(url).content.decode()
    assert "Grave sua própria voz" in pagina and "contato@brasil.io" in pagina
    assert "lembretes pelo Telegram para você gravar" in pagina
    assert "desativar os lembretes" in pagina and "painel do Falaê" in pagina
    assert "excluir todos os seus dados do Falaê" in pagina
    assert client.post(url, {"texto": "Rascunho"}).status_code == 302
    versao = CondicoesParticipacao.objects.get()
    assert versao.publicada_em is None
    alterar = reverse("admin:falae_condicoesparticipacao_change", args=[versao.pk])
    client.post(alterar, {"texto": "Rascunho", "publicar": "on"})
    assert CondicoesParticipacao.vigente() is None
    resposta = client.post(alterar, {"texto": "Versão final", "publicar": "on", "exige_aceite": "True"})
    assert resposta.status_code == 302 and CondicoesParticipacao.vigente().publicada_por == admin
    assert client.post(alterar, {"texto": "Outro"}).status_code == 403
    assert CondicoesParticipacao.vigente().texto == "Versão final"


def test_consulta_de_versao_publicada_pelo_admin(client):
    client.defaults["HTTP_USER_AGENT"] = "Teste"
    versao = abrir_piloto()
    client.force_login(versao.publicada_por)
    alterar = reverse("admin:falae_condicoesparticipacao_change", args=[versao.pk])
    resposta = client.get(alterar)
    assert resposta.status_code == 200 and versao.texto in resposta.content.decode()
    assert 'name="publicar"' not in resposta.content.decode()
    excluir = reverse("admin:falae_condicoesparticipacao_delete", args=[versao.pk])
    assert client.post(excluir, {"post": "yes"}).status_code == 403
    assert CondicoesParticipacao.vigente() == versao
    piloto = Piloto.atual()
    alterar_piloto = reverse("admin:falae_piloto_change", args=[piloto.pk])
    assert client.post(alterar_piloto, {"pausado": "on"}).status_code == 302
    assert Piloto.atual().pausado
    assert client.post(alterar_piloto, {}).status_code == 302
    assert not Piloto.atual().pausado


def test_pausa_impede_aceite_e_primeiro_perfil(client, convite):
    versao = abrir_piloto()
    client.post("/falae/", {"maioridade": "on"})
    piloto = Piloto.atual()
    piloto.pausado = True
    piloto.save()
    dados = {"condicoes": versao.pk, "aceito": "on"}
    client.post("/falae/participacao/", dados)
    assert not Aceite.objects.exists()
    piloto.pausado = False
    piloto.save()
    client.post("/falae/participacao/", dados)
    piloto.pausado = True
    piloto.save()
    assert client.get("/falae/perfil/").url == "/falae/"
    assert client.post("/falae/perfil/", {}).url == "/falae/"


def test_combinados_do_piloto_na_web(client, convite):
    anterior = abrir_piloto()
    CondicoesParticipacao(texto=TEXTO_INICIAL, exige_aceite=True).publicar(anterior.publicada_por)
    pagina = client.get("/falae/participacao/").content.decode()
    assert "um(a) amigo(a)" in pagina
    assert "não publicaria em uma mídia social com seu perfil aberto" in pagina
    assert "reunião" not in pagina and "Desde a primeira mensagem" in pagina
    assert "não vamos publicar suas gravações nem usá-las para treinar modelos" in pagina
    assert "e mantemos armazenados apenas os metadados da contribuição" in pagina
    assert "não apaga o histórico da conversa" in pagina
    assert "pediremos sua autorização" not in pagina and "alguém pode reconhecer sua voz" not in pagina
    anterior.refresh_from_db()
    assert anterior.texto == "Combinados do piloto"


def test_combinados_com_lista_e_texto_escapado(client, convite):
    versao = abrir_piloto()
    texto = "Antes de gravar\n\n- <b>Primeiro</b>\n- Segundo"
    CondicoesParticipacao(texto=texto, exige_aceite=True).publicar(versao.publicada_por)
    pagina = client.get("/falae/participacao/").content.decode()
    assert "<li>&lt;b&gt;Primeiro&lt;/b&gt;</li>" in pagina and "<li>Segundo</li>" in pagina
    assert "googletagmanager" not in pagina


def test_aceite_exige_opcao_explicita(client, convite):
    versao = abrir_piloto()
    client.post("/falae/", {"maioridade": "0"})
    assert not Participante.objects.exists()
    client.post("/falae/", {"maioridade": "on"})
    client.post("/falae/participacao/", {"condicoes": versao.pk, "aceito": "0"})
    assert not Aceite.objects.exists()


def test_ip_nao_usa_cabecalhos_do_cliente(client, convite, settings):
    settings.FALAE_PROXIES_CONFIAVEIS = []
    versao = abrir_piloto()
    client.post("/falae/", {"maioridade": "on"})
    dados = {"condicoes": versao.pk, "aceito": "on"}
    client.post("/falae/participacao/", dados, HTTP_CF_CONNECTING_IP="192.0.2.1")
    assert not Aceite.objects.exists()
    client.post("/falae/participacao/", dados, REMOTE_ADDR="2001:db8::1")
    assert Aceite.objects.get().ip_origem == "2001:db8::1"


def test_reenvio_do_aceite_nao_altera_ip_nem_data(client, convite):
    versao = abrir_piloto()
    client.post("/falae/", {"maioridade": "on"})
    dados = {"condicoes": versao.pk, "aceito": "on"}
    client.post("/falae/participacao/", dados, REMOTE_ADDR="192.0.2.1")
    anterior = Aceite.objects.get()
    client.post("/falae/participacao/", dados, REMOTE_ADDR="192.0.2.2")
    atual = Aceite.objects.get()
    assert atual.ip_origem == anterior.ip_origem and atual.criado_em == anterior.criado_em


def test_piloto_lido_antes_da_publicacao_pode_ser_aberto():
    piloto = Piloto.atual()
    CondicoesParticipacao(texto="Versão inicial", exige_aceite=True).publicar(baker.make(User, is_superuser=True))
    piloto.pausado = False
    piloto.save()
    assert not Piloto.atual().pausado


def test_rascunho_antigo_nao_exclui_publicacao():
    versao = CondicoesParticipacao.objects.create(texto="Texto inicial", exige_aceite=True)
    rascunho = CondicoesParticipacao.objects.get(pk=versao.pk)
    versao.publicar(baker.make(User, is_superuser=True))
    with pytest.raises(ValidationError):
        rascunho.delete()
    assert CondicoesParticipacao.vigente() == versao


def test_admin_publica_revisao_sem_renovar(client):
    client.defaults["HTTP_USER_AGENT"] = "Teste"
    participante = participante_ativo()
    anterior = CondicoesParticipacao.vigente()
    client.force_login(anterior.publicada_por)
    resposta = client.post(
        reverse("admin:falae_condicoesparticipacao_add"),
        {"texto": "Correção editorial", "publicar": "on", "exige_aceite": "False"},
    )
    assert resposta.status_code == 302
    versao = CondicoesParticipacao.vigente()
    assert versao != anterior and versao.exige_aceite is False
    assert participante.aceite_valido()


def test_nova_versao_nao_reaproveita_confirmacao_antiga(client, convite):
    anterior = abrir_piloto()
    client.post("/falae/", {"maioridade": "on"})
    atual = CondicoesParticipacao(texto="Mudança", exige_aceite=False)
    atual.publicar(anterior.publicada_por)
    resposta = client.post("/falae/participacao/", {"condicoes": anterior.pk, "aceito": "on"})
    html = resposta.content.decode()
    assert "Mudança" in html and anterior.texto not in html and "checked" not in html
    assert not Aceite.objects.exists()


def test_equipe_sem_acesso_a_dados_e_configuracao(client):
    client.defaults["HTTP_USER_AGENT"] = "Teste"
    participante_ativo()
    equipe = baker.make(User, is_staff=True)
    equipe.user_permissions.add(*Permission.objects.filter(content_type__app_label="falae"))
    client.force_login(equipe)
    for modelo in (Piloto, CondicoesParticipacao, Aceite):
        url = reverse(f"admin:falae_{modelo._meta.model_name}_change", args=[modelo.objects.get().pk])
        assert client.get(url).status_code == 403
        assert client.post(url, {}).status_code == 403
