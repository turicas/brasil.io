from django.core.management.base import BaseCommand, CommandError


class ComandoFalae(BaseCommand):
    retomada: str

    def execute(self, *args, **options):
        try:
            return super().execute(*args, **options)
        except KeyboardInterrupt:
            raise CommandError(f"Operação interrompida. {self.retomada}", returncode=130) from None
