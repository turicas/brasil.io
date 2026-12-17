from datetime import timedelta
from io import StringIO
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from falae import robo
from falae.audio import armazenamento, exclusao
from falae.expurgo import expurgar
from falae.models import Audio, ConversaTelegram, EventoTelegram, Piloto
from falae.robo import tarefa
from falae.robo.protecao import cifrar
from falae.tests import test_conversa
from falae.tests.test_audio import sintetico
from falae.tests.test_conversa import entregar, executar, mensagem, paralelo, vincular
from project.contrib.telegram import TelegramAPIError, TelegramRateLimited

api = test_conversa.api
fila = test_conversa.fila
config = test_conversa.config

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("config")]
Resultado = EventoTelegram.Resultado
Tipo = EventoTelegram.Tipo


def comando(*args):
    saida = StringIO()
    call_command("reprocessar_audios_falae", *args, stdout=saida)
    return saida.getvalue()


@pytest.fixture
def falha(api, fila, monkeypatch):
    vincular()
    arquivo = sintetico("sine=frequency=430")
    api.download_file.side_effect = lambda identificador, caminho: caminho.write_bytes(arquivo)
    erro = ClientError(
        {"Error": {"Code": "XAmzContentSHA256Mismatch"}, "ResponseMetadata": {"HTTPStatusCode": 400}}, "PutObject"
    )
    monkeypatch.setattr(armazenamento, "armazenar", Mock(side_effect=erro))
    monkeypatch.setattr(armazenamento, "remover", Mock())
    monkeypatch.setattr(tarefa, "report_error", Mock())
    dados = mensagem(21, None, voice={"file_id": "privado"}, date=int(timezone.now().timestamp()) + 2)
    assert entregar(dados) == 200
    executar(fila)
    return EventoTelegram.objects.get(id_atualizacao_telegram=21)


def test_recupera_reserva_sem_apagar_aviso_ou_duplicar_confirmacao(falha, api, fila):
    audio = Audio.objects.get(evento=falha)
    aviso = EventoTelegram.objects.get(evento_origem=falha)
    assert aviso.resultado == Resultado.ENVIADO
    assert falha.id_arquivo_cifrado and "privado" not in falha.id_arquivo_cifrado
    Audio.objects.update(reservado_em=timezone.now() - timedelta(hours=1))
    assert not robo.recuperar() and not exclusao.recuperar()
    assert "Elegíveis: 1" in comando("--dry-run") and not fila
    armazenamento.armazenar.side_effect = None
    assert "Enfileirados: 1" in comando("--evento", str(falha.pk))
    assert "Enfileirados: 0" in comando() and len(fila) == 1
    executar(fila)
    assert "Elegíveis: 0" in comando("--dry-run")
    tarefa.processar(falha.pk)
    falha.refresh_from_db()
    assert falha.resultado == Resultado.PROCESSADO and not falha.id_arquivo_cifrado
    assert Audio.objects.disponiveis().get().pk == audio.pk
    assert [chamada.args[0] for chamada in armazenamento.armazenar.call_args_list] == [audio.chave_arquivo] * 2
    assert api.send_message.call_count == 2 and api.download_file.call_count == 2
    aviso.refresh_from_db()
    assert aviso.resultado == Resultado.ENVIADO and aviso.tipo == Tipo.FALHA_AUDIO
    assert EventoTelegram.objects.get(evento_origem=falha, tipo=Tipo.CONFIRMACAO).resultado == Resultado.ENVIADO


def test_falhou_novamente_sem_repetir_aviso(falha, api, fila):
    assert "Enfileirados: 1" in comando()
    executar(fila)
    assert api.send_message.call_count == 1
    assert tarefa.report_error.call_count == 2
    assert "Elegíveis: 1" in comando("--dry-run")


def test_reprocessamento_concorrente_reserva_apenas_uma_vez(falha, fila):
    paralelo(lambda codigo: comando("--evento", str(codigo)), falha.pk, falha.pk)
    assert len(fila) == 1


def test_vencimento_da_referencia_libera_reserva_sem_novo_aviso(falha, api, fila):
    agora = timezone.now()
    EventoTelegram.objects.filter(pk=falha.pk).update(recebido_em=agora - timedelta(days=7))
    Audio.objects.update(reservado_em=agora - timedelta(days=7))
    assert "Elegíveis: 0" in comando("--dry-run")
    tarefa.expurgar_transitorios(agora)
    falha.refresh_from_db()
    assert not falha.id_arquivo_cifrado and falha.resultado == Resultado.FALHA
    assert exclusao.recuperar() == 1
    executar(fila)
    assert Audio.objects.get().estado == Audio.Estado.EXCLUIDO
    assert api.send_message.call_count == 1


