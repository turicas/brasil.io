import hashlib
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
from itertools import count
from threading import Barrier
from unittest.mock import Mock

import pytest
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import DatabaseError, connection, connections
from django.template.loader import render_to_string
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from model_bakery import baker

from falae import robo
from falae.audio import armazenamento as destino
from falae.audio.exclusao import excluir_tudo, recuperar
from falae.audio.recepcao import receber
from falae.fila import FalhaDeFila
from falae.models import Aceite, Audio, CondicoesParticipacao, EventoTelegram, Marco, Perfil, Piloto, VinculoTelegram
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


@pytest.fixture
def navegador(client, vinculo):
    client.defaults["HTTP_USER_AGENT"] = "Mozilla/5.0"
    client.force_login(vinculo.participante.usuario)
    return client


@pytest.mark.parametrize(
    "cabecalho,intervalo,codigo",
    [
        (None, None, 200),
        ("bytes=5-14", "bytes=5-14", 206),
        ("bytes=90-", "bytes=90-99", 206),
        ("bytes=-10", "bytes=90-99", 206),
        ("bytes=100-120", None, 416),
        ("bytes=0-1,5-9", None, 416),
    ],
)
def test_ouvir_trecho(vinculo, navegador, minio, cabecalho, intervalo, codigo):
    gravado = gravacao(vinculo)
    corpo = BytesIO(b"a" * (10 if intervalo else 100))
    minio.abrir.return_value = {"Body": corpo}
    opcoes = {"HTTP_RANGE": cabecalho} if cabecalho else {}
    resposta = navegador.get(reverse("falae:ouvir", args=[gravado.pk]), **opcoes)
    assert resposta.status_code == codigo
    assert "private" in resposta["Cache-Control"]
    assert resposta["Accept-Ranges"] == "bytes"
    if codigo == 416:
        minio.abrir.assert_not_called()
        assert resposta["Content-Range"] == "bytes */100"
    else:
        minio.abrir.assert_called_once_with(gravado.chave_arquivo, intervalo)
        assert int(resposta["Content-Length"]) == (10 if intervalo else 100)
        assert resposta["Content-Type"] == "audio/ogg"
        if intervalo:
            assert resposta["Content-Range"] == intervalo.replace("=", " ") + "/100"
        assert b"".join(resposta.streaming_content) == b"a" * (10 if intervalo else 100)
        assert corpo.closed


def test_titular_nao_pode_abrir_alheios(vinculo, navegador, minio):
    outro = gravacao(vincular(participante_ativo()))
    for nome in ["ouvir", "excluir"]:
        assert navegador.get(reverse("falae:" + nome, args=[outro.pk])).status_code == 404
    assert navegador.post(reverse("falae:excluir", args=[outro.pk])).status_code == 404
    minio.abrir.assert_not_called()
    assert Audio.objects.disponiveis().exists()


def test_admin_restrito(vinculo, navegador, minio):
    usuario = vinculo.participante.usuario
    usuario.is_staff = True
    usuario.save()
    outro = gravacao(vincular(participante_ativo()))
    url = reverse("admin:falae_audio_ouvir", args=[outro.pk])
    assert navegador.get(url).status_code == 403
    minio.abrir.assert_not_called()
    usuario.is_superuser = True
    usuario.save()
    minio.abrir.return_value = {"Body": BytesIO(b"a" * 100)}
    assert navegador.get(reverse("falae:ouvir", args=[outro.pk])).status_code == 404
    assert navegador.get(url).status_code == 200
    assert url in navegador.get(reverse("admin:falae_audio_changelist")).content.decode()


def test_exclusao_individual(vinculo, navegador, fila, minio):
    gravado = gravacao(vinculo)
    Piloto.objects.update(pausado=True)
    url = reverse("falae:excluir", args=[gravado.pk]) + "?pagina=3"
    resposta = navegador.get(url)
    assert resposta.status_code == 200
    assert duracao(30000) in resposta.content.decode()
    assert Audio.objects.disponiveis().count() == 1
    resposta = navegador.post(url)
    assert resposta.url == reverse("falae:painel") + "?pagina=3"
    assert navegador.get(reverse("falae:ouvir", args=[gravado.pk])).status_code == 404
    assert navegador.get(url).status_code == 404
    minio.abrir.assert_not_called()


