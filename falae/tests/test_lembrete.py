from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, time, timedelta
from threading import Barrier
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo, available_timezones

import pytest
from django.db import connection, connections
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from lxml.html import fromstring
from model_bakery import baker
from redis.exceptions import ConnectionError as RedisIndisponivel

from falae import lembrete, robo
from falae.fila import FalhaDeFila
from falae.lembrete import agenda as despacho
from falae.lembrete import envio as executor_lembrete
from falae.models import Audio, Lembrete, Pergunta, Piloto, PreferenciaLembrete, VinculoTelegram
from falae.tests.apoio import participante_ativo
from project.contrib.telegram import TelegramDeliveryUncertain, TelegramRateLimited, TelegramTransientError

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
    assert resposta.url == reverse("falae:painel")
    preferencia = PreferenciaLembrete.objects.get(participante=vinculo.participante)
    assert preferencia.dias_semana == [2, 7] and preferencia.fuso_horario == "America/Manaus"
    assert (preferencia.manha, preferencia.tarde, preferencia.noite) == (None, time(14, 45), None)
    assert client.get(pagina + "?desativar=1").status_code == 200
    preferencia.refresh_from_db()
    assert preferencia.ativa
    assert client.post(pagina, {"desativar": "1"}).url == reverse("falae:painel")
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


def test_fusos_no_vinculo_e_nas_preferencias(client, pagina, ajustes, monkeypatch, fusos_postgres, fuso_indisponivel):
    permitidos = sorted(available_timezones().intersection(fusos_postgres) - {"Factory", "localtime"})
    form = client.get(pagina).context["form"]
    assert [nome for nome, _ in form.fields["fuso_horario"].choices] == permitidos
    resposta = client.post(pagina, {**ajustes, "fuso_horario": fuso_indisponivel})
    assert "fuso_horario" in resposta.context["form"].errors

    monkeypatch.setattr(robo, "configurado", lambda: True)
    client.force_login(participante_ativo().usuario)
    endereco = reverse("falae:telegram")
    assert list(client.get(endereco).context["fusos"]) == permitidos
    resposta = client.post(endereco, {"acao": "confirmar", "fuso_horario": fuso_indisponivel})
    assert resposta.context["erro"] == "Escolha um fuso horário da lista."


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


@pytest.mark.parametrize("hora,esperado", [(8, 1), (10, 0)])
@pytest.mark.parametrize("origem", ["primeiro_vinculo", "novo_vinculo", "edicao"])
def test_sem_retroativo(vinculo, fila, envio, relogio, hora, esperado, origem):
    alteracao = relogio().replace(hour=hora + 3, minute=30)
    if origem != "primeiro_vinculo":
        relogio.return_value = vinculo.criado_em
        PreferenciaLembrete.objects.create(participante=vinculo.participante, ativa=origem != "edicao")
    relogio.return_value = alteracao
    if origem == "edicao":
        agenda = PreferenciaLembrete.objects.get()
        agenda.ativa = True
        agenda.save()
    else:
        vinculo.criado_em = relogio()
        vinculo.save()
        lembrete.ativar(vinculo, "America/Sao_Paulo")
    relogio.return_value = alteracao.replace(hour=12, minute=0) if hora == 8 else alteracao + timedelta(minutes=1)
    assert lembrete.despachar() == esperado
    assert Lembrete.objects.count() == esperado
    if esperado:
        fila.executar()
        envio.assert_called_once()
    relogio.return_value = relogio().replace(hour=23)
    assert lembrete.despachar() == 1


def test_fuso_indisponivel_com_lembrete_na_fila(agenda, fila, envio, fuso_indisponivel):
    assert lembrete.despachar() == 1
    PreferenciaLembrete.objects.update(fuso_horario=fuso_indisponivel)
    fila.executar()
    envio.assert_not_called()


