from datetime import UTC, datetime, time, timedelta
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse
from zoneinfo import available_timezones

import pytest
from django.db import connection
from django.urls import reverse
from django.utils import timezone
from lxml.html import fromstring
from model_bakery import baker

from falae import lembrete, robo
from falae.models import Pergunta, PreferenciaLembrete, VinculoTelegram
from falae.tests.apoio import participante_ativo

pytestmark = pytest.mark.django_db


@pytest.fixture
def vinculo(relogio):
    relogio.return_value -= timedelta(days=1)
    vinculo = baker.make(VinculoTelegram, participante=participante_ativo(), bloqueado=False, criado_em=relogio())
    relogio.return_value += timedelta(days=1)
    return vinculo


@pytest.fixture
def pagina(client, vinculo):
    client.defaults["HTTP_USER_AGENT"] = "Mozilla/5.0"
    client.force_login(vinculo.participante.usuario)
    lembrete.ativar(vinculo, "Europe/Lisbon")
    return reverse("falae:lembretes")


@pytest.fixture
def ajustes():
    return {
        "ativa": "on",
        "dias_semana": ["2", "7"],
        "fuso_horario": "America/Manaus",
        "usar_tarde": "on",
        "tarde": "14:45",
    }


@pytest.mark.parametrize(
    "fuso,esperado", [("America/Manaus", "America/Manaus"), ("", "America/Sao_Paulo"), ("../etc", "America/Sao_Paulo")]
)
def test_primeiro_vinculo(vinculo, fuso, esperado):
    lembrete.ativar(vinculo, fuso)
    agenda = PreferenciaLembrete.objects.get(participante=vinculo.participante)
    assert agenda.ativa and agenda.fuso_horario == esperado
    assert agenda.dias_semana == [1, 2, 3, 4, 5]
    assert (agenda.manha, agenda.tarde, agenda.noite) == (time(9), None, time(20))
    lembrete.pausar(vinculo)
    lembrete.ativar(vinculo, "UTC")
    agenda.refresh_from_db()
    assert not agenda.ativa and agenda.fuso_horario == esperado


def test_edita_desativa_e_reativa(client, pagina, ajustes, vinculo):
    html = client.get(pagina).content.decode()
    assert "Europe/Lisbon" in html and "15:00" in html
    resposta = client.post(pagina, {**ajustes, "participante": "999999"})
    assert resposta.url == reverse("falae:inicio")
    preferencia = PreferenciaLembrete.objects.get(participante=vinculo.participante)
    assert preferencia.dias_semana == [2, 7] and preferencia.fuso_horario == "America/Manaus"
    assert (preferencia.manha, preferencia.tarde, preferencia.noite) == (None, time(14, 45), None)
    assert client.get(pagina + "?desativar=1").status_code == 200
    preferencia.refresh_from_db()
    assert preferencia.ativa
    assert client.post(pagina, {"desativar": "1"}).url == reverse("falae:inicio")
    preferencia.refresh_from_db()
    assert not preferencia.ativa and preferencia.tarde == time(14, 45) and preferencia.dias_semana == [2, 7]
    assert client.post(pagina, ajustes).status_code == 302
    preferencia.refresh_from_db()
    assert preferencia.ativa


def conferir_erros(resposta, nomes, quantidade):
    form = resposta.context["form"]
    formulario = fromstring(resposta.content.decode()).xpath('//form[contains(@class, "agenda-falae")]')[0]
    invalidos = formulario.xpath('.//*[@aria-invalid="true"]')
    assert len(invalidos) == quantidade
    assert {campo.get("name") for campo in invalidos} == nomes
    for campo in invalidos:
        descricao = campo.get("aria-describedby")
        (mensagem,) = formulario.xpath(".//*[@id=$descricao]", descricao=descricao)
        nome = campo.get("name")
        erros = form.non_field_errors() if nome.startswith("usar_") else form.errors[nome]
        assert erros and all(erro in mensagem.text_content() for erro in erros)