def test_exclusao_coletiva_mesmo_fora_do_grupo(vinculo, navegador, fila):
    gravado = gravacao(vinculo)
    vinculo.participante.usuario.groups.clear()
    assert navegador.get(reverse("falae:ouvir", args=[gravado.pk])).status_code in [302, 403, 404]
    url = reverse("falae:excluir_todos")
    resposta = navegador.get(url)
    assert resposta.status_code == 200
    assert duracao(30000) in resposta.content.decode()
    dados = {"selecao": resposta.context["selecao"], "confirmacao": "excluir"}
    assert navegador.post(url, dados).status_code == 200
    assert Audio.objects.disponiveis().count() == 1
    dados["confirmacao"] = "EXCLUIR"
    gravacao(vinculo)
    resposta = navegador.post(url, dados)
    assert resposta.status_code == 200
    assert Audio.objects.disponiveis().count() == 2
    assert "mudou" in resposta.content.decode()
    dados["selecao"] = resposta.context["selecao"]
    assert navegador.post(url, dados).url == reverse("falae:inicio")
    assert not Audio.objects.disponiveis().exists()
    assert VinculoTelegram.objects.filter(pk=vinculo.pk).exists()
    assert vinculo.participante.perfis.exists()


def test_listagem_sem_consultas_adicionais(vinculo, navegador):
    for quantidade in (1, 19):
        for indice in range(quantidade):
            gravacao(vinculo)
        pagina = Paginator(vinculo.participante.audios.disponiveis(), 20).page(1)
        with CaptureQueriesContext(connection) as consultas:
            html = render_to_string("falae/_gravacoes.html", {"pagina": pagina, "participante": vinculo.participante})
        assert len(consultas) == 1
        assert html.count("<audio") == pagina.paginator.count


def test_aceite_renovado_depois_do_envio_nao_retroage(api, vinculo):
    evento = mensagem(vinculo)
    versao = baker.make(
        CondicoesParticipacao,
        publicada_por=vinculo.participante.usuario,
        publicada_em=timezone.now(),
        exige_aceite=True,
    )
    aceite = baker.make(Aceite, participante=vinculo.participante, condicoes=versao)
    Aceite.objects.filter(pk=aceite.pk).update(criado_em=evento.enviado_em + timedelta(seconds=1))
    with pytest.raises(ValueError, match="aceite"):
        receber(evento, vinculo, "arquivo")
    api.download_file.assert_not_called()


def test_remove_referencias_aninhadas(vinculo, fila):
    gravado = gravacao(vinculo)
    dados = {
        "message": {"voice": {"file_id": "chave", "duration": 30}, "reply_to_message": {"voice": {"file_id": "outra"}}}
    }
    EventoTelegram.objects.filter(pk=gravado.evento_id).update(dados=dados)
    excluir_tudo(vinculo.participante)
    recuperar()
    tarefa, *args = fila.enqueue.call_args.args
    tarefa(*args)
    gravado.evento.refresh_from_db()
    assert "file_id" not in str(gravado.evento.dados)
    assert gravado.evento.dados["message"]["voice"]["duration"] == 30


def test_fila_indisponivel_e_tentativas_esgotadas(
    vinculo, fila, minio, monkeypatch, django_capture_on_commit_callbacks
):
    from falae.audio import exclusao

    relatar = Mock()
    monkeypatch.setattr(exclusao, "report_error", relatar)
    gravado = gravacao(vinculo)
    fila.enqueue.side_effect = ConnectionError("segredo")
    with django_capture_on_commit_callbacks(execute=True):
        excluir_tudo(vinculo.participante)
    assert not Audio.objects.disponiveis().exists()
    assert relatar.call_count == 1
    fila.enqueue.side_effect = None
    minio.remover.side_effect = TimeoutError("segredo")
    for tentativa in range(8):
        Audio.objects.filter(pk=gravado.pk).update(proxima_tentativa_exclusao_em=timezone.now())
        assert recuperar() == 1
        tarefa, *args = fila.enqueue.call_args.args
        tarefa(*args)
        assert recuperar() == 0
    assert relatar.call_count == 2
    assert "segredo" not in str(relatar.call_args_list)
    gravado.refresh_from_db()
    assert gravado.chave_arquivo and gravado.estado == Audio.Estado.EXCLUSAO_PENDENTE