def test_alteracao_retroativa_na_fila(agenda, fila, envio, relogio):
    assert lembrete.despachar() == 1
    relogio.return_value += timedelta(minutes=30)
    agenda.manha = time(9, 15)
    agenda.save()
    fila.executar()
    envio.assert_not_called()
    assert not lembrete.despachar()
    agenda.manha = time(10)
    agenda.save()
    relogio.return_value += timedelta(minutes=30)
    assert lembrete.despachar() == 1
    fila.executar()
    envio.assert_called_once()


@pytest.mark.parametrize(
    "hora,minuto,horario,esperado",
    [(6, 45, time(2, 30), 1), (7, 15, time(2, 30), 0), (7, 15, time(3, 30), 1), (7, 45, time(3, 30), 0)],
)
def test_horario_local_na_mudanca_para_o_horario_de_verao(
    agenda, fila, envio, relogio, hora, minuto, horario, esperado
):
    relogio.return_value = datetime(2034, 3, 12, hora, minuto, tzinfo=UTC)
    agenda.fuso_horario = "America/New_York"
    agenda.dias_semana = [7]
    agenda.manha = horario
    agenda.save()
    relogio.return_value = relogio().replace(hour=8)
    assert lembrete.despachar() == esperado
    if esperado:
        fila.executar()
        envio.assert_called_once()


def test_primeiro_envio_e_link(agenda, fila, envio, relogio):
    relogio.return_value -= timedelta(seconds=1)
    lembrete.despachar()
    assert not fila.count
    relogio.return_value += timedelta(seconds=1)
    lembrete.despachar()
    lembrete.despachar()
    assert fila.count == 1
    fila.executar()
    lembrete.despachar()
    assert not fila.count
    titular, texto, chave = envio.call_args.args
    assert titular == agenda.participante.vinculo
    assert "qualquer assunto" in texto and chave
    assert "sugestão" not in texto
    assert texto.endswith("Alterar horários ou desativar lembretes no Brasil.IO: https://brasil.io/falae/lembretes/")
    assert Lembrete.objects.get().enviado_em == relogio()


@pytest.mark.parametrize(
    "fuso,hora,dia,quantidade",
    [
        ("Asia/Tokyo", 0, 2, 1),
        ("America/Manaus", 12, 2, 0),
        ("Europe/Lisbon", 12, 2, 0),
        ("Pacific/Kiritimati", 19, 2, 1),
        ("Pacific/Honolulu", 7, 2, 0),
        ("America/Manaus", 0, 7, 1),
        ("America/Manaus", 1, 8, 0),
        ("Asia/Kolkata", 5, 2, 1),
        ("UTC", 18, 2, 0),
        ("UTC", 20, 2, 1),
    ],
)
def test_data_e_periodo_locais(agenda, fila, envio, relogio, fuso, hora, dia, quantidade):
    relogio.return_value -= timedelta(days=1)
    agenda.fuso_horario = fuso
    agenda.save()
    relogio.return_value = relogio().replace(day=dia, hour=hora)
    lembrete.despachar()
    assert fila.count == quantidade
    if quantidade:
        fila.executar()
        envio.assert_called_once()
        item = Lembrete.objects.get()
        assert item.data_local == relogio().astimezone(ZoneInfo(fuso)).date()
        assert item.ultima_tentativa_em == relogio()


@pytest.mark.parametrize(
    "mudanca",
    ["pausa", "grupo", "inativa", "aceite", "bloqueio", "vinculo", "dia", "horario", "fuso", "fim", "desativar"],
)
def test_mudanca_com_tarefa_na_fila(agenda, fila, envio, relogio, mudanca, client):
    pessoa = agenda.participante
    lembrete.despachar()
    if mudanca == "pausa":
        Piloto.objects.update(pausado=True)
    elif mudanca == "grupo":
        pessoa.usuario.groups.clear()
    elif mudanca == "inativa":
        pessoa.usuario.is_active = False
        pessoa.usuario.save(update_fields=["is_active"])
    elif mudanca == "aceite":
        pessoa.aceites.all().delete()
    elif mudanca == "bloqueio":
        VinculoTelegram.objects.update(bloqueado=True)
    elif mudanca == "vinculo":
        pessoa.vinculo.delete()
    elif mudanca == "dia":
        PreferenciaLembrete.objects.update(dias_semana=[2])
    elif mudanca == "horario":
        PreferenciaLembrete.objects.update(manha=time(11))
    elif mudanca == "fuso":
        PreferenciaLembrete.objects.update(fuso_horario="Asia/Tokyo")
    elif mudanca == "fim":
        relogio.return_value += timedelta(hours=3)
    elif mudanca == "desativar":
        client.force_login(pessoa.usuario)
        resposta = client.post(reverse("falae:lembretes"), {"desativar": "1"}, HTTP_USER_AGENT="Mozilla/5.0")
        assert resposta.status_code == 302
    fila.executar()
    envio.assert_not_called()


