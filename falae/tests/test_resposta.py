from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import django_rq
import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.urls import reverse
from django.utils import timezone
from model_bakery import baker

from falae import lembrete, robo
from falae.audio import armazenamento
from falae.lembrete.agenda import reservar
from falae.lembrete.envio import enviar
from falae.models import (
    Aceite,
    Audio,
    EventoTelegram,
    Lembrete,
    Pergunta,
    PreferenciaLembrete,
    Sugestao,
    VinculoTelegram,
)
from falae.robo import limite, tarefa
from falae.tests.apoio import participante_ativo
from falae.tests.test_audio import sintetico
from falae.tests.test_conversa import SEGREDO, entregar, executar, mensagem, paralelo
from project.contrib.telegram import TelegramAPIError, TelegramDeliveryUncertain, TelegramRateLimited

pytestmark = pytest.mark.django_db(transaction=True)
TEXTO = "O que você aprendeu hoje?"


@pytest.fixture(scope="module")
def voz():
    return sintetico("sine=frequency=490")


@pytest.fixture
def agendador(monkeypatch):
    agenda = Mock()

    def obter(nome, *, queue, connection):
        assert nome == "telegram" and queue is robo.fila(nome) and connection is queue.connection
        return agenda

    monkeypatch.setattr(django_rq, "get_scheduler", obter)
    return agenda


@pytest.fixture
def conversa(settings, monkeypatch, voz, cota_disponivel, agendador):
    settings.FALAE_TELEGRAM_BOT_TOKEN = "123:teste"
    settings.FALAE_TELEGRAM_BOT_USERNAME = "falae_bot"
    settings.FALAE_TELEGRAM_WEBHOOK_TOKEN = SEGREDO
    relogio = Mock(return_value=datetime(2034, 1, 2, 12, tzinfo=UTC))
    monkeypatch.setattr(timezone, "now", relogio)
    cliente = Mock()
    cliente.download_file.side_effect = lambda arquivo, caminho: caminho.write_bytes(voz)
    cliente.send_message.return_value = {"message_id": 42}
    monkeypatch.setattr(robo, "bot", lambda: cliente)
    monkeypatch.setattr(armazenamento, "armazenar", Mock())
    tarefas = []
    fila = Mock(count=0)
    fila.enqueue.side_effect = lambda funcao, chave, **opcoes: tarefas.append((funcao, chave))
    monkeypatch.setattr(robo, "fila", lambda nome="telegram": fila)
    pessoa = participante_ativo()
    vinculo = baker.make(VinculoTelegram, participante=pessoa, id_usuario_telegram=1234, id_conversa_telegram=1234)
    lembrete.ativar(vinculo, "America/Sao_Paulo")
    Pergunta.objects.update(ativa=False)
    return relogio, cliente, tarefas


def gravar(conversa, id_mensagem_telegram=None, *, instante=None, numero=100):
    relogio, _, tarefas = conversa
    relogio.return_value += timedelta(minutes=1)
    dados = mensagem(numero, None, usuario=1234, voice={"file_id": "voz"})
    if instante is not None:
        dados["message"]["date"] = int(instante.timestamp())
    if id_mensagem_telegram is not None:
        dados["message"]["reply_to_message"] = {
            "message_id": id_mensagem_telegram,
            "text": "Não confiar no texto citado",
        }
    assert entregar(dados) == 200
    executar(tarefas)
    return Audio.objects.disponiveis().get(evento__id_atualizacao_telegram=numero)


def convidar(conversa, numero=42):
    relogio, cliente, _ = conversa
    cliente.send_message.return_value = {"message_id": numero}
    [item] = reservar(relogio(), 1)
    enviar(item)
    chamada = cliente.send_message.call_args
    assert "qualquer assunto" in chamada.args[1]
    assert "sugestão" not in chamada.args[1]
    return chamada.kwargs["reply_markup"]


def clique(conversa, botao, lembrete_id, numero):
    relogio, _, _ = conversa
    return {
        "update_id": numero,
        "callback_query": {
            "id": f"toque-{numero}",
            "from": {"id": 1234, "is_bot": False},
            "message": {
                "message_id": lembrete_id,
                "date": int(relogio().timestamp()),
                "chat": {"type": "private", "id": 1234},
            },
            "data": botao["inline_keyboard"][0][0]["callback_data"],
        },
    }


