from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from unittest.mock import Mock

import pytest
from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError, connection, connections, transaction
from django.test import Client, RequestFactory
from django.utils import timezone
from model_bakery import baker

from falae import robo
from falae.acesso import convite_da_requisicao, esta_convidado
from falae.audio import exclusao
from falae.lembrete.envio import enviar
from falae.models import (
    Aceite,
    Audio,
    ConversaTelegram,
    EventoTelegram,
    Lembrete,
    Marco,
    Participante,
    Perfil,
    Piloto,
    PreferenciaLembrete,
    Rejeicao,
    SolicitacaoVinculo,
    VinculoTelegram,
)
from falae.robo.protecao import calcular_hmac
from falae.robo.resposta import responder
from falae.robo.tarefa import processar
from falae.tests.apoio import abrir_piloto, convidar, participante_ativo
from falae.tests.test_conversa import SEGREDO, entregar, mensagem

pytestmark = pytest.mark.django_db


def executar(tipo, identificador, confirmar=False):
    saida = StringIO()
    argumentos = [tipo, str(identificador)]
    if confirmar:
        argumentos.extend(["--confirmar", f"EXCLUIR:{tipo}:{identificador}"])
    call_command("excluir_dados_falae", *argumentos, stdout=saida)
    return saida.getvalue()


def evento(telegram, **campos):
    ConversaTelegram.objects.get_or_create(id_usuario_telegram=telegram, id_conversa_telegram=telegram)
    return EventoTelegram.objects.create(
        id_usuario_telegram=telegram, id_conversa_telegram=telegram, tipo=EventoTelegram.Tipo.TEXTO, **campos
    )


def vincular(telegram):
    pessoa = participante_ativo()
    VinculoTelegram.objects.create(participante=pessoa, id_usuario_telegram=telegram, id_conversa_telegram=telegram)
    PreferenciaLembrete.objects.create(participante=pessoa)
    return pessoa


def gravar(pessoa, estado=Audio.Estado.DISPONIVEL):
    origem = evento(pessoa.vinculo.id_usuario_telegram, resultado=EventoTelegram.Resultado.PROCESSADO)
    return Audio.objects.create(
        participante=pessoa,
        evento=origem,
        perfil=pessoa.perfis.get(),
        enviado_em=timezone.now(),
        duracao_ms=3000,
        tamanho_bytes=500,
        estado=estado,
        hash_calculado=str(origem.pk),
        chave_arquivo=f"arquivo-{origem.pk}",
    )


def solicitar(pessoa, telegram):
    return SolicitacaoVinculo.objects.create(
        participante=pessoa,
        hmac_token=f"pedido-{pessoa.pk}",
        id_usuario_telegram=telegram,
        id_conversa_telegram=telegram,
        expira_em=timezone.now() + timedelta(minutes=5),
        hmac_codigo="temporário",
    )


@pytest.fixture(autouse=True)
def fila(monkeypatch):
    fila = Mock(count=0)
    monkeypatch.setattr(robo, "fila", lambda nome="telegram": fila)
    monkeypatch.setattr(exclusao.armazenamento, "remover", Mock())
    monkeypatch.setattr(robo, "bot", Mock())
    return fila


def test_simulacao_e_confirmacao_vinculada_ao_alvo(fila, django_capture_on_commit_callbacks):
    pessoa = vincular(123)
    pessoa.usuario.email = "pessoa@example.org"
    pessoa.usuario.save(update_fields=["email"])
    audio = gravar(pessoa)
    with django_capture_on_commit_callbacks(execute=True):
        resumo = executar("usuario", pessoa.usuario_id)
        assert "Simulação" in resumo and "Gravações: 1" in resumo
        assert audio.chave_arquivo not in resumo and pessoa.usuario.email not in resumo
        with pytest.raises(CommandError):
            call_command(
                "excluir_dados_falae", "usuario", str(pessoa.usuario_id), "--confirmar", "EXCLUIR:telegram:123"
            )
    assert esta_convidado(pessoa.usuario)
    assert pessoa.audios.disponiveis().exists()
    fila.enqueue.assert_not_called()