@pytest.mark.parametrize(
    "caso", ["expurgo", "pausa", "bloqueio", "revogacao", "excluido", "sem_referencia", "outro_robo", "aceite"]
)
def test_nao_reabre_contribuicao_inelegivel(falha, fila, caso):
    pessoa = Audio.objects.get().participante
    if caso == "expurgo":
        ConversaTelegram.objects.update(expurgo_pendente=True)
    elif caso == "pausa":
        Piloto.objects.update(pausado=True)
    elif caso == "bloqueio":
        ConversaTelegram.objects.update(bloqueado=True)
    elif caso == "revogacao":
        pessoa.usuario.groups.clear()
    elif caso == "excluido":
        Audio.objects.update(estado=Audio.Estado.EXCLUSAO_PENDENTE)
    elif caso == "sem_referencia":
        EventoTelegram.objects.filter(pk=falha.pk).update(id_arquivo_cifrado="")
    elif caso == "outro_robo":
        EventoTelegram.objects.filter(pk=falha.pk).update(robo="outro")
    elif caso == "aceite":
        pessoa.aceites.all().delete()
    assert "Elegíveis: 0" in comando("--dry-run")
    assert "Enfileirados: 0" in comando()
    assert not fila


def test_recupera_quando_o_redis_nao_aceita_o_trabalho(falha, fila, monkeypatch):
    with monkeypatch.context() as contexto:
        contexto.setattr(robo, "fila", Mock(side_effect=ConnectionError("privado")))
        with pytest.raises(CommandError, match="fila"):
            comando()
    assert not fila
    assert "Enfileirados: 1" in comando()


def test_recusa_depois_da_falha_nao_deixa_a_reserva_reprocessavel(falha, api, fila):
    api.download_file.side_effect = lambda identificador, caminho: caminho.write_bytes(b"invalido")
    comando()
    executar(fila)
    falha.refresh_from_db()
    assert falha.resultado == Resultado.PROCESSADO and not falha.id_arquivo_cifrado
    assert "Enfileirados: 0" in comando()
    assert Audio.objects.get().estado == Audio.Estado.EXCLUIDO
    assert api.send_message.call_count == 2


def test_erro_antes_da_reserva_nao_depende_de_audio_no_banco(fila, api, monkeypatch):
    vincular()
    monkeypatch.setattr(tarefa, "report_error", Mock())
    api.download_file.side_effect = RuntimeError("privado")
    assert entregar(mensagem(5, None, voice={"file_id": "privado"}, date=int(timezone.now().timestamp()) + 2)) == 200
    executar(fila)
    assert not Audio.objects.exists()
    assert "Elegíveis: 1" in comando("--dry-run")
    assert api.send_message.call_count == 1
    assert "reenviar" in api.send_message.call_args.args[1]
    assert "privado" not in comando("--dry-run")


def test_exclusao_integral_cancela_reprocessamento(falha, fila):
    pessoa = Audio.objects.get().participante
    expurgar("usuario", pessoa.usuario_id, confirmar=True)
    falha.refresh_from_db()
    assert not falha.id_arquivo_cifrado
    assert "Enfileirados: 0" in comando()
    executar(fila)
    expurgar("usuario", pessoa.usuario_id, confirmar=True)
    assert not EventoTelegram.objects.exists()


def test_fila_cheia_nao_reabre_eventos(falha, fila, monkeypatch):
    monkeypatch.setattr(robo, "fila", lambda nome: Mock(count=500))
    assert "Elegíveis: 1" in comando("--dry-run")
    with pytest.raises(CommandError, match="fila"):
        comando()
    assert "Elegíveis: 1" in comando("--dry-run")
    assert not fila


def test_invalida_apos_revogacao_entre_comando_e_execucao(falha, api, fila):
    comando()
    Audio.objects.get().participante.usuario.groups.clear()
    executar(fila)
    falha.refresh_from_db()
    assert not falha.id_arquivo_cifrado and not Audio.objects.disponiveis().exists()
    assert api.download_file.call_count == 1


def test_recusa_normal_nao_pode_ser_reprocessada(api, fila):
    vincular()
    api.download_file.side_effect = lambda identificador, caminho: caminho.write_bytes(b"invalido")
    assert entregar(mensagem(6, None, voice={"file_id": "privado"}, date=int(timezone.now().timestamp()) + 2)) == 200
    executar(fila)
    entrada = EventoTelegram.objects.get(id_atualizacao_telegram=6)
    assert entrada.resultado == Resultado.PROCESSADO and not entrada.id_arquivo_cifrado
    assert "Elegíveis: 0" in comando("--dry-run")


def test_respeita_espera_do_telegram_mesmo_apos_esgotar_tentativas(falha, fila, api):

    comando()
    EventoTelegram.objects.filter(pk=falha.pk).update(tentativas=tarefa.LIMITE - 1)
    api.download_file.side_effect = TelegramRateLimited("getFile", 120)
    executar(fila)
    falha.refresh_from_db()
    assert falha.resultado == Resultado.RECUPERAVEL
    assert "Elegíveis: 0" in comando("--dry-run")
    EventoTelegram.objects.filter(pk=falha.pk).update(proxima_tentativa_em=timezone.now() - timedelta(seconds=1))
    assert "Elegíveis: 1" in comando("--dry-run")


