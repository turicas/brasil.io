import hashlib
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from itertools import count
from threading import Barrier
from unittest.mock import Mock

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, connections
from django.utils import timezone
from model_bakery import baker

from falae import robo
from falae.audio import armazenamento as destino
from falae.audio.exclusao import excluir_tudo, recuperar
from falae.audio.recepcao import receber
from falae.models import Audio, EventoTelegram, Marco, Perfil, Piloto, VinculoTelegram
from falae.templatetags.tempo_falae import duracao
from falae.tests.apoio import participante_ativo
from project.contrib.telegram import TelegramFileTooLarge, TelegramFileTruncated

pytestmark = pytest.mark.django_db
sequencia = count(1000)


def vincular(participante):
    codigo = next(sequencia)
    return baker.make(
        VinculoTelegram,
        participante=participante,
        id_conversa_telegram=codigo,
        id_usuario_telegram=codigo,
        bloqueado=False,
    )


def mensagem(vinculo):
    codigo = next(sequencia)
    return baker.make(
        EventoTelegram,
        id_conversa_telegram=vinculo.id_conversa_telegram,
        id_usuario_telegram=vinculo.id_usuario_telegram,
        id_mensagem_telegram=codigo,
        id_atualizacao_telegram=codigo,
        enviado_em=(timezone.now() + timedelta(seconds=2)).replace(microsecond=0),
        tipo=EventoTelegram.Tipo.VOZ,
        dados={},
    )


def gravacao(vinculo, duracao_ms=30000):
    evento = mensagem(vinculo)
    return Audio.objects.create(
        participante=vinculo.participante,
        perfil=vinculo.participante.perfis.first(),
        evento=evento,
        enviado_em=evento.enviado_em,
        duracao_ms=duracao_ms,
        estado=Audio.Estado.DISPONIVEL,
        disponibilizado_em=timezone.now(),
        chave_arquivo=f"chave-{evento.pk}",
        hash_calculado=hashlib.sha256(str(evento.pk).encode()).hexdigest(),
        tamanho_bytes=100,
    )


@pytest.fixture
def vinculo():
    return vincular(participante_ativo())


def sintetico(sinal):
    comando = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        sinal,
        "-t",
        "30",
        "-c:a",
        "libopus",
        "-f",
        "ogg",
        "-",
    ]
    return subprocess.run(comando, check=True, capture_output=True, timeout=5).stdout


@pytest.fixture(scope="module")
def voz():
    return sintetico("sine=frequency=600")


@pytest.fixture
def api(monkeypatch, voz):
    cliente = Mock()
    cliente.download_file.side_effect = lambda arquivo, caminho: caminho.write_bytes(voz)
    monkeypatch.setattr(robo, "bot", lambda: cliente)
    return cliente


@pytest.fixture(autouse=True)
def minio(monkeypatch):
    armazenamento = Mock()
    for nome in ("armazenar", "abrir", "remover"):
        monkeypatch.setattr(destino, nome, getattr(armazenamento, nome))
    return armazenamento


def test_recebe_original_uma_vez(api, vinculo, minio, voz):
    evento = mensagem(vinculo)
    caminhos = []

    def salvar(chave, caminho):
        assert caminho.read_bytes() == voz
        assert Audio.objects.get(chave_arquivo=chave).estado == Audio.Estado.RESERVADO
        caminhos.append(caminho)

    minio.armazenar.side_effect = salvar
    resposta = receber(evento, vinculo, "arquivo")
    assert resposta.count(duracao(30000)) == 2
    assert receber(evento, vinculo, "arquivo") == resposta
    assert len(caminhos) == 1 and not caminhos[0].exists()
    assert api.download_file.call_count == 1
    gravado = Audio.objects.disponiveis().get()
    assert gravado.hash_calculado == hashlib.sha256(voz).hexdigest()
    assert gravado.tamanho_bytes == len(voz)
    assert gravado.mensagem_confirmacao == resposta
    assert gravado.duracao_ms == 30000
    with pytest.raises(ValueError, match="já"):
        receber(mensagem(vinculo), vinculo, "outro")
    outro = vincular(participante_ativo())
    receber(mensagem(outro), outro, "arquivo")
    assert Audio.objects.disponiveis().count() == 2


