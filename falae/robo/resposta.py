import secrets

from django.db import transaction
from django.utils import timezone

from falae import lembrete, robo
from falae.models import (
    Audio,
    ConversaTelegram,
    EventoTelegram,
    Participante,
    Piloto,
    SolicitacaoVinculo,
    VinculoTelegram,
)
from falae.models.conversa import Tipo

from . import texto
from .bloqueio import reservar_entrega
from .protecao import calcular_hmac, cifrar, decifrar, id_robo, limpar
from .tarefa import VALIDADE_BOTAO, Resultado, finalizar


def suspender(conversa: ConversaTelegram, instante):
    conversa.bloqueado = True
    conversa.bloqueada_em = instante
    conversa.save()
    vinculo = (
        VinculoTelegram.objects.select_for_update().filter(id_usuario_telegram=conversa.id_usuario_telegram).first()
    )
    if vinculo and not vinculo.bloqueado:
        vinculo.bloqueado = True
        vinculo.save(update_fields=["bloqueado"])
        lembrete.pausar(vinculo)


def saida(
    conversa: ConversaTelegram,
    tipo: Tipo,
    conteudo: str,
    chave: str,
    entrada: EventoTelegram | None = None,
    motivo: str = "",
    pedido: SolicitacaoVinculo | None = None,
) -> EventoTelegram:
    agora = timezone.now()
    if tipo == Tipo.SUGESTAO:
        conteudo_temporario_cifrado = (
            entrada.conteudo_temporario_cifrado if entrada and entrada.recebido_em + VALIDADE_BOTAO > agora else ""
        )
    else:
        conteudo_temporario_cifrado = cifrar(conteudo)
    return EventoTelegram.objects.create(
        robo=id_robo(),
        id_usuario_telegram=conversa.id_usuario_telegram,
        id_conversa_telegram=conversa.id_conversa_telegram,
        tipo=tipo,
        chave_idempotencia=chave,
        evento_origem=entrada,
        direcao=EventoTelegram.Direcao.SAIDA,
        recebido_em=agora,
        id_mensagem_respondida=entrada.id_mensagem_telegram if entrada and entrada.tipo != Tipo.PEDIR_IDEIA else None,
        eh_orientacao=bool(motivo),
        motivo=limpar(motivo)[:250],
        solicitacao_vinculo=pedido,
        conteudo_temporario_cifrado=conteudo_temporario_cifrado,
    )


def codigo(entrada: EventoTelegram, pedido: SolicitacaoVinculo | None) -> tuple[Tipo, str, str]:
    if (
        not pedido
        or not pedido.vigente()
        or pedido.usada_em
        or pedido.hmac_codigo
        or pedido.id_usuario_telegram not in (None, entrada.id_usuario_telegram)
        or pedido.id_conversa_telegram not in (None, entrada.id_conversa_telegram)
        or VinculoTelegram.objects.filter(participante=pedido.participante).exists()
        or not pedido.participante.pode_contribuir()
    ):
        return Tipo.ORIENTACAO, "", "Link inválido, já usado ou vencido. Gere outro no painel do Falaê."
    senha = f"{secrets.randbelow(1_000_000):06d}"
    pedido.usada_em = entrada.recebido_em
    pedido.id_usuario_telegram = entrada.id_usuario_telegram
    pedido.id_conversa_telegram = entrada.id_conversa_telegram
    pedido.token_cifrado = ""
    pedido.hmac_codigo = calcular_hmac(str(pedido.pk), senha)
    pedido.save()
    return Tipo.CODIGO, f"Digite {senha} no painel do Falaê antes que o link expire. Não compartilhe esse código.", ""


def orientacao(
    entrada: EventoTelegram, vinculo: VinculoTelegram | None, pedido: SolicitacaoVinculo | None
) -> tuple[Tipo, str, str]:
    pausado = Piloto.atual().pausado
    if entrada.tipo == Tipo.AJUDA:
        aviso = "A coleta do Falaê está em pausa.\n" if pausado else ""
        return Tipo.AJUDA, aviso + texto.ajuda(), ""
    if pausado:
        return (
            Tipo.PAUSA,
            "A coleta do Falaê está em pausa. Você ainda pode consultar e excluir seus áudios no painel.",
            "" if entrada.tipo in (Tipo.INICIO, Tipo.VINCULAR) else "Coleta em pausa.",
        )
    if entrada.tipo in (Tipo.INICIO, Tipo.VINCULAR):
        if vinculo:
            return Tipo.INSTRUCOES, texto.instrucoes(), ""
        if entrada.tipo == Tipo.INICIO:
            return Tipo.APRESENTACAO, texto.introducao(), ""
        return codigo(entrada, pedido)
    if entrada.tipo == Tipo.ENCAMINHADA:
        return Tipo.ORIENTACAO, "", "Não aceitamos mensagens encaminhadas ou enviadas por outro robô."
    if entrada.tipo == Tipo.VOZ:
        return (
            Tipo.ORIENTACAO,
            "",
            f'Antes de gravar, confira sua participação e o vínculo no painel: {robo.endereco("inicio")}.',
        )
    if entrada.tipo == Tipo.TEXTO:
        return Tipo.ORIENTACAO, "", "Não entendi a mensagem."
    return Tipo.ORIENTACAO, "", "Não aceitamos esse tipo de mídia."