def pedir(conversa, botao, lembrete_id=42, numero=43):
    _, cliente, tarefas = conversa
    cliente.send_message.return_value = {"message_id": numero}
    assert entregar(clique(conversa, botao, lembrete_id, numero)) == 200
    executar(tarefas)
    return cliente.send_message.call_args.args[1]


def lembrar(conversa, texto, numero):
    Pergunta.objects.update(ativa=False)
    pergunta = baker.make(Pergunta, texto=texto, ativa=True) if texto else None
    botao = convidar(conversa, numero)
    if texto:
        assert pedir(conversa, botao, numero, numero + 1) == texto
    return pergunta


def test_botao_entrega_so_a_frase_e_reentrega_nao_sorteia_de_novo(conversa):
    _, cliente, tarefas = conversa
    Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    assert botao["inline_keyboard"][0][0]["text"] == "Me dê uma ideia de assunto"
    assert TEXTO not in cliente.send_message.call_args.args[1]
    assert pedir(conversa, botao) == TEXTO
    assert cliente.send_message.call_args.kwargs == {"reply_to": None, "reply_markup": None}
    assert entregar(clique(conversa, botao, 42, 43)) == 200
    executar(tarefas)
    cliente.answer_callback_query.assert_called_once_with("toque-43")
    assert cliente.send_message.call_count == 2
    assert gravar(conversa).pergunta_original == TEXTO


def agendada(agendador, segundos):
    agendador.enqueue_in.assert_called_once()
    chamada = agendador.enqueue_in.call_args
    espera, funcao, chave = chamada.args
    assert espera == timedelta(seconds=segundos)
    assert type(chave) is int
    assert chamada.kwargs == {"job_ttl": 60, "job_result_ttl": 0}
    return funcao, chave


@pytest.mark.parametrize("local", [True, False])
def test_cota_do_recibo_nao_repete_clique_nem_perde_sugestao(conversa, agendador, monkeypatch, local):
    relogio, cliente, _ = conversa
    Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    if local:

        def reservar(metodo):
            if metodo == "answerCallbackQuery":
                raise limite.CotaEsgotada(metodo, 3)
            return nullcontext()

        monkeypatch.setattr(limite, "envio", reservar)
    else:
        cliente.answer_callback_query.side_effect = TelegramRateLimited("answerCallbackQuery", 3)
    assert pedir(conversa, botao) == TEXTO
    agendador.enqueue_in.assert_not_called()
    assert cliente.answer_callback_query.call_count == (0 if local else 1)
    relogio.return_value += timedelta(seconds=4)
    robo.recuperar()
    assert cliente.send_message.call_count == 2 and Sugestao.objects.count() == 1
    assert not EventoTelegram.objects.exclude(conteudo_temporario_cifrado="").exists()
    assert not EventoTelegram.objects.filter(proxima_tentativa_em__isnull=False).exists()


@pytest.mark.parametrize("espera", [2, 60])
def test_recusa_do_botao_nao_repete_aviso_apos_limite(conversa, agendador, espera):
    _, cliente, _ = conversa
    pergunta = Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    pergunta.delete()
    cliente.answer_callback_query.side_effect = TelegramRateLimited("answerCallbackQuery", espera)
    pedir(conversa, botao)
    agendador.enqueue_in.assert_not_called()
    cliente.answer_callback_query.assert_called_once_with("toque-43", text="Não há perguntas ativas no momento.")
    assert not EventoTelegram.objects.exclude(conteudo_temporario_cifrado="").exists()
    cliente.send_message.assert_called_once()


def test_audio_sem_clique_fica_sem_pergunta_mesmo_com_catalogo(conversa):
    Pergunta.objects.create(texto=TEXTO)
    convidar(conversa)
    gravacao = gravar(conversa)
    assert gravacao.lembrete == Lembrete.objects.get() and gravacao.pergunta_original == ""


