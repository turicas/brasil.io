from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import django_rq
import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone
from django_rq.settings import QUEUES
from model_bakery import baker
from rq import SimpleWorker

from falae import despacho, lembrete, robo
from falae.models import Audio, EventoTelegram, Lembrete, VinculoTelegram
from falae.tests.apoio import participante_ativo
from falae.tests.test_conversa import redis_isolado  # noqa: F401


@pytest.fixture
def configurado(settings):
    settings.FALAE_TELEGRAM_BOT_TOKEN = "token-ficticio"
    settings.FALAE_TELEGRAM_WEBHOOK_TOKEN = "x" * 32
    settings.FALAE_TELEGRAM_BOT_USERNAME = "teste_bot"


@pytest.mark.django_db
def test_manual_sem_telegram_expurga_e_recupera_exclusoes_sem_enviar(settings, monkeypatch, capsys):
    settings.FALAE_TELEGRAM_BOT_TOKEN = ""
    recuperar = Mock(return_value=2)
    monkeypatch.setattr(despacho, "recuperar", recuperar)
    monkeypatch.setattr(robo, "fila", pytest.fail)
    monkeypatch.setattr(robo, "bot", pytest.fail)
    agora = timezone.now()
    vencido = baker.make(
        EventoTelegram,
        recebido_em=agora - timedelta(days=1),
        tipo=EventoTelegram.Tipo.AJUDA,
        direcao=EventoTelegram.Direcao.SAIDA,
        conteudo_temporario_cifrado="cifra",
    )
    vigente = baker.make(
        EventoTelegram,
        recebido_em=agora - timedelta(minutes=2),
        tipo=EventoTelegram.Tipo.AJUDA,
        direcao=EventoTelegram.Direcao.SAIDA,
        conteudo_temporario_cifrado="cifra",
    )
    monkeypatch.setattr(lembrete, "despachar", pytest.fail)
    monkeypatch.setattr(django_rq, "get_scheduler", pytest.fail)
    call_command("agendar_falae", "--executar")
    recuperar.assert_called_once_with()
    vencido.refresh_from_db()
    vigente.refresh_from_db()
    assert not vencido.conteudo_temporario_cifrado and vencido.resultado == EventoTelegram.Resultado.SUPRIMIDO
    assert vigente.conteudo_temporario_cifrado and vigente.resultado == EventoTelegram.Resultado.PENDENTE
    assert "audio.recuperar: 2" in capsys.readouterr().out


def test_falhas_independentes_sem_expor_conteudo(configurado, monkeypatch, capsys):
    recados = Mock(return_value=3)
    monkeypatch.setattr(robo, "recuperar", Mock(side_effect=ValueError("segredo")))
    monkeypatch.setattr(despacho, "recuperar", Mock(side_effect=RuntimeError("conversa")))
    monkeypatch.setattr(lembrete, "despachar", recados)
    despacho.executar()
    recados.assert_called_once_with()
    erros = capsys.readouterr().err
    assert "robo.recuperar" in erros and "audio.recuperar" in erros
    assert "segredo" not in erros and "conversa" not in erros


@pytest.mark.usefixtures("redis_isolado")
@pytest.mark.parametrize("terceiro", [False, True])
def test_instalacao_preserva_agendamentos(terceiro, monkeypatch):
    agenda = django_rq.get_scheduler("default")
    agora = timezone.now()
    if terceiro:
        outro = agenda.schedule(agora + timedelta(hours=1), "outra_app.tarefa", interval=120)
        original = agenda.connection.hgetall(outro.key)
        horario = agenda.connection.zscore(agenda.scheduled_jobs_key, outro.id)
    for rodada in range(2):
        monkeypatch.setattr(timezone, "now", Mock(return_value=agora + timedelta(minutes=rodada)))
        call_command("schedule_traffic_control_jobs")
        call_command("agendar_falae")
        tarefas = list(agenda.get_jobs(with_times=True))
        if terceiro:
            assert agenda.connection.hgetall(outro.key) == original
            assert agenda.connection.zscore(agenda.scheduled_jobs_key, outro.id) == horario
            tarefas = [(job, data) for job, data in tarefas if job.id != outro.id]
        assert sorted((job.func_name, job.meta["interval"]) for job, _ in tarefas) == [
            ("falae.despacho.executar", 60),
            ("traffic_control.tasks.deactivate_abusive_users_task", 3600),
            ("traffic_control.tasks.persist_blocked_requests_task", 300),
            ("traffic_control.tasks.update_blocked_ips_task", 3600),
        ]
        assert all(
            job.origin == ("falae" if job.id == "falae-despacho" else "default") and "repeat" not in job.meta
            for job, _ in tarefas
        )
        ciclo = next((job.id, data) for job, data in tarefas if job.func_name == "falae.despacho.executar")
        if rodada == 0:
            primeira = ciclo
        else:
            assert ciclo == primeira