@pytest.mark.parametrize("hora,minuto,suprime", [(14, 59, False), (15, 0, True), (17, 59, True)])
def test_audio_no_periodo_local(agenda, fila, envio, relogio, hora, minuto, suprime):
    agenda.tarde = time(15)
    agenda.save()
    relogio.return_value = relogio().replace(hour=18)
    lembrete.despachar()
    baker.make(
        Audio,
        participante=agenda.participante,
        perfil=agenda.participante.perfis.first(),
        enviado_em=relogio().replace(hour=hora, minute=minuto),
        estado=Audio.Estado.DISPONIVEL,
        excluido_em=None,
    )
    fila.executar()
    assert envio.called != suprime
    relogio.return_value = relogio().replace(hour=23)
    lembrete.despachar()
    fila.executar()
    assert envio.call_count == 2 - int(suprime)


@pytest.mark.parametrize(
    "hora,saudacao",
    [(12, "bom dia"), (15, "boa tarde"), (21, "boa noite")],
)
def test_saudacao_no_periodo_local_do_participante(agenda, fila, envio, relogio, hora, saudacao, monkeypatch):
    monkeypatch.setattr(executor_lembrete, "choice", lambda opcoes: opcoes[0])
    agenda.tarde = time(12)
    agenda.noite = time(18)
    agenda.save()
    relogio.return_value = relogio().replace(hour=hora)
    lembrete.despachar()
    fila.executar()
    assert envio.call_args.args[1].lower().startswith(f"{saudacao}! que tal mandar um áudio pro falaê?")


def test_saudacao_sem_horario_e_convite_literal(agenda, fila, envio, monkeypatch):
    indices = iter([1, 3, 1])
    monkeypatch.setattr(executor_lembrete, "choice", lambda opcoes: opcoes[next(indices)])
    lembrete.despachar()
    fila.executar()
    assert (
        envio.call_args.args[1].splitlines()[0]
        == "Olá, como vai? Tem um minutinho (literalmente) pra colaborar com o Falaê?"
    )


def test_muda_so_o_convite_se_a_saudacao_for_a_mesma(monkeypatch):
    monkeypatch.setattr(executor_lembrete, "choice", lambda opcoes: opcoes[0])
    anterior = "Bom dia! Que tal mandar um áudio pro Falaê?\n\nUm texto anterior."
    proximo = executor_lembrete.mensagem(Lembrete.Periodo.MANHA, True, anterior)
    assert proximo.startswith("Bom dia! Tem um minutinho (literalmente) pra colaborar com o Falaê?")


def test_nao_repete_abertura_do_ultimo_lembrete_entregue(agenda, fila, envio, relogio, monkeypatch):
    monkeypatch.setattr(executor_lembrete, "choice", lambda opcoes: opcoes[-1])
    for dia in (2, 3, 4):
        relogio.return_value = relogio().replace(day=dia)
        lembrete.despachar()
        fila.executar()
    primeira, segunda, terceira = [chamada.args[1].splitlines()[0] for chamada in envio.call_args_list]
    assert primeira == "Oi! Tudo tranquilo por aí? Tá a fim de gravar um áudio pro Falaê?"
    assert segunda == "Oi! Tudo tranquilo por aí? Se tiver um tempinho, manda um áudio pra gente!"
    assert terceira == primeira