def test_suspende_ate_remocao_fisica_e_preserva_outra_pessoa(fila, django_capture_on_commit_callbacks):
    pessoa = vincular(123)
    usuario = pessoa.usuario
    outro_grupo = Group.objects.create(name="Outro")
    usuario.groups.add(outro_grupo)
    outra = vincular(987)
    intacto = gravar(outra)
    audios = [gravar(pessoa), gravar(pessoa, Audio.Estado.RESERVADO)]
    Marco.objects.create(participante=pessoa, limite_ms=1800000)
    pedido = solicitar(pessoa, 123)
    saida = evento(
        123,
        direcao=EventoTelegram.Direcao.SAIDA,
        resultado=EventoTelegram.Resultado.FILA,
        conteudo_temporario_cifrado="mensagem",
    )
    item = baker.make(Lembrete, participante=pessoa, periodo=Lembrete.Periodo.MANHA, estado=Lembrete.Estado.RESERVADO)
    audios[0].lembrete = item
    audios[0].save(update_fields=["lembrete"])
    baker.make(Rejeicao, audio=audios[0], rejeitada_por=baker.make(User, is_superuser=True), motivo="Mídia inadequada")
    with django_capture_on_commit_callbacks(execute=True), pytest.raises(CommandError, match="pendente"):
        executar("usuario", usuario.pk, True)
    assert not esta_convidado(usuario)
    assert not PreferenciaLembrete.objects.get(participante=pessoa).ativa
    assert pessoa.audios.filter(estado=Audio.Estado.EXCLUSAO_PENDENTE).count() == 2
    assert pessoa.perfis.exists() and pessoa.aceites.exists()
    assert VinculoTelegram.objects.filter(participante=pessoa).exists()
    assert not SolicitacaoVinculo.objects.get(pk=pedido.pk).vigente()
    assert fila.enqueue.call_count == 2
    processar(saida.pk)
    enviar(item.pk)
    robo.bot.assert_not_called()
    assert EventoTelegram.objects.get(pk=saida.pk).conteudo_temporario_cifrado == ""
    exclusao.remover(audios[0].pk)
    exclusao.armazenamento.remover.side_effect = OSError
    exclusao.remover(audios[1].pk)
    with pytest.raises(CommandError, match="pendente"):
        executar("usuario", usuario.pk, True)
    assert pessoa.audios.get(pk=audios[1].pk).chave_arquivo == audios[1].chave_arquivo
    exclusao.armazenamento.remover.side_effect = None
    pessoa.audios.filter(pk=audios[1].pk).update(proxima_tentativa_exclusao_em=timezone.now())
    exclusao.remover(audios[1].pk)
    executar("usuario", usuario.pk, True)
    executar("usuario", usuario.pk, True)
    processar(saida.pk)
    enviar(item.pk)
    exclusao.remover(audios[0].pk)
    robo.bot.assert_not_called()
    assert exclusao.armazenamento.remover.call_count == 3
    assert User.objects.get(pk=usuario.pk).is_active
    assert list(usuario.groups.all()) == [outro_grupo]
    assert not Participante.objects.filter(usuario=usuario).exists()
    assert not Rejeicao.objects.filter(audio_id=audios[0].pk).exists()
    for modelo in (Aceite, Perfil, Marco, Audio, Lembrete, PreferenciaLembrete, VinculoTelegram, SolicitacaoVinculo):
        assert not modelo.objects.filter(participante=pessoa).exists()
    assert not ConversaTelegram.objects.filter(id_usuario_telegram=123).exists()
    assert not EventoTelegram.objects.filter(id_usuario_telegram=123).exists()
    assert esta_convidado(outra.usuario)
    assert outra.audios.disponiveis().get() == intacto
    assert intacto.evento == EventoTelegram.objects.get(id_usuario_telegram=987)


def test_apenas_convite_durante_pausa():
    usuario = baker.make(User, is_active=True)
    convidar(usuario)
    executar("usuario", usuario.pk, True)
    assert not esta_convidado(usuario)
    assert Piloto.atual().pausado