@pytest.mark.parametrize(
    "erro,motivo",
    [(TelegramFileTooLarge("getFile"), "grande"), (b"invalido", "gravar e enviar novamente"), (None, "microfone")],
)
def test_recusa(api, minio, vinculo, erro, motivo):
    if isinstance(erro, Exception):
        api.download_file.side_effect = erro
    else:
        api.download_file.side_effect = lambda arquivo, caminho: caminho.write_bytes(erro or sintetico("anullsrc"))
    with pytest.raises(ValueError, match=motivo):
        receber(mensagem(vinculo), vinculo, "arquivo")
    assert not Audio.objects.exists()
    minio.armazenar.assert_not_called()


def test_falha_de_transferencia_nao_e_recusa(api, vinculo):
    api.download_file.side_effect = TelegramFileTruncated("downloadFile")
    with pytest.raises(TelegramFileTruncated):
        receber(mensagem(vinculo), vinculo, "arquivo")
    assert not Audio.objects.exists()


def test_perfil_vigente_no_inicio_do_segundo(api, vinculo):
    evento = mensagem(vinculo)
    anterior = vinculo.participante.perfis.get()
    novo = baker.make(
        Perfil,
        participante=vinculo.participante,
        pais="BR",
        uf="BA",
        municipio="Salvador",
        ano_nascimento=1993,
        sexo=1,
        versao=2,
    )
    Perfil.objects.filter(pk=novo.pk).update(criado_em=evento.enviado_em + timedelta(microseconds=1))
    receber(evento, vinculo, "arquivo")
    assert Audio.objects.get().perfil == anterior


def test_perfil_de_terceiro(vinculo):
    gravado = gravacao(vinculo)
    gravado.perfil = participante_ativo().perfis.get()
    with pytest.raises(ValidationError):
        gravado.save()


@pytest.mark.parametrize("impedimento", ["vinculo", "pausa", "grupo", "perfil", "aceite"])
def test_nao_baixa_se_envio_nao_autorizado(impedimento, api, vinculo):
    evento = mensagem(vinculo)
    depois = evento.enviado_em + timedelta(seconds=1)
    if impedimento == "pausa":
        Piloto.objects.update(aberto_desde=depois)
    if impedimento == "vinculo":
        VinculoTelegram.objects.update(criado_em=depois)
    if impedimento == "grupo":
        vinculo.participante.usuario.groups.clear()
    if impedimento == "perfil":
        vinculo.participante.perfis.update(criado_em=depois)
    if impedimento == "aceite":
        vinculo.participante.aceites.update(criado_em=depois)
    with pytest.raises(ValueError):
        receber(evento, vinculo, "arquivo")
    api.download_file.assert_not_called()


@pytest.mark.parametrize("limite,trecho", [(1800000, "meia hora"), (3600000, "primeira hora"), (36000000, "10 horas")])
def test_marco_pelo_total_exato_uma_vez(api, vinculo, limite, trecho):
    gravacao(vinculo, limite - 30001)
    assert trecho not in receber(mensagem(vinculo), vinculo, "arquivo")
    excluir_tudo(vinculo.participante)
    gravacao(vinculo, limite - 30000)
    evento = mensagem(vinculo)
    resposta = receber(evento, vinculo, "arquivo")
    assert trecho in resposta
    assert receber(evento, vinculo, "arquivo") == resposta
    excluir_tudo(vinculo.participante)
    gravacao(vinculo, limite - 30000)
    assert trecho not in receber(mensagem(vinculo), vinculo, "arquivo")
    assert Marco.objects.filter(limite_ms=limite).count() == 1


def test_retomada_mesma_chave_apos_falha(api, vinculo, minio):
    evento = mensagem(vinculo)
    minio.armazenar.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        receber(evento, vinculo, "arquivo")
    assert not Audio.objects.disponiveis().exists()
    chave = Audio.objects.get().chave_arquivo
    minio.armazenar.side_effect = None
    receber(evento, vinculo, "arquivo")
    assert Audio.objects.disponiveis().get().chave_arquivo == chave


