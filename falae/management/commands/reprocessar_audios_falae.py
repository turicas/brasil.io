from cryptography.fernet import InvalidToken
from django.core.management.base import CommandError
from django.db import OperationalError, transaction
from django.db.models import Q
from django.utils import timezone
from redis.exceptions import RedisError

from falae import robo
from falae.audio.recepcao import Recusa, verificar_participacao
from falae.fila import LIMITE
from falae.management.comando import ComandoFalae
from falae.models import Audio, ConversaTelegram, EventoTelegram, Piloto
from falae.robo import tarefa
from falae.robo.bloqueio import reservar_entrega
from falae.robo.protecao import decifrar, id_robo
from falae.robo.resposta import falha_de_voz_ativa, vinculo_voz

Resultado = EventoTelegram.Resultado


def candidatas():
    agora = timezone.now()
    return (
        EventoTelegram.objects.filter(
            Q(proxima_tentativa_em__isnull=True) | Q(proxima_tentativa_em__lte=agora),
            robo=id_robo(),
            direcao=EventoTelegram.Direcao.ENTRADA,
            tipo=EventoTelegram.Tipo.VOZ,
            resultado=Resultado.RECUPERAVEL,
            recebido_em__gt=agora - tarefa.VALIDADE_VOZ,
            edicao=False,
            id_usuario_telegram__isnull=False,
            id_conversa_telegram__isnull=False,
        )
        .exclude(id_arquivo_cifrado="")
        .order_by("pk")
    )


@transaction.atomic
def selecionar(pk: int, usuario: int, simular: bool) -> bool:
    """Só devolve à fila a entrada original, nunca o aviso de falha ou a confirmação."""
    eventos = candidatas()
    conversas = ConversaTelegram.objects.filter(id_usuario_telegram=usuario)
    if not simular:
        reservar_entrega(usuario)
        conversas = conversas.select_for_update(skip_locked=True)
        eventos = eventos.select_for_update(skip_locked=True)
    conversa = conversas.first()
    if not conversa:
        return False
    entrada = eventos.filter(pk=pk, id_usuario_telegram=usuario).first()
    if not entrada or not falha_de_voz_ativa(entrada, conversa):
        return False
    vinculo = vinculo_voz(entrada)
    if not vinculo:
        return False
    try:
        verificar_participacao(entrada, vinculo, vinculo.participante, Piloto.atual())
        decifrar(entrada.id_arquivo_cifrado)
    except (Recusa, InvalidToken):
        return False
    if Audio.objects.filter(evento=entrada).exclude(participante_id=vinculo.participante_id).exists():
        return False
    if simular:
        return True
    entrada.resultado = Resultado.PENDENTE
    entrada.tentativas = 0
    entrada.motivo = "Reprocessamento manual"
    entrada.proxima_tentativa_em = None
    entrada.alterado_em = timezone.now()
    entrada.save(update_fields=["resultado", "tentativas", "motivo", "proxima_tentativa_em", "alterado_em"])
    return True


class Command(ComandoFalae):
    help = "Enfileira até 50 mensagens de voz com falha recuperável nos últimos sete dias, após corrigir a causa."
    retomada = "Confira a fila falae e repita a simulação com --dry-run. O despacho retoma entradas pendentes."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Lista os IDs internos elegíveis sem alterar eventos ou enviar tarefas.",
        )
        parser.add_argument(
            "--evento", type=int, help="Restringe a operação ao ID interno do evento de entrada indicado pelo alerta."
        )

    def handle(self, *args, **options):
        if not robo.configurado():
            raise CommandError("Configure o robô do Falaê antes de selecionar as gravações.")
        simular = options["dry_run"]
        eventos = candidatas()
        if options["evento"] is not None:
            eventos = eventos.filter(pk=options["evento"])
        total = 0
        # O mesmo evento que falhar novamente só poderá voltar em outra execução do comando.
        for pk, usuario in eventos.values_list("pk", "id_usuario_telegram").iterator(chunk_size=tarefa.LOTE):
            if not simular:
                try:
                    if robo.fila("falae").count >= LIMITE:
                        raise CommandError(f"Sem espaço na fila falae. Enfileirados: {total}.")
                except (ConnectionError, TimeoutError, RedisError):
                    raise CommandError(f"Não foi possível consultar a fila falae. Enfileirados: {total}.") from None
            try:
                if not selecionar(pk, usuario, simular):
                    continue
            except OperationalError as erro:
                raise CommandError(f"Falha ao reservar o evento {pk}. Enfileirados: {total}. {self.retomada}") from erro
            if simular:
                self.stdout.write(f"Evento: {pk}")
            elif not tarefa.enfileirar(pk):
                raise CommandError(
                    f"Falha ao enviar o evento {pk} à fila falae. Enfileirados: {total}. {self.retomada}"
                )
            total += 1
            if total == tarefa.LOTE:
                break
        self.stdout.write(f'{"Elegíveis" if simular else "Enfileirados"}: {total}')
