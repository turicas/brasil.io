import hmac
import json
from datetime import datetime
from datetime import timezone as fuso

from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.db import DatabaseError, IntegrityError, transaction
from django.http import HttpResponse
from django.utils import timezone
from django.views.decorators.common import no_append_slash
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_variables
from redis.exceptions import RedisError

from falae import robo
from falae.models import ConversaTelegram, EventoTelegram, Participante, Piloto, SolicitacaoVinculo, VinculoTelegram
from falae.models.conversa import Tipo
from project.contrib.telegram import ALLOWED_UPDATES
from project.utils.errors import report_error

from .bloqueio import reservar_entrega
from .protecao import ARQUIVOS, calcular_hmac, cifrar, id_robo, limpar, resposta_segura
from .resposta import estado_atrasado
from .tarefa import Resultado, enfileirar, tipo_erro
from .texto import PEDIR_IDEIA

MIDIAS = {
    **ARQUIVOS,
    "location": Tipo.LOCALIZACAO,
    "venue": Tipo.LOCAL,
    "contact": Tipo.CONTATO,
    "poll": Tipo.ENQUETE,
    "story": Tipo.STORY,
    "paid_media": Tipo.MIDIA_PAGA,
}


class EntregaNaoSuportada(Exception):
    """Uma nova tentativa com os mesmos dados não mudará o resultado."""


def inteiro(valor: int, minimo: int = 1) -> int:
    if type(valor) is not int or not minimo <= valor < 2**63:
        raise EntregaNaoSuportada
    return valor


def objeto(valor) -> dict:
    if not isinstance(valor, dict):
        raise EntregaNaoSuportada
    return valor


def classificar(mensagem: dict) -> tuple[Tipo, str]:
    if "voice" in mensagem and ("text" in mensagem or any(chave in mensagem for chave in MIDIAS if chave != "voice")):
        raise EntregaNaoSuportada
    if "text" in mensagem:
        texto = mensagem["text"]
        if not isinstance(texto, str):
            raise EntregaNaoSuportada
        comando, *argumentos = texto.strip().split(maxsplit=1) or [""]
        nome, _, destinatario = comando.partition("@")
        if not destinatario or destinatario.lower() == settings.FALAE_TELEGRAM_BOT_USERNAME.lower():
            if nome == "/start":
                return (Tipo.VINCULAR, argumentos[0]) if argumentos else (Tipo.INICIO, "")
            if nome == "/ajuda" and not argumentos:
                return Tipo.AJUDA, ""
        return Tipo.TEXTO, ""
    tipo = next((tipo for chave, tipo in MIDIAS.items() if chave in mensagem), Tipo.OUTRO)
    if tipo == Tipo.VOZ:
        if mensagem.get("is_automatic_forward") or any(
            campo in mensagem for campo in ("via_bot", "forward_origin", "forward_date", "forward_from")
        ):
            return Tipo.ENCAMINHADA, ""
        arquivo = objeto(mensagem["voice"]).get("file_id")
        if not isinstance(arquivo, str) or not arquivo:
            raise EntregaNaoSuportada
        return tipo, arquivo
    return tipo, ""


def data_envio(valor: int) -> datetime:
    segundos = inteiro(valor)
    try:
        return datetime.fromtimestamp(segundos, fuso.utc)
    except (ValueError, OverflowError, OSError) as erro:
        raise EntregaNaoSuportada from erro


def _id(valor, minimo=1) -> int | None:
    return valor if type(valor) is int and minimo <= valor < 2**63 else None


def _objeto(valor) -> dict:
    return valor if isinstance(valor, dict) else {}


def registro_clique(remetente: dict, mensagem: dict) -> dict:
    """Guarda o perfil de quem clicou e a referência à mensagem, sem a ação ou o ID do botão."""
    referencia = {"chat": _objeto(mensagem.get("chat")), "message_id": mensagem.get("message_id")}
    return limpar({"from": remetente, "message": referencia})


def somente_historico(dados: dict, update_id: int) -> EventoTelegram:
    """Algumas atualizações não têm remetente, conversa ou mesmo uma mensagem."""
    campo = next((nome for nome in dados if nome != "update_id"), None)
    valor = dados.get(campo)
    item = _objeto(valor)
    callback = campo == "callback_query"
    mensagem = _objeto(item.get("message")) if callback else item
    remetente = _objeto(item.get("from") or item.get("user"))
    chat = _objeto(mensagem.get("chat"))
    enviado = None
    if not callback and mensagem.get("date"):
        try:
            enviado = data_envio(mensagem["date"])
        except EntregaNaoSuportada:
            enviado = None
    tipo = Tipo.OUTRO
    if callback:
        registro = registro_clique(remetente, mensagem)
    elif campo in ("my_chat_member", "chat_member"):
        registro = limpar({"chat": chat, "from": remetente, "date": item.get("date")})
        for chave in ("old_chat_member", "new_chat_member"):
            if chave in item:
                registro[chave] = {"status": limpar(_objeto(item[chave]).get("status"))}
    elif "message_id" in item:
        registro = resposta_segura(item)
        tipo = (
            Tipo.TEXTO if "text" in item else next((tipo for nome, tipo in MIDIAS.items() if nome in item), Tipo.OUTRO)
        )
    else:
        registro = limpar(valor)
    historico = {"update_id": update_id}
    if campo:
        historico[campo] = registro
    return EventoTelegram(
        robo=id_robo(),
        id_usuario_telegram=_id(remetente.get("id")),
        id_conversa_telegram=_id(chat.get("id"), -(2**63)),
        id_mensagem_telegram=_id(mensagem.get("message_id"), 0),
        id_mensagem_respondida=_id(_objeto(mensagem.get("reply_to_message")).get("message_id")),
        id_atualizacao_telegram=update_id,
        enviado_em=enviado,
        edicao=campo in ("edited_message", "edited_channel_post", "edited_business_message"),
        tipo=tipo,
        resultado=Resultado.SUPRIMIDO,
        motivo="Atualização sem ação no Falaê.",
        dados=historico,
    )


