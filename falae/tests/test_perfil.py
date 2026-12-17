from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.contrib.auth.models import Permission, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from model_bakery import baker

from falae.models import CondicoesParticipacao, Participante, Perfil
from falae.tests.apoio import participante_ativo

pytestmark = pytest.mark.django_db
URL = "/falae/perfil/"
DADOS = {"pais": "BR", "uf": "PE", "municipio": "Recife", "ano_nascimento": "1990", "sexo": "1"}


@pytest.fixture
def participante(client):
    participante = participante_ativo()
    client.defaults["HTTP_USER_AGENT"] = "Teste"
    client.force_login(participante.usuario)
    return participante


@pytest.mark.parametrize(
    "alteracao,campo",
    [
        ({"pais": "XX"}, "pais"),
        ({"pais": "AR"}, "uf"),
        ({"uf": ""}, "uf"),
        ({"uf": "XX"}, "uf"),
        ({"sexo": ""}, "sexo"),
        ({"sexo": "3"}, "sexo"),
        ({"municipio": "  "}, "municipio"),
        ({"ano_nascimento": "990"}, "ano_nascimento"),
        ({"ano_nascimento": "1990.0"}, "ano_nascimento"),
        ({"ano_nascimento": str(timezone.localdate().year - 17)}, "ano_nascimento"),
    ],
)
def test_validacao(client, participante, alteracao, campo):
    resposta = client.post(URL, {**DADOS, **alteracao})
    assert campo in resposta.context["form"].errors
    assert participante.perfis.count() == 1


def test_estados_no_perfil(client, participante):
    formulario = client.get(URL).context["form"]
    opcoes = dict(formulario.fields["uf"].choices)
    assert opcoes.pop("") == "Selecione o estado"
    assert len(opcoes) == 27
    assert opcoes["AC"] == "Acre" and opcoes["DF"] == "Distrito Federal"
    for sigla, nome in opcoes.items():
        assert len(sigla) == 2 and sigla.isupper() and sigla.isascii()
        assert Perfil(uf=sigla).get_uf_display() == nome
    assert client.post(URL, {**DADOS, "uf": "DF", "municipio": "Brasília"}).url == "/falae/"
    atual = participante.perfis.first()
    assert atual.pais == "BR" and atual.uf == "DF" and atual.get_uf_display() == "Distrito Federal"


def test_primeiro_perfil_e_edicao(client, participante):
    participante.perfis.all().delete()
    resposta = client.get(URL)
    assert not resposta.context["form"]["sexo"].value()
    assert "Pernambuco" in resposta.content.decode() and "Alemanha" in resposta.content.decode()
    dados = {**DADOS, "municipio": "  São José do Egito  ", "ano_nascimento": str(timezone.localdate().year - 18)}
    assert client.post(URL, dados).url == "/falae/telegram/"
    assert client.post(URL, dados).url == "/falae/"
    anterior = participante.perfis.get()
    assert anterior.versao == 1 and anterior.municipio == "São José do Egito"
    assert anterior.participante.usuario == participante.usuario
    assert client.post(URL, {**DADOS, "pais": "PT", "uf": "", "municipio": "Lisboa", "sexo": "2"}).url == "/falae/"
    atual = participante.perfis.get(versao=2)
    assert atual.uf == "" and atual.municipio == "Lisboa" and atual.sexo == 2
    pagina = client.get(URL).content.decode()
    assert "Cidade ou localidade" in pagina and "Lisboa" in pagina and "São José do Egito" not in pagina


def test_referencia_temporal(participante):
    segundo = timezone.now().replace(microsecond=0)
    Perfil.objects.filter(participante=participante).update(criado_em=segundo - timedelta(seconds=1))
    edicao = Perfil.objects.create(participante=participante, versao=2, **{**DADOS, "municipio": "Olinda"})
    Perfil.objects.filter(pk=edicao.pk).update(criado_em=segundo + timedelta(microseconds=10))
    assert participante.perfil_em(segundo - timedelta(seconds=2)) is None
    assert participante.perfil_em(segundo + timedelta(milliseconds=900)).versao == 1
    assert participante.perfil_em(segundo + timedelta(seconds=1)) == edicao


@pytest.mark.django_db(transaction=True)
def test_edicoes_simultaneas():
    participante = participante_ativo()
    barreira = Barrier(2, timeout=5)

    def editar(municipio):
        try:
            navegador = Client(HTTP_USER_AGENT="Teste")
            navegador.force_login(participante.usuario)
            barreira.wait()
            return navegador.post(URL, {**DADOS, "municipio": municipio}).status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(editar, ["Olinda", "Paulista"], timeout=10)) == [302, 302]
    assert list(Participante.objects.get().perfis.order_by("versao").values_list("versao", flat=True)) == [1, 2, 3]