def test_exclui_primeira_conversa_sem_conta_inclusive_edicao_e_resposta(settings, monkeypatch, fila):
    from falae.tests.test_conversa import executar as processar_fila

    settings.FALAE_TELEGRAM_BOT_TOKEN = "123:teste"
    settings.FALAE_TELEGRAM_BOT_USERNAME = "falae_bot"
    settings.FALAE_TELEGRAM_WEBHOOK_TOKEN = SEGREDO
    tarefas = []
    fila.enqueue.side_effect = lambda funcao, chave, **opcoes: tarefas.append((funcao, chave))
    monkeypatch.setattr(robo, "fila", lambda nome="telegram": fila)
    robo.bot().send_message.return_value = {"message_id": 99}
    assert entregar(mensagem(1, "Primeira mensagem", usuario=123)) == 200
    edicao = mensagem(2, "Edição", usuario=123, message_id=11)
    edicao["edited_message"] = edicao.pop("message")
    assert entregar(edicao) == 200
    processar_fila(tarefas)
    entrada = EventoTelegram.objects.get(id_atualizacao_telegram=1)
    assert entrada.dados["message"]["text"] == "Primeira mensagem" and entrada.respostas.get().dados["texto"]
    assert EventoTelegram.objects.get(edicao=True).dados["edited_message"]["text"] == "Edição"
    alheio = evento(987, dados={"texto": "preservar"})
    executar("telegram", 123, True)
    assert not ConversaTelegram.objects.filter(id_usuario_telegram=123).exists()
    assert list(EventoTelegram.objects.all()) == [alheio]
    assert EventoTelegram.objects.get().dados == {"texto": "preservar"}


def test_exclusao_remove_so_os_eventos_do_titular_no_grupo(settings, fila):
    settings.FALAE_TELEGRAM_BOT_TOKEN = "123:teste"
    settings.FALAE_TELEGRAM_WEBHOOK_TOKEN = SEGREDO
    grupo = {"id": -1001, "type": "group"}
    for numero, titular in enumerate((123, 987), 1):
        assert entregar(mensagem(numero, "Olá", usuario=titular, chat=grupo)) == 200
    evento(123)
    assert EventoTelegram.objects.count() == 3
    executar("telegram", 123, True)
    assert EventoTelegram.objects.get().id_usuario_telegram == 987
    assert not ConversaTelegram.objects.exists()
    fila.enqueue.assert_not_called()


def test_telegram_sem_vinculo_remove_historico_e_invalida_reserva_sem_excluir_participante():
    pessoa = participante_ativo()
    pedido = solicitar(pessoa, 123)
    origem = evento(123, solicitacao_vinculo=pedido, dados={"nome": "Pessoa"})
    resposta = evento(
        123, direcao=EventoTelegram.Direcao.SAIDA, evento_origem=origem, resultado=EventoTelegram.Resultado.REPETIR
    )
    alheio = evento(987)
    executar("telegram", 123, True)
    processar(origem.pk)
    processar(resposta.pk)
    robo.bot.assert_not_called()
    assert not ConversaTelegram.objects.filter(id_usuario_telegram=123).exists()
    assert list(EventoTelegram.objects.all()) == [alheio]
    assert not SolicitacaoVinculo.objects.filter(id_usuario_telegram=123).exists()
    assert not SolicitacaoVinculo.objects.filter(id_conversa_telegram=123).exists()
    assert esta_convidado(pessoa.usuario) and pessoa.perfis.exists()


def test_solicitacao_nao_prova_titularidade_da_conversa():
    pessoa = participante_ativo()
    pedido = solicitar(pessoa, 123)
    alheio = evento(123, solicitacao_vinculo=pedido, dados={"texto": "preservar"})
    codigo = evento(
        123,
        solicitacao_vinculo=pedido,
        direcao=EventoTelegram.Direcao.SAIDA,
        conteudo_temporario_cifrado="código cifrado",
    )
    EventoTelegram.objects.filter(pk=codigo.pk).update(tipo=EventoTelegram.Tipo.CODIGO)
    executar("usuario", pessoa.usuario_id, True)
    codigo.refresh_from_db()
    assert codigo.resultado == EventoTelegram.Resultado.SUPRIMIDO and not codigo.conteudo_temporario_cifrado
    alheio.refresh_from_db()
    assert alheio.dados == {"texto": "preservar"} and alheio.solicitacao_vinculo_id is None
    assert ConversaTelegram.objects.filter(id_usuario_telegram=123).exists()