def extrair(dados: dict, update_id: int) -> tuple[EventoTelegram, str] | None:
    recebido = timezone.now()
    eventos = set(dados).intersection(ALLOWED_UPDATES)
    if len(eventos) != 1:
        raise EntregaNaoSuportada
    evento = eventos.pop()
    item = objeto(dados[evento])
    callback = evento == "callback_query"
    mensagem = objeto(item.get("message", {})) if callback else item
    data = mensagem.get("date")
    inacessivel = callback and item.get("data") == PEDIR_IDEIA and type(data) is int and data == 0
    chat = objeto(mensagem.get("chat"))
    if not isinstance(chat.get("type"), str):
        raise EntregaNaoSuportada
    if chat["type"] != "private":
        return None
    remetente = objeto(item.get("from"))
    if not isinstance(remetente.get("is_bot"), bool):
        raise EntregaNaoSuportada
    if remetente["is_bot"]:
        return None
    usuario = inteiro(remetente.get("id"))
    if inteiro(chat.get("id")) != usuario:
        raise EntregaNaoSuportada
    entrada = EventoTelegram(
        id_usuario_telegram=usuario,
        id_conversa_telegram=usuario,
        id_atualizacao_telegram=update_id,
        recebido_em=recebido,
        enviado_em=recebido if inacessivel else data_envio(data),
        robo=id_robo(),
    )
    if evento == "my_chat_member":
        estado = objeto(item.get("new_chat_member")).get("status")
        if not isinstance(estado, str):
            raise EntregaNaoSuportada
        if estado != "kicked":
            return None
        entrada.tipo = Tipo.BLOQUEIO
        entrada.dados = {
            "update_id": update_id,
            evento: limpar(
                {"from": remetente, "chat": chat, "date": item["date"], "new_chat_member": {"status": estado}}
            ),
        }
        return entrada, ""
    entrada.id_mensagem_telegram = inteiro(mensagem.get("message_id"))
    if "reply_to_message" in mensagem:
        entrada.id_mensagem_respondida = inteiro(objeto(mensagem["reply_to_message"]).get("message_id"))
    if callback:
        acao = item.get("data")
        identificador = item.get("id")
        if not isinstance(acao, str) or not isinstance(identificador, str) or not identificador:
            raise EntregaNaoSuportada
        if acao != PEDIR_IDEIA:
            return None
        entrada.tipo = Tipo.PEDIR_IDEIA
        entrada.dados = {"update_id": update_id, evento: registro_clique(remetente, mensagem)}
        entrada.conteudo_temporario_cifrado = cifrar(identificador)
        entrada.enviado_em = recebido
        return entrada, ""
    entrada.edicao = evento == "edited_message"
    entrada.tipo, parametro = classificar(mensagem)
    entrada.dados = {"update_id": update_id, evento: resposta_segura(mensagem)}
    return entrada, parametro


def pedido_disponivel(entrada: EventoTelegram, identificador: str) -> SolicitacaoVinculo | None:
    if entrada.tipo != Tipo.VINCULAR or entrada.edicao:
        return None
    chave = calcular_hmac("start", identificador)
    participante_id = (
        SolicitacaoVinculo.objects.filter(hmac_token=chave).values_list("participante_id", flat=True).first()
    )
    if not participante_id:
        return None
    pessoa = Participante.objects.select_for_update().filter(pk=participante_id).first()
    if not pessoa:
        return None
    pedido = SolicitacaoVinculo.objects.select_for_update().filter(hmac_token=chave).first()
    if not pedido or pedido.usada_em or not pedido.vigente() or not pessoa.pode_contribuir():
        return None
    # A primeira conta reserva o link, mas só a geração do código o consome.
    if (
        EventoTelegram.objects.filter(
            solicitacao_vinculo=pedido,
            tipo=Tipo.VINCULAR,
            resultado__in=[Resultado.PENDENTE, Resultado.FILA, Resultado.PROCESSANDO, Resultado.REPETIR],
        )
        .exclude(id_usuario_telegram=entrada.id_usuario_telegram)
        .exists()
    ):
        return None
    return pedido