@pytest.mark.django_db
@pytest.mark.usefixtures("redis_isolado")
def test_agendador_e_worker_enfileiram_as_tres_pendencias(configurado, monkeypatch):
    monkeypatch.setitem(QUEUES["falae"], "ASYNC", True)
    agora = datetime(2034, 1, 2, 12, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: agora)
    participante = participante_ativo()
    vinculo = baker.make(VinculoTelegram, participante=participante, bloqueado=False)
    lembrete.ativar(vinculo, "America/Sao_Paulo")
    evento = baker.make(EventoTelegram, tipo=EventoTelegram.Tipo.TEXTO, recebido_em=agora - timedelta(minutes=2))
    gravacao = baker.make(
        Audio,
        participante=participante,
        perfil=participante.perfis.get(),
        evento=baker.make(EventoTelegram, resultado=EventoTelegram.Resultado.PROCESSADO),
        estado=Audio.Estado.EXCLUSAO_PENDENTE,
        proxima_tentativa_exclusao_em=agora,
    )
    call_command("agendar_falae")
    agenda = django_rq.get_scheduler("default")
    fila = django_rq.get_queue("falae")
    (ciclo,) = agenda.get_jobs()
    agenda.connection.zadd(agenda.scheduled_jobs_key, {ciclo.id: 0})
    agenda.enqueue_jobs()
    assert fila.job_ids == [ciclo.id]
    assert ciclo in agenda
    worker = SimpleWorker([fila], connection=fila.connection)
    assert worker.work(burst=True, max_jobs=1)
    assert ciclo.is_finished
    assert not django_rq.get_queue("default").jobs
    assert [(job.func_name, job.args) for job in fila.jobs] == [("falae.audio.exclusao.remover", (gravacao.pk,))]
    assert [(job.func_name, job.args) for job in robo.fila().jobs] == [
        ("falae.robo.tarefa.processar", (evento.pk,)),
        ("falae.lembrete.envio.enviar", (Lembrete.objects.get().pk,)),
    ]


@pytest.mark.django_db
def test_comando_preserva_contagem_parcial(configurado, monkeypatch, capsys):
    fila = Mock(count=0)
    fila.enqueue.side_effect = [None, ConnectionError("segredo")]
    monkeypatch.setattr(django_rq, "get_queue", lambda *args, **kwargs: fila)
    baker.make(
        EventoTelegram, recebido_em=timezone.now() - timedelta(minutes=2), tipo=EventoTelegram.Tipo.TEXTO, _quantity=2
    )
    monkeypatch.setattr(despacho, "recuperar", Mock(return_value=3))
    monkeypatch.setattr(lembrete, "despachar", Mock(return_value=4))
    with pytest.raises(CommandError, match="Falha"):
        call_command("agendar_falae", "--executar")
    saida = capsys.readouterr()
    assert "robo.recuperar: 1 (falha)" in saida.out
    assert "audio.recuperar: 3" in saida.out and "lembrete.despachar: 4" in saida.out
    assert "segredo" not in saida.out + saida.err
    assert EventoTelegram.objects.filter(resultado=EventoTelegram.Resultado.PENDENTE).count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize("cheia", ["falae", "telegram"])
def test_limites_independentes(configurado, monkeypatch, cheia, capsys):
    filas = {nome: Mock(count=500 if nome == cheia else 0) for nome in ("telegram", "falae")}
    monkeypatch.setattr(django_rq, "get_queue", lambda nome, **kwargs: filas[nome])
    call_command("agendar_falae", "--executar")
    assert "saturada" not in capsys.readouterr().err
    agora = timezone.now()
    for tipo in (EventoTelegram.Tipo.VOZ, EventoTelegram.Tipo.TEXTO):
        baker.make(EventoTelegram, tipo=tipo, recebido_em=agora - timedelta(minutes=2))
    incerto = baker.make(
        EventoTelegram,
        tipo=EventoTelegram.Tipo.TEXTO,
        direcao=EventoTelegram.Direcao.SAIDA,
        resultado=EventoTelegram.Resultado.ENVIANDO,
        alterado_em=agora - timedelta(minutes=20),
    )
    with pytest.raises(CommandError, match="Falha"):
        call_command("agendar_falae", "--executar")
    incerto.refresh_from_db()
    assert incerto.resultado == EventoTelegram.Resultado.INCERTO
    saida = capsys.readouterr()
    assert "saturada" in saida.err and cheia in saida.err
    assert "robo.recuperar: 1 (falha)" in saida.out
    filas[cheia].enqueue.assert_not_called()
    assert sum(fila.enqueue.call_count for fila in filas.values()) == 1
    filas[cheia].count = 0
    call_command("agendar_falae", "--executar")
    filas[cheia].enqueue.assert_called_once()


@pytest.mark.usefixtures("redis_isolado")
def test_migra_agenda_anterior_sem_mudar_horario():
    from falae.despacho import executar

    agenda = django_rq.get_scheduler("default")
    antigo = agenda.schedule(timezone.now(), executar, interval=60, id="falae-despacho")
    antes = agenda.connection.zscore(agenda.scheduled_jobs_key, antigo.id)
    call_command("agendar_falae")
    (novo,) = agenda.get_jobs()
    assert novo.origin == "falae" and novo.id == antigo.id
    assert agenda.connection.zscore(agenda.scheduled_jobs_key, novo.id) == antes