def test_pedidos_sucessivos_esgotam_o_ciclo_antes_de_repetir(conversa):
    relogio, _, _ = conversa
    textos = {TEXTO, "Que livro você leu?"}
    for texto in textos:
        Pergunta.objects.create(texto=texto)
    Pergunta.objects.create(texto="Inativa?", ativa=False)
    botao = convidar(conversa)
    respostas = [pedir(conversa, botao, numero=numero) for numero in range(43, 46)]
    relogio.return_value += timedelta(days=1)
    respostas.append(pedir(conversa, botao, numero=46))
    assert set(respostas[:2]) == set(respostas[2:]) == textos
    assert respostas[1] != respostas[2]
    assert gravar(conversa).pergunta_original == respostas[-1]


def test_uma_unica_pergunta_pode_ser_pedida_de_novo(conversa):
    Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    assert pedir(conversa, botao) == pedir(conversa, botao, numero=44) == TEXTO


def test_audio_anterior_a_ideia_processado_depois_fica_sem_pergunta(conversa):
    relogio, _, _ = conversa
    Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    instante = relogio() + timedelta(seconds=30)
    relogio.return_value += timedelta(minutes=1)
    pedir(conversa, botao)
    assert gravar(conversa, instante=instante).pergunta_original == ""


def test_novo_lembrete_sem_clique_limpa_contexto_mesmo_com_perguntas_ativas(conversa):
    relogio, _, _ = conversa
    lembrar(conversa, TEXTO, 42)
    relogio.return_value += timedelta(days=1)
    convidar(conversa, 60)
    gravacao = gravar(conversa, 42)
    assert gravacao.pergunta_original == "" and gravacao.lembrete == Lembrete.objects.latest("pk")


@pytest.mark.parametrize(
    "id_mensagem_respondida", [None, 42, 60, 45], ids=["solto", "antigo", "recente", "outra-mensagem"]
)
def test_audio_guarda_a_ultima_sugestao_mesmo_apos_edicoes(conversa, admin_client, id_mensagem_respondida):
    relogio, _, _ = conversa
    lembrar(conversa, TEXTO, 42)
    relogio.return_value += timedelta(days=1)
    recente = "Qual foi a última coisa que você cozinhou?"
    pergunta = lembrar(conversa, recente, 60)
    Pergunta.objects.filter(pk=pergunta.pk).update(texto="Outra edição", ativa=False)
    gravacao = gravar(conversa, id_mensagem_respondida)
    assert gravacao.pergunta_original == recente
    assert gravacao.lembrete == Lembrete.objects.latest("pk")
    assert gravacao.evento.id_mensagem_respondida == id_mensagem_respondida
    url = reverse("admin:falae_audio_change", args=[gravacao.pk])
    resposta = admin_client.get(url, HTTP_USER_AGENT="teste")
    assert resposta.status_code == 200 and recente in resposta.content.decode()
    assert "Tempo desde o lembrete" in resposta.content.decode() and "00:01:00" in resposta.content.decode()


def test_mensagem_atrasada_usa_o_lembrete_anterior_ao_envio_do_audio(conversa):
    relogio, _, _ = conversa
    lembrar(conversa, TEXTO, 42)
    instante = relogio() + timedelta(minutes=5)
    relogio.return_value += timedelta(days=1)
    lembrar(conversa, "Como foi seu dia?", 60)
    assert gravar(conversa, instante=instante).pergunta_original == TEXTO


@pytest.mark.parametrize("numero,esperada", [(42, TEXTO), (120, "")])
def test_ordem_das_mensagens_no_mesmo_segundo(conversa, numero, esperada):
    relogio, _, _ = conversa
    relogio.return_value += timedelta(minutes=1, microseconds=200000)
    lembrar(conversa, TEXTO, numero)
    # O áudio é a mensagem 110. O Telegram só informa o horário em segundos inteiros.
    assert gravar(conversa, instante=relogio()).pergunta_original == esperada


def test_lembrete_sem_pergunta_nao_recupera_a_anterior(conversa):
    relogio, _, _ = conversa
    lembrar(conversa, TEXTO, 42)
    relogio.return_value += timedelta(days=1)
    lembrar(conversa, None, 60)
    gravacao = gravar(conversa, 42)
    assert not gravacao.pergunta_original
    assert gravacao.lembrete == Lembrete.objects.latest("pk")


