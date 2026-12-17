from datetime import timedelta
from unittest.mock import Mock

import pytest
from django.utils import timezone

from falae import robo
from falae.fila import FalhaDeFila
from falae.models import ConversaTelegram, EventoTelegram, SolicitacaoVinculo
from falae.robo import tarefa
from falae.robo.protecao import cifrar
from falae.robo.resposta import saida
from falae.tests.apoio import participante_ativo
from project.contrib.telegram import TelegramRateLimited

pytestmark = pytest.mark.django_db
Resultado = EventoTelegram.Resultado


@pytest.fixture
def conversa(settings, monkeypatch, cota_disponivel):
    settings.FALAE_TELEGRAM_BOT_TOKEN = "123:teste"
    settings.FALAE_TELEGRAM_BOT_USERNAME = "falae_bot"
    settings.FALAE_TELEGRAM_WEBHOOK_TOKEN = "x" * 32
    cliente = Mock()
    monkeypatch.setattr(robo, "bot", lambda: cliente)
    monkeypatch.setattr(robo, "fila", lambda nome: Mock(count=tarefa.MAX_FILA))
    return ConversaTelegram.objects.create(id_usuario_telegram=42, id_conversa_telegram=42)


@pytest.mark.parametrize("estado", [Resultado.PENDENTE, Resultado.FILA, Resultado.REPETIR])
def test_expurgo_sem_folga_na_fila(conversa, estado):
    agora = timezone.now()
    pedido = SolicitacaoVinculo.objects.create(
        participante=participante_ativo(),
        expira_em=agora,
        hmac_token="hmac",
        hmac_codigo="hmac",
        token_cifrado=cifrar("chave"),
    )
    codigo = saida(conversa, EventoTelegram.Tipo.CODIGO, "123456", "vinculo", pedido=pedido)
    antigo = saida(conversa, EventoTelegram.Tipo.AJUDA, "mensagem", "resposta")
    EventoTelegram.objects.filter(pk=antigo.pk).update(recebido_em=agora - timedelta(days=1))
    botao = EventoTelegram.objects.create(
        id_usuario_telegram=42,
        id_conversa_telegram=42,
        tipo=EventoTelegram.Tipo.PEDIR_IDEIA,
        conteudo_temporario_cifrado=cifrar("id"),
        recebido_em=agora - timedelta(minutes=1),
    )
    voz = EventoTelegram.objects.create(
        id_usuario_telegram=42,
        id_conversa_telegram=42,
        tipo=EventoTelegram.Tipo.VOZ,
        id_arquivo_cifrado=cifrar("arquivo"),
        recebido_em=agora - timedelta(days=2),
    )
    EventoTelegram.objects.update(resultado=estado, proxima_tentativa_em=agora + timedelta(hours=2))
    if estado == Resultado.PENDENTE:
        with pytest.raises(FalhaDeFila) as falha:
            robo.recuperar()
        assert falha.value.enfileiradas == 0
    else:
        assert robo.recuperar() == 0
    pedido.refresh_from_db()
    assert not pedido.token_cifrado and not pedido.hmac_codigo
    for evento in (codigo, antigo):
        evento.refresh_from_db()
        assert (
            not evento.conteudo_temporario_cifrado
            and not evento.proxima_tentativa_em
            and evento.resultado == Resultado.SUPRIMIDO
        )
    botao.refresh_from_db()
    assert not botao.conteudo_temporario_cifrado
    voz.refresh_from_db()
    assert voz.id_arquivo_cifrado and voz.resultado == estado


def test_executor_recusa_saida_vencida_sem_varredura(conversa):
    evento = saida(conversa, EventoTelegram.Tipo.AJUDA, "mensagem", "resposta")
    EventoTelegram.objects.update(recebido_em=timezone.now() - timedelta(days=1))
    tarefa.processar(evento.pk)
    robo.bot().send_message.assert_not_called()
    evento.refresh_from_db()
    assert evento.resultado == Resultado.SUPRIMIDO and not evento.conteudo_temporario_cifrado


def test_nao_responde_botao_vencido_mas_processa_escolha(conversa, django_capture_on_commit_callbacks):
    evento = EventoTelegram.objects.create(
        id_usuario_telegram=42,
        id_conversa_telegram=42,
        tipo=EventoTelegram.Tipo.PEDIR_IDEIA,
        conteudo_temporario_cifrado=cifrar("id"),
        recebido_em=timezone.now() - timedelta(minutes=1),
    )
    with django_capture_on_commit_callbacks(execute=True):
        tarefa.processar(evento.pk)
    robo.bot().answer_callback_query.assert_not_called()
    evento.refresh_from_db()
    assert evento.resultado == Resultado.PROCESSADO and not evento.conteudo_temporario_cifrado
    assert (
        evento.respostas.get().resultado == Resultado.SUPRIMIDO
        and not evento.respostas.get().conteudo_temporario_cifrado
    )


