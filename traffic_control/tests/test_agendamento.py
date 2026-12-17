from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.utils import timezone


class Agendador:
    queue_name = "default"

    def __init__(self, jobs):
        self.jobs = jobs

    def get_jobs(self):
        return iter(self.jobs.copy())

    def cancel(self, job):
        self.jobs.remove(job)

    def schedule(self, *, func, interval, scheduled_time, repeat):
        job = SimpleNamespace(
            origin=self.queue_name,
            func_name=f"{func.__module__}.{func.__qualname__}",
            meta={"interval": interval},
            scheduled_time=scheduled_time,
        )
        if repeat is not None:
            job.meta["repeat"] = repeat
        self.jobs.append(job)
        return job


@pytest.mark.parametrize("com_terceiros", [False, True], ids=["vazio", "com_terceiros"])
def test_reinstala_apenas_as_tarefas_do_controle_de_trafego(com_terceiros):
    inicio = timezone.now()
    terceiros = []
    if com_terceiros:
        for fila, nome, meta in (
            ("default", "outra_app.tasks.update_blocked_ips_task", {"interval": 60}),
            ("default", "traffic_control.tasks.outra_tarefa", {"interval": 60}),
            ("outra_fila", "traffic_control.tasks.update_blocked_ips_task", {"interval": 3600}),
            ("default", "traffic_control.tasks.update_blocked_ips_task", {}),
            ("default", "traffic_control.tasks.update_blocked_ips_task", {"interval": 60, "repeat": 2}),
        ):
            terceiros.append(SimpleNamespace(origin=fila, func_name=nome, meta=meta, scheduled_time=inicio))
    agendador = Agendador(deepcopy(terceiros))

    for agora in (inicio, inicio + timedelta(minutes=1)):
        with patch("django_rq.get_scheduler", return_value=agendador), patch(
            "django.utils.timezone.now", return_value=agora
        ):
            call_command("schedule_traffic_control_jobs")

        for job in terceiros:
            assert job in agendador.jobs
        proprios = [job for job in agendador.jobs if job not in terceiros]
        assert sorted((job.func_name, job.meta["interval"]) for job in proprios) == [
            ("traffic_control.tasks.deactivate_abusive_users_task", 3600),
            ("traffic_control.tasks.persist_blocked_requests_task", 300),
            ("traffic_control.tasks.update_blocked_ips_task", 3600),
        ]
        for job in proprios:
            assert job.origin == "default"
            assert job.scheduled_time == agora + timedelta(minutes=5)
            assert "repeat" not in job.meta