def mesma_entrega(entrada: EventoTelegram):
    return EventoTelegram.objects.filter(robo=entrada.robo, id_atualizacao_telegram=entrada.id_atualizacao_telegram)


@transaction.atomic
def registrar(entrada: EventoTelegram, parametro: str) -> EventoTelegram:
    if entrada.id_usuario_telegram is not None:
        reservar_entrega(entrada.id_usuario_telegram)
    apenas_registro = entrada.resultado in (Resultado.SUPRIMIDO, Resultado.PREVIA)
    if not apenas_registro:
        # Mesma ordem da confirmação na Web: participante, pedido, conversa e só então a prévia.
        pedido = pedido_disponivel(entrada, parametro)
        conversa, _ = ConversaTelegram.objects.select_for_update().get_or_create(
            id_usuario_telegram=entrada.id_usuario_telegram,
            defaults={"id_conversa_telegram": entrada.id_conversa_telegram},
        )
    anterior = mesma_entrega(entrada).select_for_update().first()
    if anterior:
        if anterior.resultado != Resultado.PREVIA or entrada.resultado == Resultado.PREVIA:
            return anterior
        # A prévia não confirma a atualização no Telegram. A entrega posterior usa a mesma linha.
        entrada.pk = anterior.pk
        entrada.recebido_em = anterior.recebido_em
    if apenas_registro:
        entrada.save(force_insert=not anterior)
        return entrada
    if conversa.expurgo_pendente:
        entrada.resultado = Resultado.SUPRIMIDO
        entrada.motivo = "Exclusão integral pendente."
        entrada.conteudo_temporario_cifrado = ""
        entrada.save(force_insert=not anterior)
        return entrada
    if (
        pedido
        and not estado_atrasado(conversa, entrada)
        and not VinculoTelegram.objects.filter(id_usuario_telegram=entrada.id_usuario_telegram).exists()
    ):
        entrada.solicitacao_vinculo = pedido
    vinculo = VinculoTelegram.objects.filter(
        id_usuario_telegram=entrada.id_usuario_telegram, criado_em__lte=entrada.enviado_em
    ).first()
    if entrada.tipo == Tipo.VOZ and not entrada.edicao and vinculo and not vinculo.bloqueado:
        piloto = Piloto.atual()
        if (
            not piloto.aberto_desde or piloto.aberto_desde <= entrada.enviado_em
        ) and vinculo.participante.pode_contribuir():
            entrada.id_arquivo_cifrado = cifrar(parametro)
    entrada.save(force_insert=not anterior)
    return entrada


@transaction.non_atomic_requests
@no_append_slash
@csrf_exempt
@sensitive_variables()
def webhook(request):
    if request.method != "POST":
        return HttpResponse(status=405, headers={"Allow": "POST"})
    update_id = None
    operacao = "autenticar"
    try:
        token = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not robo.configurado() or not hmac.compare_digest(
            token.encode(), settings.FALAE_TELEGRAM_WEBHOOK_TOKEN.encode()
        ):
            return HttpResponse(status=404)
        operacao = "ler"
        try:
            dados = json.loads(request.body)
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError, RequestDataTooBig):
            return HttpResponse(status=400)
        operacao = "extrair"
        update_id = inteiro(objeto(dados).get("update_id"), 0)
        modo = request.headers.get("X-Falae-Homologacao") if settings.ENV_TYPE == "development" else None
        try:
            evento = extrair(dados, update_id)
        except EntregaNaoSuportada:
            report_error("Falaê: entrega do Telegram não suportada", {"update_id": update_id}, "warning")
            evento = None
        if evento is None:
            entrada = somente_historico(dados, update_id)
            parametro = ""
        else:
            entrada, parametro = evento
            if modo in ("identificar", "registrar"):
                entrada.resultado = Resultado.PREVIA if modo == "identificar" else Resultado.SUPRIMIDO
                entrada.motivo = "Registro de homologação sem interação."
                entrada.conteudo_temporario_cifrado = ""
                parametro = ""
        operacao = "registrar"
        try:
            persistida = registrar(entrada, parametro)
        except IntegrityError:
            persistida = mesma_entrega(entrada).first()
            if not persistida or persistida.resultado == Resultado.PREVIA:
                return HttpResponse(status=503)
        if modo in ("identificar", "registrar") or persistida.resultado != Resultado.PENDENTE:
            return HttpResponse()
        operacao = "enfileirar"
        try:
            aceita = enfileirar(persistida.pk)
        except (RedisError, ConnectionError, TimeoutError):
            return HttpResponse(status=503)
    except EntregaNaoSuportada:
        report_error("Falaê: entrega do Telegram não suportada", {"update_id": update_id}, "warning")
        return HttpResponse()
    except DatabaseError:
        return HttpResponse(status=503)
    except Exception as erro:
        report_error(
            "Falaê: falha no webhook do Telegram",
            {"operacao": operacao, "update_id": update_id, "erro": tipo_erro(erro)},
            "error",
        )
        return HttpResponse(status=500)
    return HttpResponse(status=200 if aceita else 503)