def test_sem_lembrete_nao_atribui_pergunta(conversa):
    gravacao = gravar(conversa)
    assert not gravacao.pergunta_original and gravacao.lembrete is None


@pytest.mark.parametrize("caso", ["outro robô", "outra conversa", "outro tipo", "falha"])
def test_ignora_envio_que_nao_seja_lembrete_confirmado_da_conversa(conversa, caso):
    relogio, _, _ = conversa
    lembrar(conversa, TEXTO, 42)
    relogio.return_value += timedelta(days=1)
    lembrar(conversa, "Como foi seu dia?", 60)
    mudancas = {
        "outro robô": {"robo": "999"},
        "outra conversa": {"id_usuario_telegram": 987, "id_conversa_telegram": 987},
        "outro tipo": {"tipo": EventoTelegram.Tipo.AJUDA},
        "falha": {"resultado": EventoTelegram.Resultado.FALHA},
    }
    EventoTelegram.objects.filter(direcao=EventoTelegram.Direcao.SAIDA, id_mensagem_telegram__in=[60, 61]).update(
        **mudancas[caso]
    )
    assert gravar(conversa, 60).pergunta_original == TEXTO


def test_mesmo_lembrete_para_varios_audios_sem_prazo(conversa):
    relogio, cliente, _ = conversa
    lembrar(conversa, TEXTO, 42)
    original = Lembrete.objects.get()
    primeira = gravar(conversa)
    relogio.return_value += timedelta(days=185)
    outro_som = sintetico("sine=frequency=700")
    cliente.download_file.side_effect = lambda arquivo, caminho: caminho.write_bytes(outro_som)
    segunda = gravar(conversa, numero=101)
    assert primeira.lembrete == segunda.lembrete == original
    assert segunda.enviado_em - segunda.lembrete.enviado_em > timedelta(days=185)
    assert primeira.pergunta_original == segunda.pergunta_original == TEXTO


def test_nao_vincula_lembrete_de_outra_pessoa(conversa):
    gravacao = gravar(conversa)
    gravacao.lembrete = baker.make(Lembrete, participante=participante_ativo())
    with pytest.raises(ValidationError, match="participante"):
        gravacao.save()


def test_rejeicao_no_telegram_nao_gasta_ideia_nem_muda_o_contexto(conversa):
    _, cliente, _ = conversa
    Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    cliente.send_message.side_effect = TelegramAPIError("sendMessage", 400)
    pedir(conversa, botao)
    cliente.send_message.side_effect = None
    assert gravar(conversa).pergunta_original == ""
    assert pedir(conversa, botao, numero=120) == TEXTO
    assert EventoTelegram.objects.get(id_mensagem_telegram=120, tipo=EventoTelegram.Tipo.SUGESTAO).sugestao.ciclo == 1


def test_repeticao_por_limite_preserva_a_frase_e_aguarda_o_envio_anterior(conversa):
    relogio, cliente, tarefas = conversa
    primeira = Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    cliente.send_message.side_effect = TelegramRateLimited("sendMessage", 30)
    assert pedir(conversa, botao) == TEXTO
    primeira.texto = "Editada depois da tentativa"
    primeira.save()
    outra = Pergunta.objects.create(texto="Qual é a sua brincadeira favorita?")
    cliente.send_message.side_effect = None
    pedir(conversa, botao, numero=44)
    assert cliente.send_message.call_count == 2
    relogio.return_value += timedelta(seconds=31)
    cliente.send_message.side_effect = [{"message_id": 50}, {"message_id": 51}]
    robo.recuperar()
    executar(tarefas)
    relogio.return_value += timedelta(seconds=6)
    robo.recuperar()
    executar(tarefas)
    assert [chamada.args[1] for chamada in cliente.send_message.call_args_list[2:]] == [TEXTO, outra.texto]
    cliente.send_message.side_effect = None
    assert cliente.answer_callback_query.call_count == 2
    assert gravar(conversa).pergunta_original == outra.texto


