import hashlib
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from falae.audio import armazenamento
from falae.audio.analise import MidiaInvalida, analisar
from falae.lembrete.envio import contexto_audio
from falae.models import Audio, CondicoesParticipacao, EventoTelegram, Marco, Participante, Piloto, VinculoTelegram
from falae.templatetags.tempo_falae import duracao
from project.contrib.telegram import TelegramFileTooLarge

from .bloqueio import transferencia
from .exclusao import solicitar

MARCOS = {
    1_800_000: "Você já contribuiu com meia hora de gravações! Obrigado por dedicar esse tempo ao Falaê.",
    3_600_000: (
        "Você chegou à primeira hora de gravações! "
        "Que tal contar como tem sido a experiência de participar do Falaê?"
    ),
    36_000_000: (
        "Você já gravou 10 horas para o Falaê! Só com as suas contribuições, alcançamos o equivalente "
        "à meta de todo o piloto. Muito obrigado!"
    ),
}
INDISPONIVEL = "Essa gravação foi excluída ou não pôde ser concluída. Envie uma nova mensagem de voz."


class Recusa(ValueError):
    """Orientação que o robô pode apresentar à pessoa que enviou o áudio."""


def verificar_participacao(evento, vinculo, participante, piloto):
    instante = evento.enviado_em.replace(microsecond=0)
    if piloto.pausado or (piloto.aberto_desde and piloto.aberto_desde > instante):
        raise Recusa(
            "A coleta está ou esteve em pausa. Confira o painel e grave outra mensagem quando a coleta estiver aberta."
        )
    if not VinculoTelegram.objects.filter(
        pk=vinculo.pk,
        participante=participante,
        id_usuario_telegram=evento.id_usuario_telegram,
        id_conversa_telegram=evento.id_conversa_telegram,
        criado_em__lte=instante,
        bloqueado=False,
    ).exists():
        raise Recusa("Para enviar uma gravação, confira o vínculo com o Telegram no painel do Falaê.")
    if not participante.pode_contribuir():
        raise Recusa("Confira seu acesso, perfil e aceite no painel do Falaê antes de gravar novamente.")
    obrigatoria = (
        CondicoesParticipacao.objects.filter(exige_aceite=True, publicada_em__lte=timezone.now())
        .order_by("-publicada_em", "-pk")
        .first()
    )
    aceites = participante.aceites.filter(criado_em__lte=instante)
    if obrigatoria:
        aceites = aceites.filter(condicoes__publicada_em__gte=obrigatoria.publicada_em)
    if not aceites.exists():
        raise Recusa("Só podemos receber gravações após o aceite dos combinados. Grave outra mensagem de voz.")
    perfil = participante.perfil_em(instante)
    if perfil is None:
        raise Recusa("Não havia perfil na hora do envio. Confira o perfil no painel e grave outra mensagem.")
    return perfil


def _calcular_hash(caminho: Path) -> str:
    with caminho.open("rb") as arquivo:
        return hashlib.file_digest(arquivo, "sha256").hexdigest()


def _tipo(caminho: Path) -> str:
    with caminho.open("rb") as arquivo:
        cabecalho = arquivo.read(12)
    if cabecalho.startswith(b"OggS"):
        return "audio/ogg"
    if cabecalho.startswith(b"RIFF"):
        return "audio/wav"
    if cabecalho[4:8] == b"ftyp":
        return "audio/mp4"
    return "audio/mpeg"


@transaction.atomic
def _reservar(evento, vinculo, dados):
    participante = Participante.objects.select_for_update().get(pk=vinculo.participante_id)
    perfil = verificar_participacao(evento, vinculo, participante, Piloto.atual())
    anterior = Audio.objects.filter(evento=evento).first()
    if anterior:
        if anterior.estado != Audio.Estado.RESERVADO:
            raise Recusa(INDISPONIVEL)
        if anterior.hash_calculado != dados["hash_calculado"]:
            raise Recusa("O arquivo mudou. Grave e envie outra mensagem de voz.")
        Audio.objects.filter(pk=anterior.pk).update(reservado_em=timezone.now())
        return anterior
    if participante.audios.filter(
        hash_calculado=dados["hash_calculado"], estado__in=[Audio.Estado.RESERVADO, Audio.Estado.DISPONIVEL]
    ).exists():
        raise Recusa("Você já enviou essa gravação. Para continuar, grave outra mensagem de voz.")
    lembrete, pergunta = contexto_audio(evento, vinculo)
    return Audio.objects.create(
        participante=participante,
        evento=evento,
        perfil=perfil,
        enviado_em=evento.enviado_em,
        chave_arquivo=secrets.token_hex(32),
        lembrete=lembrete,
        pergunta_original=pergunta,
        **dados,
    )