def test_recusa_telegram_vinculado_e_cascata_entre_conversas():
    pessoa = vincular(123)
    origem = evento(123)
    resposta = evento(987, evento_origem=origem, direcao=EventoTelegram.Direcao.SAIDA)
    with pytest.raises(CommandError):
        executar("telegram", 123, True)
    with pytest.raises(CommandError):
        executar("usuario", pessoa.usuario_id, True)
    assert esta_convidado(pessoa.usuario)
    assert EventoTelegram.objects.filter(pk=resposta.pk).exists()


@pytest.mark.parametrize("estado", [EventoTelegram.Resultado.PROCESSANDO, EventoTelegram.Resultado.ENVIANDO])
def test_aguarda_operacao_do_robo_sem_reativar_fila(estado):
    ativo = evento(123, resultado=estado)
    espera = evento(123, resultado=EventoTelegram.Resultado.REPETIR, conteudo_temporario_cifrado="temporário")
    with pytest.raises(CommandError, match="pendente"):
        executar("telegram", 123, True)
    assert EventoTelegram.objects.get(pk=ativo.pk).resultado == estado
    assert EventoTelegram.objects.get(pk=espera.pk).resultado == EventoTelegram.Resultado.SUPRIMIDO
    EventoTelegram.objects.filter(pk=ativo.pk).update(resultado=EventoTelegram.Resultado.PROCESSADO)
    executar("telegram", 123, True)
    assert not EventoTelegram.objects.filter(id_usuario_telegram=123).exists()


def test_aguarda_lembrete_que_ja_saiu_da_fila():
    pessoa = vincular(123)
    item = baker.make(Lembrete, participante=pessoa, periodo=Lembrete.Periodo.MANHA, estado=Lembrete.Estado.ENVIANDO)
    with pytest.raises(CommandError, match="pendente"):
        executar("usuario", pessoa.usuario_id, True)
    assert not esta_convidado(pessoa.usuario)
    assert VinculoTelegram.objects.filter(participante=pessoa).exists()
    Lembrete.objects.filter(pk=item.pk).update(estado=Lembrete.Estado.INCERTO)
    executar("usuario", pessoa.usuario_id, True)
    assert not Participante.objects.filter(pk=pessoa.pk).exists()


@pytest.fixture
def telegram(settings):
    settings.ENV_TYPE = "development"
    settings.FALAE_TELEGRAM_BOT_TOKEN = "123:teste"
    settings.FALAE_TELEGRAM_BOT_USERNAME = "falae_bot"
    settings.FALAE_TELEGRAM_WEBHOOK_TOKEN = SEGREDO


def outra_conexao(funcao, *args):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET lock_timeout = '1s'")
            cursor.execute("SET statement_timeout = '3s'")
        return funcao(*args)
    finally:
        connections.close_all()


@pytest.mark.django_db(transaction=True)
def test_outro_participante_contribui_antes_do_commit_do_expurgo(telegram, monkeypatch):
    from falae.audio.recepcao import receber
    from falae.tests.test_audio import sintetico

    titular = vincular(123)
    outra = vincular(987)
    evento(123)
    voz = sintetico("sine=frequency=600")
    robo.bot().download_file.side_effect = lambda arquivo, caminho: caminho.write_bytes(voz)
    monkeypatch.setattr(exclusao.armazenamento, "armazenar", Mock())
    instante = int(timezone.now().timestamp()) + 2

    def contribuir():
        assert entregar(mensagem(1, None, 987, voice={"file_id": "teste"}, date=instante)) == 200
        entrada = EventoTelegram.objects.get(id_atualizacao_telegram=1)
        assert entrada.id_arquivo_cifrado
        receber(entrada, outra.vinculo, "teste")
        assert outra.audios.disponiveis().exists()

    with ThreadPoolExecutor(max_workers=1) as executor, transaction.atomic():
        executar("usuario", titular.usuario_id, True)
        executor.submit(outra_conexao, contribuir).result(timeout=9)
    assert not Participante.objects.filter(pk=titular.pk).exists()
    assert outra.audios.disponiveis().count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("caso", ["privada", "grupo", "desconhecido", "previa", "terceiro"])