@pytest.mark.django_db(transaction=True)
def test_nao_remove_objeto_enquanto_grava(api, vinculo, minio, fila):
    evento = mensagem(vinculo)

    def exclusao_durante_transferencia():
        try:
            excluir_tudo(vinculo.participante)
            tarefa, *args = fila.enqueue.call_args.args
            tarefa(*args)
        finally:
            connections.close_all()

    def salvar(chave, caminho):
        assert not connection.in_atomic_block
        with ThreadPoolExecutor(max_workers=1) as executor:
            executor.submit(exclusao_durante_transferencia).result(timeout=4)
        minio.remover.assert_not_called()

    minio.armazenar.side_effect = salvar
    with pytest.raises(ValueError):
        receber(evento, vinculo, "arquivo")
    assert not Audio.objects.disponiveis().exists()
    recuperar()
    tarefa, *args = fila.enqueue.call_args.args
    tarefa(*args)
    assert Audio.objects.get().estado == Audio.Estado.EXCLUIDO
    assert minio.remover.call_count == 1


def test_retomada_apos_rollback_da_confirmacao(api, vinculo, minio):
    gravacao(vinculo, 1770000)
    evento = mensagem(vinculo)

    def interromper(executar, sql, parametros, varios, contexto):
        if sql.startswith('UPDATE "falae_audio"') and "mensagem_confirmacao" in sql:
            raise DatabaseError()
        return executar(sql, parametros, varios, contexto)

    with connection.execute_wrapper(interromper), pytest.raises(DatabaseError):
        receber(evento, vinculo, "arquivo")
    assert not Marco.objects.exists()
    assert Audio.objects.disponiveis().count() == 1
    assert "meia hora" in receber(evento, vinculo, "arquivo")
    assert len({chamada.args[0] for chamada in minio.armazenar.call_args_list}) == 1
    assert Marco.objects.count() == 1


def test_admin_sem_consulta_por_gravacao(vinculo, navegador):
    usuario = vinculo.participante.usuario
    usuario.is_staff = usuario.is_superuser = True
    usuario.save()
    url = reverse("admin:falae_audio_changelist")
    consultas = []
    navegador.get(url)
    for quantidade in (1, 19):
        for indice in range(quantidade):
            gravacao(vinculo)
        with CaptureQueriesContext(connection) as capturadas:
            resposta = navegador.get(url)
        assert resposta.status_code == 200
        consultas.append(len(capturadas))
    assert consultas[0] == consultas[1]


@pytest.mark.django_db(transaction=True)
def test_duas_contribuicoes_cruzam_o_mesmo_marco(vinculo, api):
    gravacao(vinculo, 1770000)
    barreira = Barrier(2, timeout=4)
    sinais = {str(indice): sintetico(f"sine=frequency={indice}") for indice in (350, 450)}

    def baixar(codigo, caminho):
        barreira.wait()
        caminho.write_bytes(sinais[codigo])

    api.download_file.side_effect = baixar

    def gravar(entrada):
        evento, codigo = entrada
        try:
            return receber(evento, vinculo, codigo)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        respostas = list(executor.map(gravar, [(mensagem(vinculo), codigo) for codigo in sinais], timeout=8))
    assert sum("meia hora" in texto for texto in respostas) == 1
    assert Marco.objects.count() == 1
    assert Audio.objects.disponiveis().count() == 3
    assert any("00:30:30" in texto for texto in respostas)


