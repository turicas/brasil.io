from unittest.mock import Mock

import pytest
from django.contrib.auth.models import Permission, User
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from model_bakery import baker

from falae.audio import exclusao
from falae.models import Audio
from falae.tests.apoio import participante_ativo
from falae.tests.test_audio import gravacao, vincular

pytestmark = pytest.mark.django_db
MOTIVO = "Há dados pessoais na gravação."


@pytest.fixture
def audio(client, admin_client):
    pessoa = participante_ativo()
    client.defaults["HTTP_USER_AGENT"] = "teste"
    admin_client.defaults["HTTP_USER_AGENT"] = "teste"
    client.force_login(pessoa.usuario)
    return gravacao(vincular(pessoa))


def url(audio):
    return reverse("admin:falae_audio_rejeitar", args=[audio.pk])


def test_rejeicao_exige_superusuario_e_motivo(audio, client, admin_client):
    equipe = baker.make(User, is_staff=True)
    equipe.user_permissions.add(*Permission.objects.filter(content_type__app_label="falae"))
    client.force_login(equipe)
    assert client.get(url(audio)).status_code == 403
    assert client.post(url(audio), {"motivo": MOTIVO}).status_code == 403
    assert admin_client.get(url(audio)).status_code == 200
    assert admin_client.post(url(audio), {"motivo": "   "}).context["form"].errors["motivo"]
    navegador = Client(enforce_csrf_checks=True, HTTP_USER_AGENT="teste")
    navegador.force_login(baker.make(User, is_staff=True, is_superuser=True))
    assert navegador.post(url(audio), {"motivo": MOTIVO}).status_code == 403
    assert Audio.objects.disponiveis().get() == audio


def test_rejeicao_preserva_arquivo_e_retira_dos_paineis(audio, admin_client, admin_user, client, monkeypatch):
    remover = Mock()
    monkeypatch.setattr(exclusao.armazenamento, "remover", remover)
    detalhe = reverse("admin:falae_audio_change", args=[audio.pk])
    assert url(audio) in admin_client.get(detalhe).content.decode()
    assert admin_client.post(url(audio), {"motivo": MOTIVO}).status_code == 302
    anterior = audio.chave_arquivo
    audio.refresh_from_db()
    assert audio.chave_arquivo == anterior and audio.exclusao_solicitada_em is None
    assert audio.rejeicao.motivo == MOTIVO and audio.rejeicao.rejeitada_por == admin_user
    assert not Audio.objects.disponiveis().exists()
    assert admin_client.post(url(audio), {"motivo": "Outro motivo"}).status_code == 404
    assert MOTIVO in admin_client.get(detalhe).content.decode()
    assert client.get(reverse("falae:ouvir", args=[audio.pk])).status_code == 404
    assert admin_client.get(reverse("admin:falae_audio_ouvir", args=[audio.pk])).status_code == 404
    individual = client.get("/falae/painel/")
    assert individual.context["totais"] == {"audios": 0, "dias": 0, "duracao_ms": 0}
    assert MOTIVO not in individual.content.decode()
    assert "Fora da coleta" in individual.content.decode()
    assert reverse("falae:excluir", args=[audio.pk]) in individual.content.decode()
    assert reverse("falae:excluir_todos") in individual.content.decode()
    assert client.get("/falae/geral/").context["totais"]["audios"] == 0
    estatisticas = admin_client.get(reverse("admin:falae-estatisticas")).context
    assert estatisticas["totais"]["duracao_ms"] == 0 and not estatisticas["classificacao"]
    assert exclusao.recuperar() == 0
    remover.assert_not_called()


@pytest.mark.parametrize("lote", [True, False])
def test_titular_exclui_rejeitada_sem_expor_motivo(audio, admin_client, client, lote):
    assert admin_client.post(url(audio), {"motivo": MOTIVO}).status_code == 302
    outra = gravacao(audio.participante.vinculo)
    endereco = reverse("falae:excluir_todos") if lote else reverse("falae:excluir", args=[audio.pk])
    tela = client.get(endereco)
    assert tela.status_code == 200 and MOTIVO not in tela.content.decode()
    dados = {}
    if lote:
        assert tela.context["quantidade"] == 2
        dados = {"selecao": tela.context["selecao"], "confirmacao": "EXCLUIR"}
    assert client.post(endereco, dados).status_code == 302
    audio.refresh_from_db()
    assert audio.estado == Audio.Estado.EXCLUSAO_PENDENTE
    assert Audio.objects.disponiveis().filter(pk=outra.pk).exists() is not lote
    assert admin_client.post(url(audio), {"motivo": "Outro motivo"}).status_code == 404


def test_exclusao_iniciada_nao_permite_rejeitar(audio, admin_client, client):
    assert client.post(reverse("falae:excluir", args=[audio.pk])).status_code == 302
    assert admin_client.post(url(audio), {"motivo": MOTIVO}).status_code == 404
    audio.refresh_from_db()
    assert audio.estado == Audio.Estado.EXCLUSAO_PENDENTE


def test_listagens_com_rejeicoes_sem_consultas_por_linha(audio, client, admin_client):
    def contar():
        contagens = []
        for navegador, endereco in (
            (client, "/falae/painel/"),
            (admin_client, reverse("admin:falae_audio_changelist")),
        ):
            with CaptureQueriesContext(connection) as consultas:
                assert navegador.get(endereco).status_code == 200
            contagens.append(len(consultas))
        return contagens

    admin_client.post(url(audio), {"motivo": MOTIVO})
    contar()
    poucas = contar()
    for _ in range(5):
        outra = gravacao(audio.participante.vinculo)
        assert admin_client.post(url(outra), {"motivo": MOTIVO}).status_code == 302
    assert contar() == poucas


def test_filtro_separa_rejeitadas_das_disponiveis(audio, admin_client):
    aceita = gravacao(audio.participante.vinculo)
    assert admin_client.post(url(audio), {"motivo": MOTIVO}).status_code == 302
    lista = reverse("admin:falae_audio_changelist")
    for situacao, esperada in [("rejeitada", audio), (str(Audio.Estado.DISPONIVEL), aceita)]:
        resposta = admin_client.get(lista, {"situacao": situacao})
        assert list(resposta.context["cl"].result_list) == [esperada]


def test_ordenacao_por_situacao_agrupa_rejeitadas(audio, admin_client):
    aceita = gravacao(audio.participante.vinculo)
    outra = gravacao(audio.participante.vinculo)
    for item in (audio, outra):
        admin_client.post(url(item), {"motivo": MOTIVO})
    lista = reverse("admin:falae_audio_changelist")
    resposta = admin_client.get(lista, {"o": "4"})
    gravacoes = list(resposta.context["cl"].result_list)
    assert gravacoes.index(aceita) != 1