@transaction.atomic
def _publicar(evento, vinculo, gravacao):
    from falae.robo import confirmar_audio

    piloto = Piloto.objects.select_for_update().get(pk=Piloto.atual().pk)
    participante = Participante.objects.select_for_update().get(pk=vinculo.participante_id)
    verificar_participacao(evento, vinculo, participante, piloto)
    total = participante.audios.disponiveis().aggregate(ms=Sum("duracao_ms", default=0))["ms"] + gravacao.duracao_ms
    texto = (
        f"Gravação recebida: {duracao(gravacao.duracao_ms)}. "
        f"Seu total disponível: {duracao(total)} (horas:minutos:segundos)."
    )
    for limite, mensagem in MARCOS.items():
        if total - gravacao.duracao_ms < limite <= total:
            _, novo = Marco.objects.get_or_create(participante=participante, limite_ms=limite)
            if novo:
                texto += f"\n\n{mensagem}"
    if not Audio.objects.filter(pk=gravacao.pk, estado=Audio.Estado.RESERVADO).update(
        estado=Audio.Estado.DISPONIVEL, disponibilizado_em=timezone.now(), mensagem_confirmacao=texto
    ):
        raise Recusa(INDISPONIVEL)
    confirmar_audio(evento, texto)
    return texto


def _transferir(evento, vinculo, arquivo_id):
    from falae import robo

    participante = Participante.objects.get(pk=vinculo.participante_id)
    gravacao = Audio.objects.filter(evento=evento).first()
    if gravacao:
        if gravacao.participante_id != participante.pk or gravacao.estado not in [
            Audio.Estado.RESERVADO,
            Audio.Estado.DISPONIVEL,
        ]:
            raise Recusa(INDISPONIVEL)
        if gravacao.estado == Audio.Estado.DISPONIVEL:
            return gravacao.mensagem_confirmacao
    try:
        verificar_participacao(evento, vinculo, participante, Piloto.atual())
        with TemporaryDirectory() as pasta:
            caminho = Path(pasta) / "voz"
            try:
                robo.bot().download_file(arquivo_id, caminho)
            except TelegramFileTooLarge:
                raise Recusa(
                    "O arquivo é grande demais. Grave outra mensagem de voz mais curta, de 30 segundos a 3 minutos."
                ) from None
            try:
                analise = analisar(caminho)
            except MidiaInvalida:
                raise Recusa("Não conseguimos ler seu áudio. Pode gravar e enviar novamente?") from None
            if analise.motivo:
                raise Recusa(analise.motivo)
            dados = dict(
                duracao_ms=analise.duracao_ms,
                tamanho_bytes=caminho.stat().st_size,
                hash_calculado=_calcular_hash(caminho),
                tipo_midia=_tipo(caminho),
            )
            gravacao = _reservar(evento, vinculo, dados)
            armazenamento.armazenar(gravacao.chave_arquivo, caminho)
        return _publicar(evento, vinculo, gravacao)
    except Recusa:
        if gravacao:
            solicitar(participante, gravacao.pk, reservas=True)
        raise


def receber(evento: EventoTelegram, vinculo: VinculoTelegram, arquivo_id: str) -> str:
    """Processa voz direta já triada pelo robô. Só recusas geram ValueError."""
    with transferencia(evento.pk) as adquirido:
        if not adquirido:
            raise RuntimeError("Evento em processamento.")
        try:
            return _transferir(evento, vinculo, arquivo_id)
        except Recusa:
            raise
        except ValueError:
            raise RuntimeError("Erro ao processar a gravação.") from None