def test_sem_permissao_para_gravacao_fora_da_conversa(vinculo, api):
    outra = vincular(participante_ativo())
    evento = mensagem(outra)
    with pytest.raises(ValueError):
        receber(evento, vinculo, "arquivo")
    api.download_file.assert_not_called()


def test_erro_minio_nao_expoe_detalhes(vinculo, navegador, minio):
    gravado = gravacao(vinculo)
    url = reverse("falae:ouvir", args=[gravado.pk])
    minio.abrir.side_effect = RuntimeError("segredo")
    resposta = navegador.head(url)
    assert resposta.status_code == 200 and resposta["Content-Length"] == "100"
    minio.abrir.assert_not_called()
    resposta = navegador.get(url)
    assert resposta.status_code == 503 and b"segredo" not in resposta.content


@pytest.mark.parametrize("codigo", [0, 2**65])
def test_identificador_invalido(navegador, codigo):
    for nome in ["excluir", "ouvir"]:
        assert navegador.get(reverse("falae:" + nome, args=[codigo])).status_code == 404


def test_ignora_reentrega_simultanea(api, vinculo, minio):
    evento = mensagem(vinculo)

    def concorrente(chave, caminho):
        def repetir():
            try:
                with pytest.raises(RuntimeError):
                    receber(evento, vinculo, "arquivo")
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as executor:
            executor.submit(repetir).result(timeout=4)

    minio.armazenar.side_effect = concorrente
    receber(evento, vinculo, "arquivo")
    assert minio.armazenar.call_count == 1


def test_publicacao_respeita_bloqueio_durante_analise(api, vinculo, minio):
    baixar = api.download_file.side_effect

    def bloquear(*args):
        VinculoTelegram.objects.filter(pk=vinculo.pk).update(bloqueado=True)
        return baixar(*args)

    api.download_file.side_effect = bloquear
    with pytest.raises(ValueError):
        receber(mensagem(vinculo), vinculo, "arquivo")
    minio.armazenar.assert_not_called()


def test_reentrega_nao_mistura_participantes(vinculo, api):
    evento = mensagem(vinculo)
    receber(evento, vinculo, "arquivo")
    outro = vincular(participante_ativo())
    with pytest.raises(ValueError):
        receber(evento, outro, "arquivo")
    assert api.download_file.call_count == 1


def test_admin_consulta_nao_permite_exclusao(vinculo, navegador):
    gravado = gravacao(vinculo)
    usuario = vinculo.participante.usuario
    usuario.is_staff = usuario.is_superuser = True
    usuario.save()
    url = reverse("admin:falae_audio_change", args=[gravado.pk])
    resposta = navegador.get(url)
    assert resposta.status_code == 200 and gravado.chave_arquivo not in resposta.content.decode()
    assert navegador.post(url, {"chave_arquivo": "alterada"}).status_code == 403
    assert navegador.post(reverse("admin:falae_audio_delete", args=[gravado.pk]), {"post": "yes"}).status_code == 403
    assert Audio.objects.get().chave_arquivo == gravado.chave_arquivo


@pytest.mark.parametrize("truncado", [True, False])
def test_bot_api_em_blocos(monkeypatch, voz, minio, vinculo, truncado):
    from unittest.mock import MagicMock

    from project.contrib.telegram import TelegramBot

    cliente = TelegramBot("bot-ficticio")
    monkeypatch.setattr(robo, "bot", lambda: cliente)
    cliente.session = MagicMock()
    info = cliente.session.request.return_value
    info.status_code = 200
    info.json.return_value = {"ok": True, "result": {"file_size": len(voz), "file_path": "voice/file.ogg"}}
    resposta = cliente.session.get.return_value.__enter__.return_value
    resposta.status_code = 200
    resposta.headers = {"Content-Length": str(len(voz))}
    resposta.iter_content.return_value = [voz[:300], voz[300:-1] if truncado else voz[300:]]
    evento = mensagem(vinculo)
    if truncado:
        with pytest.raises(TelegramFileTruncated):
            receber(evento, vinculo, "arquivo")
        minio.armazenar.assert_not_called()
    else:
        assert duracao(30000) in receber(evento, vinculo, "arquivo")
        assert Audio.objects.get().tamanho_bytes == len(voz)
    assert cliente.session.request.call_args.args[1].endswith("/getFile")
    assert cliente.session.get.call_args.kwargs["stream"]


