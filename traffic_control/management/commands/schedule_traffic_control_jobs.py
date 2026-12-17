from datetime import timedelta

import django_rq
from cached_property import cached_property
from django.core.management.base import BaseCommand
from django.utils import timezone

from traffic_control import tasks


class Command(BaseCommand):
    help = "Schedule recurrent traffic control jobs"

    @cached_property
    def scheduler(self):
        return django_rq.get_scheduler("default")

    def schedule(self, func, interval, scheduled_time):
        job = self.scheduler.schedule(
            scheduled_time=scheduled_time,
            func=func,
            interval=interval,
            repeat=None,
        )
        print(f"Task {func.__name__} scheduled as {job}")

    def handle(self, *args, **kwargs):
        tarefas = (
            (tasks.persist_blocked_requests_task, 300),
            (tasks.update_blocked_ips_task, 3600),
            (tasks.deactivate_abusive_users_task, 3600),
        )
        nomes = {f"{func.__module__}.{func.__qualname__}" for func, _ in tarefas}

        # O rq-scheduler compartilha a agenda entre todas as filas do mesmo banco Redis.
        for job in self.scheduler.get_jobs():
            if (
                job.origin == self.scheduler.queue_name
                and "interval" in job.meta
                and "repeat" not in job.meta
                and job.func_name in nomes
            ):
                self.scheduler.cancel(job)

        # Adia 5min para dar margem ao restart de worker/scheduler. Sem isso, workers ainda com `tasks` da versão
        # anterior podem pegar um job recém-criado e quebrar.
        primeira_execucao = timezone.now() + timedelta(minutes=5)
        for func, interval in tarefas:
            self.schedule(func, interval, primeira_execucao)
