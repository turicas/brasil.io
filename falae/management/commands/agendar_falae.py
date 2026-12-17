from datetime import timedelta

import django_rq
from django.core.management.base import CommandError
from django.utils import timezone
from rq.job import Job

from falae.despacho import executar
from falae.management.comando import ComandoFalae

IDENTIFICADOR = "falae-despacho"


class Command(ComandoFalae):
    retomada = "Confira a agenda com verificar_falae rq. Repita o comando sem --executar para instalar a agenda ou com --executar para retomar as pendências."
    help = "Agenda o despacho de pendências do Falaê a cada minuto."

    def add_arguments(self, parser):
        parser.add_argument("--executar", action="store_true", help="Executa um ciclo agora, sem alterar a agenda.")

    def handle(self, *args, **options):
        if options["executar"]:
            resultados = executar()
            for nome, resultado in resultados.items():
                aviso = "" if resultado["ok"] else " (falha)"
                self.stdout.write(f"{nome}: {resultado['enfileiradas']}{aviso}")
            if not all(item["ok"] for item in resultados.values()):
                raise CommandError("Falha em uma ou mais operações do Falaê.")
            return

        agenda = django_rq.get_scheduler("falae")
        chave = Job.key_for(IDENTIFICADOR)
        if IDENTIFICADOR in agenda and agenda.connection.exists(chave):
            tarefa = Job.fetch(IDENTIFICADOR, connection=agenda.connection)
            if tarefa.func_name != "falae.despacho.executar" or tarefa.origin not in ("default", "falae"):
                raise CommandError("O identificador do despacho pertence a outra tarefa. Confira a agenda do RQ.")
            if tarefa.origin == "default":
                # A agenda é compartilhada. Preservar o ID e o horário evita duplicar a recorrência.
                agenda.connection.hset(chave, "origin", "falae")
                self.stdout.write("Despacho transferido para a fila falae.")
            else:
                self.stdout.write("O despacho do Falaê já está agendado.")
            return

        # Como no controle de tráfego, dá tempo para os workers receberem a nova versão.
        agenda.schedule(
            scheduled_time=timezone.now() + timedelta(minutes=5), func=executar, interval=60, id=IDENTIFICADOR
        )
        self.stdout.write("Despacho do Falaê agendado a cada minuto.")