def test_expurgo_nao_passa_por_primeira_entrega_nao_confirmada(telegram, caso):
    dados = mensagem(1, "Primeira mensagem", 123)
    cliente = Client()
    if caso == "grupo":
        dados["message"]["chat"] = {"id": -987, "type": "group"}
    elif caso == "desconhecido":
        dados = {"update_id": 1, "outro": {"from": {"id": 123}, "text": "Primeira mensagem"}}
    elif caso in ("previa", "terceiro"):
        modo = "identificar" if caso == "previa" else "registrar"
        cliente = Client(HTTP_X_FALAE_HOMOLOGACAO=modo)
    with ThreadPoolExecutor(max_workers=1) as executor, transaction.atomic():
        assert entregar(dados, cliente) == 200
        anterior = EventoTelegram.objects.get()
        # A outra conexão não pode confirmar a exclusão sem enxergar este evento.
        with pytest.raises(CommandError, match="banco|andamento"):
            executor.submit(outra_conexao, executar, "telegram", 123, True).result(timeout=5)
    executar("telegram", 123, True)
    processar(anterior.pk)
    assert not EventoTelegram.objects.exists() and not ConversaTelegram.objects.exists()
    assert entregar(mensagem(2, "Novo contato", 123)) == 200
    assert EventoTelegram.objects.get().id_atualizacao_telegram == 2
    assert not ConversaTelegram.objects.get().expurgo_pendente


def test_lembrete_atrasado_nao_reabre_historico_excluido():
    titular = vincular(123)
    vinculo = titular.vinculo
    evento(123)
    executar("usuario", titular.usuario_id, True)
    assert not robo.enviar_lembrete(vinculo, "Convite", "atrasado")
    assert not EventoTelegram.objects.exists() and not ConversaTelegram.objects.exists()
    robo.bot.assert_not_called()


@pytest.mark.django_db(transaction=True)
def test_disputa_com_trabalho_do_titular_nao_remove_convite_parcialmente():
    pessoa = vincular(123)
    entrada = evento(123)
    with ThreadPoolExecutor(max_workers=1) as executor, transaction.atomic():
        EventoTelegram.objects.filter(pk=entrada.pk).update(resultado=EventoTelegram.Resultado.PROCESSANDO)
        with pytest.raises(CommandError, match="banco|andamento"):
            executor.submit(outra_conexao, executar, "usuario", pessoa.usuario_id, True).result(timeout=5)
    assert esta_convidado(pessoa.usuario) and pessoa.perfis.exists()
    assert not ConversaTelegram.objects.get().expurgo_pendente
    with pytest.raises(CommandError, match="pendente"):
        executar("usuario", pessoa.usuario_id, True)
    assert ConversaTelegram.objects.get().expurgo_pendente


def test_recusa_audio_de_terceiro_mesmo_sem_vinculo_na_conversa():
    pessoa = vincular(123)
    audio = gravar(pessoa)
    EventoTelegram.objects.filter(pk=audio.evento_id).update(id_usuario_telegram=987, id_conversa_telegram=987)
    with pytest.raises(CommandError, match="gravações"):
        executar("telegram", 987, True)
    assert pessoa.audios.disponiveis().exists()


def test_nao_remove_chave_sem_confirmacao_fisica():
    pessoa = vincular(123)
    audio = gravar(pessoa, Audio.Estado.EXCLUIDO)
    with pytest.raises(CommandError, match="pendente"):
        executar("usuario", pessoa.usuario_id, True)
    assert pessoa.audios.get().chave_arquivo == audio.chave_arquivo