def test_duracao_acumulada_nao_reinicia_a_cada_dia():
    assert duracao(3_600_000_500) == "1000:00:00"
    assert duracao(1_799_999) == "00:29:59"
    assert duracao(None) == "00:00:00"


def test_fila_respeita_capacidade(vinculo, fila):
    gravacao(vinculo)
    excluir_tudo(vinculo.participante)
    fila.count = 500
    with pytest.raises(FalhaDeFila):
        recuperar()
    fila.enqueue.assert_not_called()
    fila.count = 499
    assert recuperar() == 1
    assert not Audio.objects.disponiveis().exists()


def test_intervalo_negativo_nao_exibe_hora_negativa(vinculo, navegador):
    from falae.models import Lembrete

    gravado = gravacao(vinculo)
    gravado.lembrete = baker.make(
        Lembrete, participante=gravado.participante, enviado_em=gravado.enviado_em + timedelta(seconds=1)
    )
    gravado.save(update_fields=["lembrete"])
    usuario = vinculo.participante.usuario
    usuario.is_staff = usuario.is_superuser = True
    usuario.save()
    pagina = navegador.get(reverse("admin:falae_audio_change", args=[gravado.pk])).content.decode()
    assert "-1:59:59" not in pagina and "00:00:00" in pagina


def test_erro_ao_liberar_trava_nao_oculta_falha_da_transferencia(monkeypatch):
    from unittest.mock import MagicMock

    from django.db import OperationalError

    from falae.audio.bloqueio import transferencia

    cursor = MagicMock()
    cursor.__enter__.return_value = cursor
    cursor.fetchone.return_value = (True,)
    cursor.execute.side_effect = [None, OperationalError("conexão perdida")]
    monkeypatch.setattr("falae.audio.bloqueio.connection.cursor", lambda: cursor)
    with pytest.raises(TimeoutError, match="transferência"):
        with transferencia(1):
            raise TimeoutError("transferência")


def test_exclusao_volta_a_pagina_sem_separador_de_milhar(vinculo):
    pagina = Paginator([gravacao(vinculo)] * 1000, 1).page(1000)
    assert '?pagina=1000"' in render_to_string("falae/_gravacoes.html", {"pagina": pagina})


def test_interrupcao_na_ultima_remocao_nao_reinicia_tentativas(vinculo, fila, minio, monkeypatch):
    from falae.audio import exclusao

    alerta = Mock()
    monkeypatch.setattr(exclusao, "report_error", alerta)
    gravado = gravacao(vinculo)
    excluir_tudo(vinculo.participante)
    Audio.objects.update(tentativas_exclusao=exclusao.MAX_TENTATIVAS - 1)
    minio.remover.side_effect = KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        exclusao.remover(gravado.pk)
    assert recuperar() == 0
    Audio.objects.update(proxima_tentativa_exclusao_em=timezone.now() - timedelta(minutes=1))
    assert recuperar() == recuperar() == 0
    exclusao.remover(gravado.pk)
    minio.remover.assert_called_once()
    alerta.assert_called_once()
    assert alerta.call_args.args[1]["audio_id"] == gravado.pk


def test_reserva_antiga_com_voz_em_retentativa_nao_e_abandono(vinculo, fila):
    gravado = gravacao(vinculo)
    Audio.objects.update(estado=Audio.Estado.RESERVADO, reservado_em=timezone.now() - timedelta(hours=1))
    EventoTelegram.objects.filter(pk=gravado.evento_id).update(
        resultado=EventoTelegram.Resultado.REPETIR, id_arquivo_cifrado="referência", proxima_tentativa_em=timezone.now()
    )
    assert recuperar() == 0
    EventoTelegram.objects.filter(pk=gravado.evento_id).update(
        resultado=EventoTelegram.Resultado.FALHA, id_arquivo_cifrado=""
    )
    assert recuperar() == 1
