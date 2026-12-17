from urllib.parse import urlsplit

from django.conf import settings
from django.core.management.base import CommandError

from falae import robo
from falae.management.comando import ComandoFalae
from project.contrib.telegram import ALLOWED_UPDATES, TelegramAPIError

COMANDOS = [
    {"command": "start", "description": "Iniciar ou rever as instruções do Falaê"},
    {"command": "ajuda", "description": "Consultar regras e acessar o painel"},
]


class Command(ComandoFalae):
    retomada = "Confira o menu e a rota com configurar_robo_falae --conferir antes de repetir a configuração."
    help = "Confere o nome, registra os comandos e configura a entrega de mensagens do Falaê."

    def add_arguments(self, parser):
        parser.add_argument(
            "--conferir", action="store_true", help="Somente verificar a configuração atual na Bot API."
        )

    def handle(self, *args, **options):
        if not robo.configurado():
            raise CommandError(
                "Confira o nome sem @, o token da Bot API e o segredo exclusivo do webhook (32 a 256 caracteres: letras, números, _ e -)."
            )
        try:
            base = urlsplit(settings.FALAE_URL)
            if (
                base.scheme != "https"
                or not base.hostname
                or base.username
                or base.password
                or base.query
                or base.fragment
                or base.path != "/falae/"
            ):
                raise ValueError
            endereco = robo.endereco("webhook")
            cliente = robo.bot()
            nome = cliente.me["username"]
            if nome != settings.FALAE_TELEGRAM_BOT_USERNAME:
                raise CommandError(
                    "FALAE_TELEGRAM_BOT_USERNAME difere do username de getMe. Nenhuma alteração aplicada."
                )
            if not options["conferir"]:
                cliente.set_commands(COMANDOS)
                cliente.setup_webhook(endereco, secret_token=settings.FALAE_TELEGRAM_WEBHOOK_TOKEN)
            info = cliente.webhook_info()
            if info.get("url") != endereco:
                raise CommandError("A rota HTTPS registrada difere da configuração local.")
            eventos = info.get("allowed_updates")
            if (
                not isinstance(eventos, list)
                or not all(isinstance(item, str) for item in eventos)
                or set(eventos) != set(ALLOWED_UPDATES)
            ):
                raise CommandError(
                    "Confira os eventos do webhook. Registre novamente os tipos de atualização do Falaê."
                )
            if [item.get("command") for item in cliente.commands()] != ["start", "ajuda"]:
                raise CommandError("O menu registrado difere de /start e /ajuda.")
        except ValueError:
            raise CommandError("Confira FALAE_URL: use https://dominio/falae/ sem credenciais ou parâmetros.") from None
        except TelegramAPIError:
            raise CommandError("A Bot API não confirmou a operação. Confira as credenciais e a conexão.") from None
        self.stdout.write(f"@{nome}: rota HTTPS em {base.hostname} conferida. Comandos: /start e /ajuda.")