def test_falha_da_fila_apos_reserva_do_evento_nao_perde_o_trabalho(falha, fila, monkeypatch):
    with monkeypatch.context() as contexto:
        indisponivel = Mock(count=0)
        indisponivel.enqueue.side_effect = ConnectionError("privado")
        contexto.setattr(robo, "fila", lambda nome: indisponivel)
        with pytest.raises(CommandError, match="fila"):
            comando()
    falha.refresh_from_db()
    assert falha.resultado == Resultado.PENDENTE and falha.id_arquivo_cifrado
    armazenamento.armazenar.side_effect = None
    EventoTelegram.objects.filter(pk=falha.pk).update(recebido_em=timezone.now() - timedelta(minutes=5))
    assert robo.recuperar() == 1
    executar(fila)
    assert Audio.objects.disponiveis().count() == 1


def test_falha_definitiva_da_api_nao_conserva_identificador(falha, fila, api):

    api.download_file.side_effect = TelegramAPIError("getFile", 400)
    comando()
    executar(fila)
    falha.refresh_from_db()
    assert falha.resultado == Resultado.FALHA and not falha.id_arquivo_cifrado
    assert "Elegíveis: 0" in comando("--dry-run")


def test_pedido_de_exclusao_das_gravacoes_invalida_recuperacao(falha, fila):
    pessoa = Audio.objects.get().participante
    exclusao.excluir_tudo(pessoa)
    falha.refresh_from_db()
    assert not falha.id_arquivo_cifrado
    assert "Elegíveis: 0" in comando("--dry-run")


def test_reprocessamento_nao_faz_download_depois_da_validade(falha, fila, api):
    assert "Enfileirados: 1" in comando()
    EventoTelegram.objects.filter(pk=falha.pk).update(recebido_em=timezone.now() - timedelta(days=7))
    executar(fila)
    falha.refresh_from_db()
    assert not falha.id_arquivo_cifrado and falha.resultado == Resultado.FALHA
    assert api.download_file.call_count == 1 and api.send_message.call_count == 1


def test_reprocessamento_nao_baixa_apos_bloqueio_na_conversa(falha, fila, api):
    comando()
    ConversaTelegram.objects.update(bloqueado=True)
    executar(fila)
    assert api.download_file.call_count == 1 and api.send_message.call_count == 1


def test_dry_run_recusa_chave_ilegivel(falha, fila):
    EventoTelegram.objects.filter(pk=falha.pk).update(id_arquivo_cifrado="invalido")
    assert "Elegíveis: 0" in comando("--dry-run") and not fila


def test_reserva_nao_reabre_quando_o_arquivo_muda(falha, fila, api):
    outro = sintetico("sine=frequency=480")
    api.download_file.side_effect = lambda identificador, caminho: caminho.write_bytes(outro)
    comando()
    executar(fila)
    falha.refresh_from_db()
    assert falha.resultado == Resultado.PROCESSADO and not falha.id_arquivo_cifrado
    assert "mudou" in falha.motivo
    assert armazenamento.armazenar.call_count == 1 and not Audio.objects.disponiveis().exists()


def test_erro_de_transferencia_durante_expurgo_nao_retem_referencia(falha, api, fila):

    pessoa = Audio.objects.get().participante
    exclusoes = []

    def falhar(chave, caminho):
        exclusoes.append(expurgar("usuario", pessoa.usuario_id, confirmar=True))
        raise RuntimeError("privado")

    armazenamento.armazenar.side_effect = falhar
    comando()
    executar(fila)
    falha.refresh_from_db()
    assert not falha.id_arquivo_cifrado
    assert exclusoes[0].em_curso and falha.resultado == Resultado.SUPRIMIDO
    assert api.send_message.call_count == 1


def test_aviso_ainda_na_fila_nao_e_enviado_apos_recuperacao(falha, api, fila):

    aviso = falha.respostas.get()
    EventoTelegram.objects.filter(pk=aviso.pk).update(
        resultado=Resultado.FILA, conteudo_temporario_cifrado=cifrar("atrasado")
    )
    armazenamento.armazenar.side_effect = None
    comando()
    executar(fila)
    tarefa.processar(aviso.pk)
    aviso.refresh_from_db()
    assert aviso.resultado == Resultado.SUPRIMIDO and api.send_message.call_count == 2


def test_falha_apos_retomada_nao_estende_prazo(falha, fila):
    agora = timezone.now()
    inicio = agora - timedelta(days=6)
    EventoTelegram.objects.filter(pk=falha.pk).update(recebido_em=inicio)
    assert "Enfileirados: 1" in comando()
    executar(fila)
    falha.refresh_from_db()
    assert falha.recebido_em == inicio and falha.resultado == Resultado.RECUPERAVEL
    tarefa.expurgar_transitorios(inicio + timedelta(days=7))
    falha.refresh_from_db()
    assert not falha.id_arquivo_cifrado


def test_somente_evento_escolhido_e_reaberto(falha, fila):
    assert "Enfileirados: 0" in comando("--evento", str(falha.respostas.get().pk))
    assert not fila
    assert "Enfileirados: 1" in comando("--evento", str(falha.pk))
    assert len(fila) == 1 and fila[0][1] == falha.pk