def test_versao_nao_pode_ser_sobrescrita(participante):
    atual = participante.perfis.get()
    atual.municipio = "Olinda"
    with pytest.raises(ValidationError):
        atual.save()
    assert participante.perfis.get().municipio == "Recife"


def test_admin_do_perfil_somente_leitura(client, participante):
    perfil = participante.perfis.get()
    url = reverse("admin:falae_perfil_change", args=[perfil.pk])
    equipe = baker.make(User, is_staff=True)
    equipe.user_permissions.add(*Permission.objects.filter(content_type__app_label="falae"))
    client.force_login(equipe)
    assert client.get(url).status_code == 403
    client.force_login(baker.make(User, is_staff=True, is_superuser=True))
    assert perfil.municipio in client.get(url).content.decode()
    assert client.post(url, DADOS).status_code == 403
    assert client.post(reverse("admin:falae_perfil_delete", args=[perfil.pk]), {"post": "yes"}).status_code == 403


@pytest.mark.parametrize("modelo", ["perfil", "aceite", "condicoesparticipacao"])
def test_consultas_da_listagem_admin(client, participante, modelo):
    admin = baker.make(User, is_staff=True, is_superuser=True)
    client.force_login(admin)
    url = reverse(f"admin:falae_{modelo}_changelist")
    client.get(url)

    def consultas():
        with CaptureQueriesContext(connection) as capturadas:
            assert client.get(url).status_code == 200
        return len(capturadas)

    poucas = consultas()
    for indice in range(4):
        CondicoesParticipacao(texto=f"Versão {indice}", exige_aceite=False).publicar(admin)
        participante_ativo()
    assert consultas() == poucas


def test_perfil_exterior_sem_enviar_campo_desabilitado(client, participante):
    dados = {**DADOS, "pais": "PT"}
    del dados["uf"]
    assert client.post(URL, dados).url == "/falae/"
    assert participante.perfis.first().uf == ""


def test_formulario_associa_erros_aos_campos(client, participante):
    resposta = client.post(URL, {**DADOS, "pais": "BR", "uf": ""})
    html = resposta.content.decode()
    assert 'aria-describedby="id_uf_erro"' in html and 'id="id_uf_erro"' in html
    assert 'aria-invalid="true"' in html
    assert 'value="Recife"' in html


def test_modelo_recusa_perfil_incompleto(participante):
    with pytest.raises(ValidationError):
        Perfil.objects.create(participante=participante, versao=2, **{**DADOS, "municipio": "  "})


def test_servico_nao_edita_sem_convite(participante, rf):
    request = rf.post(URL)
    request.user = participante.usuario
    participante.usuario.groups.clear()
    with pytest.raises(PermissionDenied):
        participante.registrar_perfil(request=request, **{**DADOS, "municipio": "Olinda"})
    assert participante.perfis.count() == 1


def test_servico_normaliza_valores_antes_de_comparar(participante, rf):
    request = rf.post(URL)
    request.user = participante.usuario
    versao, mudou = participante.registrar_perfil(request=request, **DADOS)
    assert not mudou and versao.versao == 1


def test_so_titular_altera_perfil(participante, rf):
    request = rf.post(URL)
    request.user = participante_ativo().usuario
    dados = {**DADOS, "municipio": "Olinda"}
    with pytest.raises(PermissionDenied):
        participante.registrar_perfil(request=request, **dados)
    anterior = participante.perfis.get()
    assert anterior.versao == 1 and anterior.municipio == "Recife"

    request = rf.post(URL)
    request.user = participante.usuario
    novo, mudou = participante.registrar_perfil(request=request, **dados)
    assert mudou and novo.versao == 2 and novo.municipio == "Olinda"
    assert novo.participante.usuario == request.user


def test_ano_minimo_acompanha_o_ano_corrente(client, participante, monkeypatch):
    for ano in (2030, 2031):
        monkeypatch.setattr(timezone, "localdate", lambda ano=ano: timezone.datetime(ano, 1, 1).date())
        resposta = client.post(URL, {**DADOS, "ano_nascimento": str(ano - 111)})
        assert resposta.context["form"].errors["ano_nascimento"]
        assert str(ano - 110) in resposta.content.decode()
        assert client.post(URL, {**DADOS, "ano_nascimento": str(ano - 110)}).status_code == 302
