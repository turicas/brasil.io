from django.core.management.base import CommandError
from django.db import OperationalError

from falae.expurgo import expurgar
from falae.management.comando import ComandoFalae


class Command(ComandoFalae):
    retomada = "Repita a simulação para o mesmo alvo sem --confirmar e confira as exclusões pendentes."
    help = "Simula ou executa a exclusão integral do Falaê após verificação da titularidade pela equipe."

    def add_arguments(self, parser):
        parser.add_argument("tipo", choices=("usuario", "telegram"))
        parser.add_argument("identificador", type=int, help="ID da conta do Brasil.IO ou ID do Telegram sem vínculo.")
        parser.add_argument(
            "--confirmar", metavar="EXCLUIR:tipo:ID", help="Confirma o alvo verificado e aplica a exclusão."
        )

    def handle(self, *args, **options):
        tipo = options["tipo"]
        identificador = options["identificador"]
        if not 0 < identificador < 2**63:
            raise CommandError("Informe um ID numérico positivo válido.")
        confirmar = options["confirmar"] is not None
        if confirmar and options["confirmar"] != f"EXCLUIR:{tipo}:{identificador}":
            raise CommandError("A confirmação não corresponde ao alvo. Nenhuma alteração feita.")
        try:
            resumo = expurgar(tipo, identificador, confirmar=confirmar)
        except OperationalError as erro:
            raise CommandError("Falha no banco. Confira as pendências e repita a simulação.") from erro
        totais = (
            f"Convite: {'sim' if resumo.convite else 'não'}. Participante: {'sim' if resumo.participante else 'não'}. "
            f"Gravações: {resumo.gravacoes}. Arquivos a remover: {resumo.arquivos}. "
            f"Eventos: {resumo.eventos}. Tarefas em curso: {resumo.em_curso}."
        )
        if not confirmar:
            return f"Simulação. {totais} Nenhuma alteração feita."
        if resumo.arquivos or resumo.em_curso:
            # O erro só pode sair depois do commit que revoga o acesso e agenda a remoção.
            raise CommandError(f"Exclusão pendente. {totais} Confira as tarefas e repita o comando após a conclusão.")
        return f"Exclusão concluída. {totais}"