@pytest.mark.parametrize(
    "situacao, motivo",
    [
        ("pausa", "pausada"),
        ("aceite", "aceit"),
        ("revogacao", "acesso"),
        ("origem", "inválido"),
        ("sem_vinculo", "acesso"),
        ("desativada", "perguntas ativas"),
    ],
)
def test_botao_nao_envia_sem_acesso_ou_pergunta_ativa(conversa, situacao, motivo):
    from falae.models import Piloto

    _, cliente, _ = conversa
    pergunta = Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    if situacao == "pausa":
        Piloto.objects.update(pausado=True)
    elif situacao == "aceite":
        Aceite.objects.all().delete()
    elif situacao == "revogacao":
        VinculoTelegram.objects.get().participante.usuario.groups.clear()
    elif situacao == "sem_vinculo":
        VinculoTelegram.objects.all().delete()
    elif situacao == "desativada":
        pergunta.ativa = False
        pergunta.save()
    pedir(conversa, botao, lembrete_id=99 if situacao == "origem" else 42)
    cliente.answer_callback_query.assert_called_once()
    assert motivo in cliente.answer_callback_query.call_args.kwargs["text"].lower()
    cliente.send_message.assert_called_once()


@pytest.mark.parametrize("com_agenda", [True, False])
def test_segundo_toque_retoma_sem_duplicar_ideia(conversa, agendador, com_agenda, capsys):
    relogio, cliente, tarefas = conversa
    Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    outra = Pergunta.objects.create(texto="Que objeto você mais usa?")

    def primeiro_envio(*args, **kwargs):
        assert entregar(clique(conversa, botao, 42, 44)) == 200
        executar(tarefas)
        return {"message_id": 43}

    if not com_agenda:
        agendador.enqueue_in.side_effect = ConnectionError("toque-44")
    cliente.send_message.side_effect = primeiro_envio
    pedir(conversa, botao)
    cliente.send_message.side_effect = None
    cliente.send_message.return_value = {"message_id": 44}
    funcao, chave = agendada(agendador, 5)
    relogio.return_value += timedelta(seconds=5)
    if com_agenda:
        paralelo(funcao, chave, chave)
    else:
        erro = capsys.readouterr().err
        assert "ConnectionError" in erro and "toque-44" not in erro
    robo.recuperar()
    executar(tarefas)
    assert cliente.answer_callback_query.call_count == 2
    cliente.answer_callback_query.assert_called_with("toque-44")
    assert cliente.send_message.call_count == 3
    assert {chamada.args[1] for chamada in cliente.send_message.call_args_list[1:]} == {TEXTO, outra.texto}


def test_cliques_durante_envio_nao_sorteiam_a_mesma_pergunta(conversa):
    relogio, cliente, tarefas = conversa
    Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    outra = Pergunta.objects.create(texto="Que objeto você mais usa?")
    respostas = []

    def responder(destino, texto, **opcoes):
        respostas.append(texto)
        if len(respostas) == 1:
            assert entregar(clique(conversa, botao, 42, 44)) == 200
            executar(tarefas)
        return {"message_id": 50 + len(respostas)}

    cliente.send_message.side_effect = responder
    pedir(conversa, botao)
    relogio.return_value += timedelta(minutes=1)
    robo.recuperar()
    executar(tarefas)
    assert cliente.answer_callback_query.call_count == 1
    assert len(respostas) == 2 and set(respostas) == {outra.texto, TEXTO}


def test_sem_catalogo_nao_exibe_botao(conversa):
    assert convidar(conversa) is None


def test_ideia_so_vale_depois_da_entrega_no_mesmo_segundo(conversa):
    relogio, cliente, _ = conversa
    Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    relogio.return_value += timedelta(minutes=1)
    pedir(conversa, botao, numero=112)
    gravacao = gravar(conversa, instante=relogio(), numero=100)
    assert gravacao.lembrete is not None and not gravacao.pergunta_original
    cliente.download_file.side_effect = lambda arquivo, caminho: caminho.write_bytes(sintetico("sine=frequency=800"))
    posterior = gravar(conversa, instante=gravacao.enviado_em, numero=103)
    assert posterior.pergunta_original == TEXTO