@pytest.mark.parametrize("contribuiu", [False, True])
def test_mais_um_audio_so_depois_de_contribuir(agenda, fila, envio, relogio, monkeypatch, contribuiu):
    from falae.tests.test_audio import gravacao

    if contribuiu:
        relogio.return_value -= timedelta(days=1)
        gravacao(agenda.participante.vinculo)
        relogio.return_value += timedelta(days=1)
    convite = "Que tal mais um áudio pro Falaê?"
    monkeypatch.setattr(executor_lembrete, "choice", lambda opcoes: convite if convite in opcoes else opcoes[0])
    lembrete.despachar()
    fila.executar()
    assert (convite in envio.call_args.args[1]) is contribuiu


def test_ultimo_convite_ignora_falhas_e_outras_pessoas(agenda, fila, envio, relogio, monkeypatch):
    monkeypatch.setattr(executor_lembrete, "choice", lambda opcoes: opcoes[0])
    for pessoa, estado in [
        (participante_ativo(), Lembrete.Estado.ENVIADO),
        (agenda.participante, Lembrete.Estado.ESGOTADO),
    ]:
        Lembrete.objects.create(
            participante=pessoa,
            estado=estado,
            periodo=Lembrete.Periodo.MANHA,
            data_local=relogio().date() - timedelta(days=1),
            enviado_em=relogio() - timedelta(days=1) if estado == Lembrete.Estado.ENVIADO else None,
            texto="Bom dia! Que tal mandar um áudio pro Falaê?\n\nVale qualquer assunto.",
        )
    lembrete.despachar()
    fila.executar()
    assert envio.call_args.args[1].startswith("Bom dia! Que tal mandar um áudio pro Falaê?")


def test_lembrete_nao_sorteia_pergunta_automaticamente(agenda, fila, envio, relogio):
    pergunta = Pergunta.objects.create(texto="Que livro você leu?")
    for hora in (12, 23):
        relogio.return_value = relogio().replace(hour=hora)
        lembrete.despachar()
        fila.executar()
    assert envio.call_count == 2
    for item in Lembrete.objects.all():
        assert pergunta.texto not in item.texto and "sugestão" not in item.texto
        assert "seu dia" in item.texto and "ensinar" in item.texto and "amigo" in item.texto


@pytest.mark.parametrize(
    "falha,espera", [(TelegramRateLimited("sendMessage", 125), 125), (TelegramTransientError("sendMessage"), 60)]
)
def test_repeticao_respeita_espera_e_intencao(agenda, fila, envio, relogio, falha, espera):
    envio.side_effect = [falha, True]
    lembrete.despachar()
    fila.executar()
    relogio.return_value += timedelta(seconds=espera - 1)
    lembrete.despachar()
    assert not fila.count
    relogio.return_value += timedelta(seconds=1)
    lembrete.despachar()
    fila.executar()
    assert envio.call_args_list[0] == envio.call_args_list[1]
    assert Lembrete.objects.get().tentativas == 2


@pytest.mark.parametrize("resultado", [False, TelegramDeliveryUncertain("sendMessage")])
def test_nao_repete_rejeicao_ou_entrega_incerta(agenda, fila, envio, relogio, resultado):
    envio.side_effect = [resultado]
    lembrete.despachar()
    fila.executar()
    relogio.return_value += timedelta(minutes=20)
    lembrete.despachar()
    assert not fila.count and not Lembrete.objects.get().enviado_em


def test_falha_da_fila(agenda, fila, envio, relogio, monkeypatch):
    monkeypatch.setattr(despacho, "report_error", Mock())
    with monkeypatch.context() as contexto:
        contexto.setattr(fila, "enqueue", Mock(side_effect=RedisIndisponivel()))
        with pytest.raises(FalhaDeFila):
            lembrete.despachar()
    relogio.return_value += timedelta(minutes=6)
    lembrete.despachar()
    fila.executar()
    envio.assert_called_once()


def test_despacho_sem_consultas_por_pessoa(agenda, fila, envio, relogio):
    with CaptureQueriesContext(connection) as poucas:
        lembrete.despachar()
    for _ in range(5):
        vinculo = baker.make(VinculoTelegram, participante=participante_ativo(), bloqueado=False, criado_em=relogio())
        lembrete.ativar(vinculo, "America/Sao_Paulo")
    with CaptureQueriesContext(connection) as muitas:
        lembrete.despachar()
    assert fila.count == 6 and len(poucas) == len(muitas)