def test_pausa_e_retomada_nao_reativam_participacao_excluida():
    pessoa = vincular(123)
    outra = vincular(987)
    piloto = Piloto.atual()
    piloto.pausado = True
    piloto.save()
    assert not outra.pode_contribuir()
    executar("usuario", pessoa.usuario_id, True)
    assert Piloto.atual().pausado
    piloto.pausado = False
    piloto.save()
    assert outra.pode_contribuir()
    assert not esta_convidado(pessoa.usuario)
    assert not Participante.objects.filter(pk=pessoa.pk).exists()


@pytest.mark.parametrize("vinculada", [False, True])
def test_expurgo_pendente_registra_sem_consumir_link_e_remove_ao_concluir(settings, monkeypatch, fila, vinculada):
    settings.FALAE_TELEGRAM_BOT_TOKEN = "123:teste"
    settings.FALAE_TELEGRAM_BOT_USERNAME = "falae_bot"
    settings.FALAE_TELEGRAM_WEBHOOK_TOKEN = SEGREDO
    monkeypatch.setattr(robo, "fila", lambda nome="telegram": fila)
    pedido = SolicitacaoVinculo.objects.create(
        participante=participante_ativo(),
        hmac_token=calcular_hmac("start", "chave"),
        expira_em=timezone.now() + timedelta(minutes=5),
    )
    if vinculada:
        pessoa = vincular(123)
        gravacao = gravar(pessoa)
        alvo = ("usuario", pessoa.usuario_id)
    else:
        alvo = ("telegram", 123)
    ativo = evento(
        123, resultado=EventoTelegram.Resultado.PROCESSANDO, enviado_em=timezone.now(), id_atualizacao_telegram=10
    )
    ativo.tipo = EventoTelegram.Tipo.INICIO
    ativo.save(update_fields=["tipo"])
    with pytest.raises(CommandError, match="pendente"):
        executar(*alvo, True)
    fila.reset_mock()
    for dados in (
        mensagem(1, "/start", 123),
        mensagem(2, "/start chave", 123),
        mensagem(3, "privado", 123),
        mensagem(4, None, 123, voice={"file_id": "arquivo"}),
    ):
        assert entregar(dados) == 200
    fila.enqueue.assert_not_called()
    recebidos = EventoTelegram.objects.filter(id_atualizacao_telegram__in=[1, 2, 3, 4])
    assert recebidos.filter(resultado=EventoTelegram.Resultado.SUPRIMIDO).count() == 4
    assert recebidos.get(id_atualizacao_telegram=3).dados["message"]["text"] == "privado"
    assert not recebidos.exclude(id_arquivo_cifrado="", conteudo_temporario_cifrado="").exists()
    pedido.refresh_from_db()
    assert not pedido.usada_em and not pedido.id_usuario_telegram
    ativo.refresh_from_db()
    assert ativo.resultado == EventoTelegram.Resultado.PROCESSANDO
    assert responder(ativo) is None
    ativo.refresh_from_db()
    assert ativo.resultado == EventoTelegram.Resultado.SUPRIMIDO
    conversa = ConversaTelegram.objects.get(id_usuario_telegram=123)
    assert conversa.expurgo_pendente and conversa.bloqueado
    if vinculada:
        assert VinculoTelegram.objects.get(participante=pessoa).bloqueado
        exclusao.remover(gravacao.pk)
    executar(*alvo, True)
    assert not ConversaTelegram.objects.filter(id_usuario_telegram=123).exists()
    assert not EventoTelegram.objects.filter(id_usuario_telegram=123).exists()


def test_expurgo_com_operacao_sem_conversa_previa():
    ativo = EventoTelegram.objects.create(
        id_usuario_telegram=123,
        id_conversa_telegram=123,
        tipo=EventoTelegram.Tipo.VOZ,
        resultado=EventoTelegram.Resultado.PROCESSANDO,
    )
    with pytest.raises(CommandError, match="pendente"):
        executar("telegram", 123, True)
    assert ConversaTelegram.objects.get(id_usuario_telegram=123).expurgo_pendente
    assert robo.confirmar_audio(ativo, "Gravação recebida.") is None
    assert not EventoTelegram.objects.filter(direcao=EventoTelegram.Direcao.SAIDA).exists()
    executar("telegram", 123, True)
    assert not ConversaTelegram.objects.exists()