@pytest.mark.parametrize("estado", [Resultado.PENDENTE, Resultado.FILA, Resultado.REPETIR])
def test_validade_do_botao_na_saida_conta_desde_a_entrada(conversa, estado):
    agora = timezone.now()
    entrada = EventoTelegram.objects.create(
        id_usuario_telegram=42,
        id_conversa_telegram=42,
        tipo=EventoTelegram.Tipo.PEDIR_IDEIA,
        conteudo_temporario_cifrado=cifrar("toque"),
        recebido_em=agora - timedelta(seconds=40),
        resultado=Resultado.PROCESSANDO,
    )
    sugestao = tarefa.processar_entrada(entrada)
    EventoTelegram.objects.filter(pk=sugestao.pk).update(
        resultado=estado, proxima_tentativa_em=agora + timedelta(minutes=3)
    )
    tarefa.expurgar_transitorios(agora + timedelta(seconds=19))
    sugestao.refresh_from_db()
    assert sugestao.conteudo_temporario_cifrado and "toque" not in str(sugestao.dados)
    tarefa.expurgar_transitorios(agora + timedelta(seconds=20))
    sugestao.refresh_from_db()
    assert not sugestao.conteudo_temporario_cifrado and sugestao.resultado == estado
    assert sugestao.proxima_tentativa_em == agora + timedelta(minutes=3)
    tarefa.expurgar_transitorios(sugestao.recebido_em + timedelta(days=1))
    sugestao.refresh_from_db()
    assert sugestao.resultado == Resultado.SUPRIMIDO


def test_limpa_recibo_antigo_sem_reabrir_evento(conversa):
    agora = timezone.now()
    entrada = EventoTelegram.objects.create(
        id_usuario_telegram=42,
        id_conversa_telegram=42,
        tipo=EventoTelegram.Tipo.PEDIR_IDEIA,
        resultado=Resultado.PROCESSADO,
        conteudo_temporario_cifrado=cifrar("toque"),
        proxima_tentativa_em=agora + timedelta(seconds=3),
    )
    tarefa.expurgar_transitorios(agora)
    entrada.refresh_from_db()
    assert entrada.resultado == Resultado.PROCESSADO
    assert not entrada.conteudo_temporario_cifrado and not entrada.proxima_tentativa_em
    robo.bot().answer_callback_query.assert_not_called()


def test_espera_acima_da_validade_nao_retem_mensagem(conversa):
    evento = saida(conversa, EventoTelegram.Tipo.AJUDA, "mensagem", "resposta")
    robo.bot().send_message.side_effect = TelegramRateLimited("sendMessage", 86400)
    tarefa.processar(evento.pk)
    evento.refresh_from_db()
    assert evento.resultado == Resultado.SUPRIMIDO and not evento.conteudo_temporario_cifrado


def test_expurgo_sem_redis_preserva_envio_incerto_e_gravacao_recente(conversa, monkeypatch):
    monkeypatch.setattr(robo, "fila", Mock(side_effect=ConnectionError()))
    agora = timezone.now()
    pendente = saida(conversa, EventoTelegram.Tipo.CONFIRMACAO, "recebido", "confirmacao")
    EventoTelegram.objects.update(resultado=Resultado.ENVIANDO, alterado_em=agora - tarefa.ABANDONO)
    voz = EventoTelegram.objects.create(
        id_usuario_telegram=42,
        id_conversa_telegram=42,
        tipo=EventoTelegram.Tipo.VOZ,
        id_arquivo_cifrado=cifrar("arquivo"),
        recebido_em=agora - timedelta(days=7),
        resultado=Resultado.REPETIR,
    )
    ativa = EventoTelegram.objects.create(
        id_usuario_telegram=42,
        id_conversa_telegram=42,
        tipo=EventoTelegram.Tipo.VOZ,
        id_arquivo_cifrado=cifrar("arquivo"),
        recebido_em=voz.recebido_em,
        resultado=Resultado.PROCESSANDO,
    )
    robo.recuperar()
    pendente.refresh_from_db()
    assert pendente.resultado == Resultado.INCERTO and not pendente.conteudo_temporario_cifrado
    voz.refresh_from_db()
    assert voz.resultado == Resultado.FALHA and not voz.id_arquivo_cifrado
    ativa.refresh_from_db()
    assert ativa.resultado == Resultado.PROCESSANDO and ativa.id_arquivo_cifrado