@pytest.mark.django_db(transaction=True)
def test_despachos_e_executores_simultaneos(agenda, fila, envio):
    barreira = Barrier(2, timeout=3)

    def executar(funcao, *args):
        try:
            barreira.wait()
            funcao(*args)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        for tarefa in [executor.submit(executar, lembrete.despachar) for _ in range(2)]:
            tarefa.result(timeout=5)
        [(funcao, args)] = fila.tarefas
        for tarefa in [executor.submit(executar, funcao, *args) for _ in range(2)]:
            tarefa.result(timeout=5)
    envio.assert_called_once()
    assert Lembrete.objects.count() == 1


def test_reentrega_nao_fura_espera(agenda, fila, envio):
    envio.side_effect = [TelegramRateLimited("sendMessage", 120), True]
    lembrete.despachar()
    fila.tarefas.extend(fila.tarefas[:])
    fila.executar()
    fila.executar()
    envio.assert_called_once()


def test_atraso_no_mesmo_periodo_nao_perde_novo_horario(agenda, fila, envio, relogio):
    lembrete.despachar()
    agenda.manha = time(10)
    agenda.save()
    fila.executar()
    envio.assert_not_called()
    relogio.return_value += timedelta(hours=1)
    lembrete.despachar()
    fila.executar()
    envio.assert_called_once()


def test_nao_envia_quando_fila_cheia(agenda, fila, envio, capsys):
    fila.tarefas = [None] * 500
    with pytest.raises(FalhaDeFila):
        lembrete.despachar()
    assert "saturada" in capsys.readouterr().err
    assert not Lembrete.objects.exists()


def test_pergunta_desativada_com_envio_pendente(agenda, fila, envio):
    pergunta = Pergunta.objects.create(texto="Como foi a viagem?")
    lembrete.despachar()
    pergunta.ativa = False
    pergunta.save()
    fila.executar()
    assert "qualquer assunto" in envio.call_args.args[1]


def test_nao_reativa_bloqueado(client, pagina, ajustes, vinculo):
    lembrete.pausar(vinculo)
    VinculoTelegram.objects.update(bloqueado=True)
    resposta = client.post(pagina, ajustes)
    assert resposta.status_code == 200 and "/start" in resposta.content.decode()
    conferir_erros(resposta, {"ativa"}, 1)
    assert not PreferenciaLembrete.objects.get().ativa


def test_admin_so_superusuario(client, django_user_model):
    from django.contrib.auth.models import Permission

    client.defaults["HTTP_USER_AGENT"] = "Mozilla/5.0"
    usuario = baker.make(django_user_model, is_active=True, is_staff=True, is_superuser=False)
    usuario.user_permissions.add(
        *Permission.objects.filter(content_type__app_label="falae", content_type__model="pergunta")
    )
    client.force_login(usuario)
    pagina = reverse("admin:falae_pergunta_add")
    assert client.get(pagina).status_code == 403
    usuario.is_superuser = True
    usuario.save(update_fields=["is_superuser"])
    assert client.post(pagina, {"texto": "Como foi o passeio?", "ativa": "on"}).status_code == 302
    pergunta = Pergunta.objects.get(texto="Como foi o passeio?")
    assert pergunta.ativa
    editar = reverse("admin:falae_pergunta_change", args=[pergunta.pk])
    assert client.post(editar, {"texto": "O que você viu no passeio?"}).status_code == 302
    pergunta.refresh_from_db()
    assert not pergunta.ativa and pergunta.texto == "O que você viu no passeio?"