def test_ideia_nao_muda_audio_ja_recebido(conversa):
    Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    anterior = gravar(conversa)
    pedir(conversa, botao, numero=120)
    anterior.refresh_from_db()
    assert not anterior.pergunta_original


def test_botao_de_lembrete_antigo_entrega_ideia_no_contexto_atual(conversa):
    relogio, _, _ = conversa
    Pergunta.objects.create(texto=TEXTO)
    antigo = convidar(conversa)
    relogio.return_value += timedelta(days=1)
    convidar(conversa, numero=60)
    pedir(conversa, antigo, numero=61)
    audio = gravar(conversa)
    assert audio.pergunta_original == TEXTO and audio.lembrete == Lembrete.objects.latest("pk")


def test_expurgo_da_conversa_apaga_sugestoes_sem_remover_perguntas(conversa):
    from falae.expurgo import expurgar

    pergunta = lembrar(conversa, TEXTO, 42)
    assert Sugestao.objects.get().texto == TEXTO
    expurgar("usuario", VinculoTelegram.objects.get().participante.usuario_id, confirmar=True)
    assert not Sugestao.objects.exists() and Pergunta.objects.filter(pk=pergunta.pk).exists()


@pytest.mark.parametrize(
    "mudancas",
    [
        {},
        {"robo": "999"},
        {"id_usuario_telegram": 987},
        {"id_conversa_telegram": 987},
        {"id_mensagem_telegram": 987},
        {"resultado": EventoTelegram.Resultado.INCERTO},
        {"tipo": EventoTelegram.Tipo.AJUDA},
        {"chave_idempotencia": "lembrete:0:lembrete:42"},
        {"enviado_em": datetime(2000, 1, 1, tzinfo=UTC)},
    ],
)
def test_mensagem_inacessivel_exige_entrega_no_vinculo_vigente(conversa, mudancas):
    _, cliente, tarefas = conversa
    Pergunta.objects.create(texto=TEXTO)
    dados = clique(conversa, convidar(conversa), 42, 43)
    dados["callback_query"]["message"]["date"] = 0
    if mudancas:
        EventoTelegram.objects.filter(tipo=EventoTelegram.Tipo.LEMBRETE).update(**mudancas)
    transacoes = []
    cliente.answer_callback_query.side_effect = lambda *args, **kwargs: transacoes.append(connection.in_atomic_block)
    assert entregar(dados) == 200
    cliente.answer_callback_query.assert_not_called()
    executar(tarefas)
    assert transacoes == [False]
    if mudancas:
        cliente.send_message.assert_called_once()
        assert "inválido" in cliente.answer_callback_query.call_args.kwargs["text"]
    else:
        cliente.answer_callback_query.assert_called_once_with("toque-43")
        assert cliente.send_message.call_args.args[1] == TEXTO


def test_limite_soma_lembretes_ate_meia_noite_local_sem_impedir_audio(conversa):
    relogio, cliente, _ = conversa
    Pergunta.objects.create(texto=TEXTO)
    antigo = convidar(conversa)
    relogio.return_value += timedelta(days=1)
    atual = convidar(conversa, 60)
    PreferenciaLembrete.objects.update(fuso_horario="America/Rio_Branco")
    pedir(conversa, antigo, numero=61)
    pedir(conversa, antigo, numero=61)
    pedir(conversa, atual, 60, 62)
    relogio.return_value = datetime(2034, 1, 4, 4, 55, tzinfo=UTC)
    pedir(conversa, antigo, numero=63)
    pedir(conversa, atual, 60, 64)
    assert cliente.send_message.call_count == 5
    assert Sugestao.objects.count() == 3
    assert cliente.answer_callback_query.call_count == 4
    assert "limite" in cliente.answer_callback_query.call_args.kwargs["text"]
    assert gravar(conversa).pergunta_original == TEXTO
    relogio.return_value = datetime(2034, 1, 4, 5, tzinfo=UTC)
    pedir(conversa, atual, 60, 101)
    assert Sugestao.objects.get(evento__id_mensagem_telegram=101).ciclo == 4