def vinculo_voz(entrada: EventoTelegram) -> VinculoTelegram | None:
    if not entrada.enviado_em:
        return None
    vinculo = VinculoTelegram.objects.filter(
        id_usuario_telegram=entrada.id_usuario_telegram,
        id_conversa_telegram=entrada.id_conversa_telegram,
        bloqueado=False,
        criado_em__lte=entrada.enviado_em,
    ).first()
    piloto = Piloto.atual()
    if (
        not vinculo
        or not vinculo.participante.pode_contribuir()
        or (piloto.aberto_desde and piloto.aberto_desde > entrada.enviado_em)
    ):
        return None
    return vinculo


def falha_de_voz_ativa(entrada: EventoTelegram, conversa: ConversaTelegram) -> bool:
    return (
        not conversa.expurgo_pendente
        and not conversa.bloqueado
        and (not conversa.bloqueada_em or entrada.recebido_em > conversa.bloqueada_em)
        and conversa.id_conversa_telegram == entrada.id_conversa_telegram
        and entrada.resultado in (Resultado.FALHA, Resultado.RECUPERAVEL)
        and not Audio.objects.filter(evento=entrada).exclude(estado=Audio.Estado.RESERVADO).exists()
    )


def cabe_aviso(entrada: EventoTelegram, conversa: ConversaTelegram) -> bool:
    return falha_de_voz_ativa(entrada, conversa) and vinculo_voz(entrada) is not None


def avisar_falha_audio(entrada: EventoTelegram) -> EventoTelegram | None:
    conversa = ConversaTelegram.objects.filter(id_usuario_telegram=entrada.id_usuario_telegram).first()
    if not conversa or not cabe_aviso(entrada, conversa) or entrada.respostas.exists():
        return None
    orientacao = (
        "Não precisa reenviar agora. A equipe pode tentar recuperar a gravação por até sete dias após o envio."
        if entrada.resultado == Resultado.RECUPERAVEL
        else "Você pode tentar novamente mais tarde."
    )
    return saida(
        conversa,
        Tipo.FALHA_AUDIO,
        "Não conseguimos processar seu áudio por causa de um problema no nosso sistema. "
        f"Já avisamos a equipe. {orientacao}",
        f"falha_audio:{entrada.pk}",
        entrada,
        entrada.motivo,
    )


def voz(entrada: EventoTelegram) -> tuple[Tipo, str, str] | None:
    from falae.audio.recepcao import Recusa, receber

    if not entrada.id_arquivo_cifrado or not (vinculo := vinculo_voz(entrada)):
        return None
    arquivo = decifrar(entrada.id_arquivo_cifrado)
    try:
        mensagem = receber(entrada, vinculo, arquivo)
    except Recusa as erro:
        return Tipo.ORIENTACAO, "", str(erro)
    return Tipo.CONFIRMACAO, mensagem, ""


@transaction.atomic
def reservar_confirmacao(entrada: EventoTelegram, mensagem: str) -> EventoTelegram | None:
    reservar_entrega(entrada.id_usuario_telegram)
    if not EventoTelegram.objects.filter(pk=entrada.pk).exists():
        return None
    conversa, _ = ConversaTelegram.objects.select_for_update().get_or_create(
        id_usuario_telegram=entrada.id_usuario_telegram, defaults={"id_conversa_telegram": entrada.id_conversa_telegram}
    )
    original = EventoTelegram.objects.select_for_update().get(pk=entrada.pk, direcao=EventoTelegram.Direcao.ENTRADA)
    if conversa.expurgo_pendente:
        if original.resultado == Resultado.PROCESSANDO:
            finalizar(original, Resultado.SUPRIMIDO)
        return None
    if original.resultado == Resultado.PROCESSADO:
        return original.respostas.filter(tipo=Tipo.CONFIRMACAO).first()
    finalizar(original, Resultado.PROCESSADO)
    return saida(conversa, Tipo.CONFIRMACAO, mensagem, f"resposta:{original.pk}", original)