def test_consultas_listagem_admin(client, admin_user):
    client.defaults["HTTP_USER_AGENT"] = "Mozilla/5.0"
    client.force_login(admin_user)
    pagina = reverse("admin:falae_pergunta_changelist")
    Pergunta.objects.all().delete()
    Pergunta.objects.create(texto="O que você viu?")
    client.get(pagina)
    with CaptureQueriesContext(connection) as poucas:
        assert client.get(pagina).status_code == 200
    Pergunta.objects.bulk_create([Pergunta(texto=f"Pergunta {numero}?") for numero in range(15)])
    with CaptureQueriesContext(connection) as muitas:
        assert client.get(pagina).status_code == 200
    assert len(poucas) == len(muitas)


def test_retomada_nao_libera_tarefa_anterior_a_pausa(agenda, fila, envio, relogio):
    lembrete.despachar()
    relogio.return_value += timedelta(minutes=3)
    Piloto.objects.update(aberto_desde=relogio())
    fila.executar()
    envio.assert_not_called()


def test_interrupcao_anterior_ao_envio_libera_reserva(agenda, fila, envio, relogio, monkeypatch):
    relatar = Mock()
    monkeypatch.setattr(despacho, "report_error", relatar)
    envio.side_effect = KeyboardInterrupt
    lembrete.despachar()
    with pytest.raises(KeyboardInterrupt):
        fila.executar()
    relogio.return_value += timedelta(minutes=20)
    lembrete.despachar()
    assert fila.count == 1 and Lembrete.objects.get().estado == Lembrete.Estado.RESERVADO
    relatar.assert_not_called()


def test_esgotamento_avisa_sem_dados_pessoais(agenda, fila, envio, relogio, monkeypatch):
    relatar = Mock()
    monkeypatch.setattr(executor_lembrete, "report_error", relatar)
    envio.side_effect = TelegramTransientError("sendMessage")
    for minutos in (0, 1, 2, 4, 8, 15):
        relogio.return_value += timedelta(minutes=minutos)
        lembrete.despachar()
        fila.executar()
    item = Lembrete.objects.get()
    assert item.estado == Lembrete.Estado.ESGOTADO
    relatar.assert_called_once()
    assert relatar.call_args.args[1] == {"operacao": "enviar_lembrete", "lembrete_id": item.pk}


def test_horario_de_verao_hora_repetida(agenda, relogio, fila, envio):
    agenda.fuso_horario = "America/New_York"
    agenda.dias_semana = [7]
    agenda.manha = time(1, 30)
    agenda.save()
    relogio.return_value = datetime(2034, 11, 5, 5, 30, tzinfo=UTC)
    lembrete.despachar()
    fila.executar()
    relogio.return_value += timedelta(hours=1)
    lembrete.despachar()
    assert not fila.count
    envio.assert_called_once()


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


def test_fuso_invalido_em_outra_agenda_nao_interrompe_o_lote(agenda, fila, envio, fuso_indisponivel, monkeypatch):
    relatar = Mock()
    monkeypatch.setattr(despacho, "report_error", relatar)
    for fuso in ("Brasil/Inexistente", fuso_indisponivel):
        outro = baker.make(VinculoTelegram, participante=participante_ativo(), bloqueado=False)
        PreferenciaLembrete.objects.create(participante=outro.participante, fuso_horario=fuso)
    lembrete.despachar()
    relatar.assert_called_once()
    assert relatar.call_args.args[1] == {"operacao": "despachar_lembretes", "agendas_invalidas": 2}
    assert fila.count == 1
    fila.executar()
    envio.assert_called_once()


def test_nao_envia_durante_pausa_do_piloto(agenda, fila, envio):
    Piloto.objects.update(pausado=True)
    assert lembrete.despachar() == 0
    assert not fila.count


def test_rejeicao_nao_dispara_outro_convite_no_mesmo_periodo(agenda, fila, envio, relogio, admin_user):
    from falae.audio.rejeicao import rejeitar

    lembrete.despachar()
    gravacao = baker.make(
        Audio,
        participante=agenda.participante,
        perfil=agenda.participante.perfis.first(),
        enviado_em=relogio() - timedelta(minutes=15),
        estado=Audio.Estado.DISPONIVEL,
    )
    rejeitar(gravacao, admin_user, "Informações pessoais")
    fila.executar()
    envio.assert_not_called()