def test_pedido_durante_terceiro_envio_aguarda_confirmacao(conversa):
    relogio, cliente, tarefas = conversa
    Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    pedir(conversa, botao)
    pedir(conversa, botao, numero=44)

    def terceiro_envio(*args, **kwargs):
        assert entregar(clique(conversa, botao, 42, 46)) == 200
        executar(tarefas)
        return {"message_id": 45}

    cliente.send_message.side_effect = terceiro_envio
    pedir(conversa, botao, numero=45)
    cliente.send_message.side_effect = None
    relogio.return_value += timedelta(seconds=6)
    robo.recuperar()
    executar(tarefas)
    assert cliente.send_message.call_count == 4
    assert Sugestao.objects.count() == 3
    assert cliente.answer_callback_query.call_count == 4
    assert cliente.answer_callback_query.call_args.args == ("toque-46",)
    assert "limite" in cliente.answer_callback_query.call_args.kwargs["text"]


@pytest.mark.parametrize("mesmo_toque", [True, False])
def test_dois_executores_disputam_a_ultima_ideia_do_dia(conversa, mesmo_toque):
    relogio, cliente, tarefas = conversa
    Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    pedir(conversa, botao)
    pedir(conversa, botao, numero=44)
    cliente.send_message.return_value = {"message_id": 50}
    primeiro = clique(conversa, botao, 42, 45)
    segundo = primeiro if mesmo_toque else clique(conversa, botao, 42, 46)
    assert paralelo(entregar, primeiro, segundo) == [200, 200]
    if mesmo_toque:
        assert EventoTelegram.objects.filter(id_atualizacao_telegram=45).count() == 1
        if len(tarefas) == 1:
            tarefas.append(tarefas[0])
    paralelo(lambda tarefa: tarefa[0](tarefa[1]), tarefas.pop(), tarefas.pop())
    relogio.return_value += timedelta(seconds=6)
    robo.recuperar()
    executar(tarefas)
    assert cliente.send_message.call_count == 4
    assert Sugestao.objects.count() == 3
    respostas = cliente.answer_callback_query.call_args_list
    assert len(respostas) == (3 if mesmo_toque else 4)
    assert sum("limite" in resposta.kwargs.get("text", "") for resposta in respostas) == (0 if mesmo_toque else 1)


def test_cota_desconsidera_falha_e_conta_cada_mensagem_confirmada_uma_vez(conversa):
    _, cliente, _ = conversa
    Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    cliente.send_message.side_effect = [
        TelegramAPIError("sendMessage", 400),
        {"message_id": 80},
        {"message_id": 80},
        {"message_id": 81},
        {"message_id": 82},
    ]
    for numero in range(43, 49):
        pedir(conversa, botao, numero=numero)
    assert cliente.send_message.call_count == 6
    assert cliente.answer_callback_query.call_args.args == ("toque-48",)
    assert "limite" in cliente.answer_callback_query.call_args.kwargs["text"]


def test_revalida_acesso_antes_de_repetir_sem_responder_duas_vezes(conversa):
    relogio, cliente, tarefas = conversa
    Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    cliente.send_message.side_effect = TelegramRateLimited("sendMessage", 30)
    pedir(conversa, botao)
    VinculoTelegram.objects.get().participante.usuario.groups.clear()
    relogio.return_value += timedelta(seconds=31)
    robo.recuperar()
    executar(tarefas)
    assert cliente.send_message.call_count == 2
    cliente.answer_callback_query.assert_called_once_with("toque-43")
    assert EventoTelegram.objects.get(tipo=EventoTelegram.Tipo.SUGESTAO).resultado == EventoTelegram.Resultado.SUPRIMIDO


def test_data_zero_nao_aceita_booleano_como_mensagem_inacessivel(conversa, monkeypatch):
    _, cliente, tarefas = conversa
    monkeypatch.setattr("falae.robo.entrada.report_error", Mock())
    Pergunta.objects.create(texto=TEXTO)
    dados = clique(conversa, convidar(conversa), 42, 43)
    dados["callback_query"]["message"]["date"] = False
    assert entregar(dados) == 200
    assert not tarefas
    cliente.send_message.assert_called_once()