@pytest.mark.parametrize("condicao", ["pausa", "revogacao", "exclusao"])
def test_interrupcao_no_upload(api, vinculo, minio, condicao):
    evento = mensagem(vinculo)

    def mudar(chave, caminho):
        if condicao == "pausa":
            Piloto.objects.update(pausado=True)
        if condicao == "revogacao":
            vinculo.participante.usuario.groups.clear()
        if condicao == "exclusao":
            excluir_tudo(vinculo.participante)

    minio.armazenar.side_effect = mudar
    with pytest.raises(ValueError):
        receber(evento, vinculo, "arquivo")
    assert Audio.objects.get().estado == Audio.Estado.EXCLUSAO_PENDENTE
    with pytest.raises(ValueError):
        receber(evento, vinculo, "arquivo")
    assert minio.armazenar.call_count == 1


@pytest.fixture
def fila(monkeypatch):
    import django_rq

    fila = Mock(count=0)
    monkeypatch.setattr(django_rq, "get_queue", lambda *args, **kwargs: fila)
    return fila


def test_exclusao_pendente_e_reenvio(api, vinculo, minio, fila, django_capture_on_commit_callbacks):
    evento = mensagem(vinculo)
    receber(evento, vinculo, "arquivo")
    primeiro = Audio.objects.get()
    with django_capture_on_commit_callbacks(execute=True):
        excluir_tudo(vinculo.participante)
    assert not Audio.objects.disponiveis().exists()
    with pytest.raises(ValueError):
        receber(evento, vinculo, "arquivo")
    receber(mensagem(vinculo), vinculo, "arquivo")
    assert Audio.objects.disponiveis().get().chave_arquivo != primeiro.chave_arquivo
    tarefa, *args = fila.enqueue.call_args.args
    minio.remover.side_effect = TimeoutError()
    tarefa(*args)
    antigo = Audio.objects.get(pk=primeiro.pk)
    assert antigo.chave_arquivo == primeiro.chave_arquivo and antigo.tentativas_exclusao == 1
    minio.remover.side_effect = None
    Audio.objects.filter(pk=primeiro.pk).update(proxima_tentativa_exclusao_em=timezone.now() - timedelta(minutes=5))
    recuperar()
    tarefa, *args = fila.enqueue.call_args.args
    tarefa(*args)
    tarefa(*args)
    antigo.refresh_from_db()
    assert antigo.estado == Audio.Estado.EXCLUIDO and antigo.excluido_em and not antigo.chave_arquivo
    assert antigo.perfil == primeiro.perfil and antigo.duracao_ms == primeiro.duracao_ms
    assert minio.remover.call_count == 2
    minio.remover.assert_called_with(primeiro.chave_arquivo)


def test_reserva_abandonada(api, vinculo, minio, fila):
    minio.armazenar.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        receber(mensagem(vinculo), vinculo, "arquivo")
    recuperar()
    fila.enqueue.assert_not_called()
    Audio.objects.update(reservado_em=timezone.now() - timedelta(days=1))
    recuperar()
    tarefa, *args = fila.enqueue.call_args.args
    tarefa(*args)
    assert Audio.objects.get().estado == Audio.Estado.EXCLUIDO


@pytest.mark.django_db(transaction=True)
def test_reserva_concorrente(api, vinculo, minio):
    barreira = Barrier(2, timeout=4)
    baixar = api.download_file.side_effect

    def simultaneo(*args):
        assert not connection.in_atomic_block
        barreira.wait()
        return baixar(*args)

    api.download_file.side_effect = simultaneo

    def gravar(evento):
        try:
            return receber(evento, vinculo, "arquivo")
        except ValueError as erro:
            return str(erro)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        respostas = list(executor.map(gravar, [mensagem(vinculo), mensagem(vinculo)], timeout=8))
    assert sum("já" in texto for texto in respostas) == 1
    assert Audio.objects.disponiveis().count() == 1
    assert minio.armazenar.call_count == 1