def test_expurgo_nao_atribui_eventos_sem_autor_a_contas_sem_vinculo():
    conta = baker.make(User)
    anonimo = EventoTelegram.objects.create(
        tipo=EventoTelegram.Tipo.OUTRO, resultado=EventoTelegram.Resultado.SUPRIMIDO
    )
    sem_chat = EventoTelegram.objects.create(
        id_usuario_telegram=123, tipo=EventoTelegram.Tipo.OUTRO, resultado=EventoTelegram.Resultado.SUPRIMIDO
    )
    assert "Eventos: 0" in executar("usuario", conta.pk)
    executar("telegram", 123, True)
    assert not EventoTelegram.objects.filter(pk=sem_chat.pk).exists()
    assert EventoTelegram.objects.get() == anonimo


@pytest.mark.django_db(transaction=True)
def test_expurgo_em_curso_nao_confirma_recebimento_antes_de_gravar(telegram, fila):
    evento(123)
    with ThreadPoolExecutor(max_workers=1) as executor, transaction.atomic():
        executar("telegram", 123, True)
        for dados in (mensagem(1, "Olá", 123), mensagem(2, "Grupo", 123, chat={"type": "group", "id": -987})):
            assert executor.submit(outra_conexao, entregar, dados).result(timeout=4) == 503
        assert executor.submit(outra_conexao, entregar, {"update_id": 3, "sem_autor": {}}).result(timeout=4) == 200
    assert not ConversaTelegram.objects.exists()
    assert EventoTelegram.objects.get().id_usuario_telegram is None
    fila.enqueue.assert_not_called()
    assert entregar(mensagem(4, "Novo contato", 123)) == 200
    assert EventoTelegram.objects.filter(id_usuario_telegram=123).get().id_atualizacao_telegram == 4
    fila.enqueue.assert_called_once()


def test_confirmacao_de_audio_atrasada_nao_recria_conversa():
    titular = vincular(123)
    antiga = evento(123, resultado=EventoTelegram.Resultado.PROCESSADO)
    executar("usuario", titular.usuario_id, True)
    assert robo.confirmar_audio(antiga, "Confirmação antiga") is None
    assert not EventoTelegram.objects.exists() and not ConversaTelegram.objects.exists()


def test_entrada_na_web_revalida_convite_apos_expurgo():
    from falae.entrada import inicio

    abrir_piloto()
    usuario = baker.make(User, is_active=True)
    convidar(usuario)
    request = RequestFactory().post("/falae/", {"maioridade": "on"})
    request.user = usuario
    assert convite_da_requisicao(request)
    executar("usuario", usuario.pk, True)
    inicio(request)
    assert not Participante.objects.filter(usuario=usuario).exists()


@pytest.mark.django_db(transaction=True)
def test_confirmacao_disputada_com_expurgo_revertido_pode_ser_repetida():
    entrada = evento(123, resultado=EventoTelegram.Resultado.PROCESSANDO)
    with ThreadPoolExecutor(max_workers=1) as executor, transaction.atomic():
        with pytest.raises(CommandError, match="pendente"):
            executar("telegram", 123, True)
        with pytest.raises(OperationalError):
            executor.submit(outra_conexao, robo.confirmar_audio, entrada, "Recebido").result(timeout=4)
        transaction.set_rollback(True)
    assert robo.confirmar_audio(entrada, "Recebido").evento_origem_id == entrada.pk
    assert EventoTelegram.objects.filter(evento_origem=entrada).count() == 1


def test_edicao_em_curso_nao_cria_perfil_durante_exclusao_dos_arquivos(rf):
    titular = vincular(123)
    gravar(titular)
    request = rf.post("/falae/perfil/")
    request.user = titular.usuario
    assert convite_da_requisicao(request)
    with pytest.raises(CommandError, match="pendente"):
        executar("usuario", titular.usuario_id, True)
    with pytest.raises(PermissionDenied):
        titular.registrar_perfil(request=request, pais="BR", uf="PE", municipio="Olinda", ano_nascimento=1990, sexo=1)
    assert titular.perfis.count() == 1