def test_expiracao_do_botao_nao_impede_envio_nem_repete_resposta(conversa):
    _, cliente, _ = conversa
    Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    cliente.answer_callback_query.side_effect = TelegramAPIError("answerCallbackQuery", 400)
    assert pedir(conversa, botao) == TEXTO
    pedir(conversa, botao)
    cliente.answer_callback_query.assert_called_once_with("toque-43")
    assert cliente.send_message.call_count == 2


@pytest.mark.parametrize("incertas", [1, 3])
def test_entrega_incerta_ocupa_vaga_ate_meia_noite_sem_avancar_rodada(conversa, incertas):
    relogio, cliente, _ = conversa
    Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    relogio.return_value = datetime(2034, 1, 3, 2, 59, tzinfo=UTC)
    cliente.send_message.side_effect = TelegramDeliveryUncertain("sendMessage")
    for numero in range(43, 46):
        if numero == 43 + incertas:
            cliente.send_message.side_effect = None
        pedir(conversa, botao, numero=numero)
    cliente.send_message.side_effect = None
    pedir(conversa, botao, numero=46)
    assert Sugestao.objects.count() == 3
    assert cliente.send_message.call_count == 4
    assert "limite" in cliente.answer_callback_query.call_args.kwargs["text"]
    relogio.return_value += timedelta(minutes=1)
    pedir(conversa, botao, numero=47)
    assert Sugestao.objects.get(evento__id_mensagem_telegram=47).ciclo == 4 - incertas


def test_toque_vencido_sem_varredura_ainda_envia_ideia(conversa):
    relogio, cliente, tarefas = conversa
    Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    assert entregar(clique(conversa, botao, 42, 43)) == 200
    entrada = EventoTelegram.objects.get(id_atualizacao_telegram=43)
    assert "toque-43" not in str(entrada.dados) and "toque-43" not in entrada.conteudo_temporario_cifrado
    relogio.return_value += timedelta(minutes=1)
    executar(tarefas)
    assert cliente.send_message.call_args.args[1] == TEXTO
    cliente.answer_callback_query.assert_not_called()
    for evento in EventoTelegram.objects.all():
        assert not evento.conteudo_temporario_cifrado and "toque-43" not in str(evento.dados)


@pytest.mark.parametrize("varredura", [False, True])
def test_terceiro_envio_interrompido_nao_libera_quarta_ideia(conversa, monkeypatch, varredura):
    from falae.robo import envio

    relogio, cliente, tarefas = conversa
    Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    pedir(conversa, botao)
    pedir(conversa, botao, numero=44)
    assert entregar(clique(conversa, botao, 42, 45)) == 200
    cliente.send_message.side_effect = KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        executar(tarefas)
    cliente.send_message.side_effect = None
    relogio.return_value += tarefa.ABANDONO
    if varredura:
        robo.recuperar()
    else:
        contar = envio.atingiu_limite

        def contar_durante_recuperacao(vinculo):
            atingiu = contar(vinculo)
            tarefa.expurgar_transitorios(relogio())
            return atingiu

        monkeypatch.setattr(envio, "atingiu_limite", contar_durante_recuperacao)
    pedir(conversa, botao, numero=46)
    relogio.return_value += timedelta(seconds=6)
    robo.recuperar()
    executar(tarefas)
    assert Sugestao.objects.count() == 3
    assert cliente.send_message.call_count == 4
    assert "limite" in cliente.answer_callback_query.call_args.kwargs["text"]


def test_nao_reenvia_pergunta_desativada_durante_espera(conversa):
    relogio, cliente, tarefas = conversa
    pergunta = Pergunta.objects.create(texto=TEXTO)
    botao = convidar(conversa)
    cliente.send_message.side_effect = TelegramRateLimited("sendMessage", 20)
    pedir(conversa, botao)
    Pergunta.objects.filter(pk=pergunta.pk).update(ativa=False)
    cliente.send_message.side_effect = None
    relogio.return_value += timedelta(seconds=21)
    robo.recuperar()
    executar(tarefas)
    assert cliente.send_message.call_count == 2
    assert EventoTelegram.objects.get(tipo=EventoTelegram.Tipo.SUGESTAO).resultado == EventoTelegram.Resultado.SUPRIMIDO