@pytest.mark.parametrize(
    "invalido,nomes,quantidade",
    [
        ({"dias_semana": []}, {"dias_semana"}, 7),
        ({"dias_semana": ["0"]}, {"dias_semana"}, 7),
        ({"usar_tarde": ""}, {"usar_manha", "usar_tarde", "usar_noite"}, 3),
        ({"tarde": "11:59"}, {"tarde"}, 1),
        ({"tarde": "18:00"}, {"tarde"}, 1),
        ({"usar_manha": "on", "manha": "12:00"}, {"manha"}, 1),
        ({"usar_noite": "on", "noite": "17:59"}, {"noite"}, 1),
        ({"fuso_horario": "America/Inventado"}, {"fuso_horario"}, 1),
        ({"dias_semana": [], "tarde": "", "fuso_horario": ""}, {"dias_semana", "tarde", "fuso_horario"}, 9),
    ],
)
def test_rejeita_agenda_invalida(client, pagina, ajustes, invalido, nomes, quantidade):
    resposta = client.post(pagina, {**ajustes, **invalido})
    assert resposta.status_code == 200 and resposta.context["form"].errors
    conferir_erros(resposta, nomes, quantidade)
    assert PreferenciaLembrete.objects.get().fuso_horario == "Europe/Lisbon"


@pytest.fixture
def fusos_postgres():
    with connection.cursor() as cursor:
        cursor.execute("SELECT name FROM pg_timezone_names")
        return {nome for (nome,) in cursor}


@pytest.fixture
def fuso_indisponivel(fusos_postgres):
    return min(available_timezones() - fusos_postgres - {"Factory", "localtime"}, default="Factory")


def test_retorno_apos_login(client):
    pagina = reverse("falae:lembretes")
    resposta = client.get(pagina, HTTP_USER_AGENT="Mozilla/5.0")
    assert parse_qs(urlparse(resposta.url).query)["next"] == [pagina]


class Fila:
    def __init__(self):
        self.tarefas = []

    @property
    def count(self):
        return len(self.tarefas)

    def enqueue(self, funcao, *args, **kwargs):
        self.tarefas.append((funcao, args))

    def executar(self):
        funcao, args = self.tarefas.pop(0)
        funcao(*args)


@pytest.fixture
def fila(monkeypatch, settings):
    import django_rq

    settings.FALAE_URL = "https://brasil.io/falae/"
    fila = Fila()
    monkeypatch.setattr(django_rq, "get_queue", lambda *args, **kwargs: fila)
    return fila


@pytest.fixture
def relogio(monkeypatch):
    instante = Mock(return_value=datetime(2034, 1, 2, 12, tzinfo=UTC))
    monkeypatch.setattr(timezone, "now", instante)
    return instante


@pytest.fixture
def envio(monkeypatch):
    enviar = Mock(return_value=True)
    monkeypatch.setattr(robo, "enviar_lembrete", enviar)
    Pergunta.objects.all().update(ativa=False)
    return enviar


@pytest.fixture
def agenda(vinculo, relogio):
    lembrete.ativar(vinculo, "America/Sao_Paulo")
    return PreferenciaLembrete.objects.get(participante=vinculo.participante)


def test_nao_reativa_bloqueado(client, pagina, ajustes, vinculo):
    lembrete.pausar(vinculo)
    VinculoTelegram.objects.update(bloqueado=True)
    resposta = client.post(pagina, ajustes)
    assert resposta.status_code == 200 and "/start" in resposta.content.decode()
    conferir_erros(resposta, {"ativa"}, 1)
    assert not PreferenciaLembrete.objects.get().ativa


def test_dados_iniciais_do_formulario(client, pagina):
    documento = fromstring(client.get(pagina).content.decode())
    campos = {campo.get("id"): campo.attrib for campo in documento.xpath("//input")}
    assert not documento.xpath('//form[contains(@class, "agenda-falae")]//*[@aria-invalid="true"]')
    dias = [
        int(campo["value"]) for campo in campos.values() if campo.get("name") == "dias_semana" and "checked" in campo
    ]
    assert dias == [1, 2, 3, 4, 5]
    assert "checked" in campos["id_usar_manha"]
    assert "checked" not in campos["id_usar_tarde"]
    assert "checked" in campos["id_usar_noite"]
    assert campos["id_manha"]["value"] == "09:00"
    assert campos["id_noite"]["value"] == "20:00"