def estado_atrasado(conversa: ConversaTelegram, entrada: EventoTelegram) -> bool:
    if conversa.estado_em is not None and conversa.estado_update_id is not None:
        anterior = (conversa.estado_em, conversa.estado_update_id)
        if (entrada.enviado_em, entrada.id_atualizacao_telegram) <= anterior:
            return True
    # O bloqueio por HTTP 403 não traz update_id nem data do Telegram.
    bloqueio = conversa.bloqueada_em
    if conversa.bloqueado and bloqueio and bloqueio != conversa.estado_em:
        return entrada.recebido_em < bloqueio or entrada.enviado_em < bloqueio.replace(microsecond=0)
    return False


def responder(entrada: EventoTelegram) -> EventoTelegram | None:
    resultado = None
    if (
        entrada.tipo == Tipo.VOZ
        and ConversaTelegram.objects.filter(
            id_usuario_telegram=entrada.id_usuario_telegram,
            id_conversa_telegram=entrada.id_conversa_telegram,
            expurgo_pendente=False,
            bloqueado=False,
        ).exists()
    ):
        resultado = voz(entrada)
        if resultado and resultado[0] == Tipo.CONFIRMACAO:
            return reservar_confirmacao(entrada, resultado[1])
    with transaction.atomic():
        pedido = None
        if entrada.solicitacao_vinculo_id:
            Participante.objects.select_for_update().get(pk=entrada.solicitacao_vinculo.participante_id)
            pedido = SolicitacaoVinculo.objects.select_for_update().get(pk=entrada.solicitacao_vinculo_id)
        conversa = ConversaTelegram.objects.select_for_update().get(id_usuario_telegram=entrada.id_usuario_telegram)
        entrada = EventoTelegram.objects.select_for_update().get(pk=entrada.pk)
        if entrada.resultado != Resultado.PROCESSANDO:
            return None
        if conversa.expurgo_pendente:
            finalizar(entrada, Resultado.SUPRIMIDO)
            return None
        if entrada.edicao:
            finalizar(entrada, Resultado.PROCESSADO, "Edição sem executar o comando")
            return None
        if entrada.tipo == Tipo.PEDIR_IDEIA:
            resposta = saida(conversa, Tipo.SUGESTAO, "", f"resposta:{entrada.pk}", entrada)
            finalizar(entrada, Resultado.PROCESSADO)
            return resposta
        inicio = entrada.tipo in (Tipo.INICIO, Tipo.VINCULAR)
        if inicio or entrada.tipo == Tipo.BLOQUEIO:
            if estado_atrasado(conversa, entrada):
                entrada.solicitacao_vinculo = None
                finalizar(entrada, Resultado.SUPRIMIDO, "Atualização de estado atrasada")
                return None
            conversa.estado_em = entrada.enviado_em
            conversa.estado_update_id = entrada.id_atualizacao_telegram
            if entrada.tipo == Tipo.BLOQUEIO:
                suspender(conversa, entrada.enviado_em)
                finalizar(entrada, Resultado.PROCESSADO)
                return None
        vinculo = VinculoTelegram.objects.filter(id_usuario_telegram=entrada.id_usuario_telegram).first()
        bloqueado = conversa.bloqueado or (vinculo and vinculo.bloqueado)
        if inicio:
            if bloqueado:
                # A confirmação no painel trava o pedido antes da conversa. Em caso de
                # disputa, repetir a retomada em vez de esperar com as travas invertidas.
                antigos = SolicitacaoVinculo.objects.select_for_update(nowait=True).filter(
                    id_usuario_telegram=conversa.id_usuario_telegram, invalidada_em=None, concluida_em=None
                )
                ids = list(antigos.values_list("pk", flat=True))
                SolicitacaoVinculo.objects.filter(pk__in=ids).update(
                    invalidada_em=timezone.now(), hmac_codigo="", token_cifrado=""
                )
            conversa.bloqueado = False
            conversa.save(update_fields=["estado_em", "estado_update_id", "bloqueado"])
            if bloqueado and vinculo:
                vinculo.bloqueado = False
                vinculo.save(update_fields=["bloqueado"])
                lembrete.pausar(vinculo)
        elif bloqueado:
            finalizar(entrada, Resultado.BLOQUEADO)
            return None
        tipo, mensagem, motivo = resultado or orientacao(entrada, vinculo, pedido)
        if motivo and not mensagem:
            mensagem = texto.orientar(motivo)
        finalizar(entrada, Resultado.PROCESSADO, limpar(motivo))
        return saida(conversa, tipo, mensagem, f"resposta:{entrada.pk}", entrada, motivo, pedido)
