from datetime import timedelta
from html import escape

import pytest
from django.contrib.auth.models import Permission, User
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from model_bakery import baker

from falae.models import (
    Aceite,
    Audio,
    CondicoesParticipacao,
    ConversaTelegram,
    EventoTelegram,
    Lembrete,
    Marco,
    Participante,
    Perfil,
    Pergunta,
    Piloto,
    PreferenciaLembrete,
    Rejeicao,
    SolicitacaoVinculo,
    Sugestao,
    VinculoTelegram,
)

pytestmark = pytest.mark.django_db

SOMENTE_LEITURA = (
    Rejeicao,
    Marco,
    VinculoTelegram,
    SolicitacaoVinculo,
    ConversaTelegram,
    PreferenciaLembrete,
    Lembrete,
    Sugestao,
    EventoTelegram,
)
CONSULTAS = {
    Rejeicao: 6,
    Marco: 7,
    VinculoTelegram: 6,
    SolicitacaoVinculo: 6,
    ConversaTelegram: 6,
    PreferenciaLembrete: 7,
    Lembrete: 6,
    Sugestao: 7,
    EventoTelegram: 6,
    Audio: 7,
    Participante: 6,
    Perfil: 7,
    Aceite: 7,
    CondicoesParticipacao: 6,
    Pergunta: 6,
    Piloto: 7,
}


def lista(modelo):
    return reverse(f"admin:falae_{modelo._meta.model_name}_changelist")


def criar_dados(inicio, quantidade, responsavel):
    agora = timezone.now()
    numeros = range(inicio, inicio + quantidade)
    usuarios = User.objects.bulk_create([User(username=f"pessoa{numero}") for numero in numeros])
    pessoas = Participante.objects.bulk_create(
        [Participante(usuario=usuario, maioridade_em=agora) for usuario in usuarios]
    )
    versoes = CondicoesParticipacao.objects.bulk_create(
        [
            CondicoesParticipacao(
                texto=f"Combinados {numero}",
                publicada_em=agora - timedelta(seconds=numero),
                exige_aceite=True,
                publicada_por=responsavel,
            )
            for numero in numeros
        ]
    )
    Aceite.objects.bulk_create(
        [
            Aceite(participante=pessoa, condicoes=versao, ip_origem="127.0.0.1")
            for pessoa, versao in zip(pessoas, versoes)
        ]
    )
    perfis = [
        Perfil.objects.create(
            participante=pessoa,
            versao=1,
            ano_nascimento=1990,
            sexo=Perfil.Sexo.FEMININO,
            pais="BR",
            uf="PE",
            municipio="Recife",
        )
        for pessoa in pessoas
    ]
    contas = [dict(id_usuario_telegram=10000 + numero, id_conversa_telegram=20000 + numero) for numero in numeros]
    VinculoTelegram.objects.bulk_create(
        [VinculoTelegram(participante=pessoa, **conta) for pessoa, conta in zip(pessoas, contas)]
    )
    ConversaTelegram.objects.bulk_create([ConversaTelegram(**conta) for conta in contas])
    SolicitacaoVinculo.objects.bulk_create(
        [
            SolicitacaoVinculo(
                participante=pessoa,
                **conta,
                expira_em=agora + timedelta(minutes=10),
                hmac_token=f"hmac-privado-{numero}",
                hmac_codigo="hmac_codigo-privado",
                token_cifrado="link-privado",
            )
            for pessoa, conta, numero in zip(pessoas, contas, numeros)
        ]
    )
    eventos = EventoTelegram.objects.bulk_create(
        [
            EventoTelegram(
                **conta,
                tipo=EventoTelegram.Tipo.TEXTO,
                id_mensagem_telegram=30000 + numero,
                id_atualizacao_telegram=40000 + numero,
                chave_idempotencia=f"envio-privado-{numero}",
                id_arquivo_cifrado="arquivo-privado",
                conteudo_temporario_cifrado="temporario-privado",
                motivo="Código 983712",
                dados={"texto": "Exemplo /start credencial-privada 983712", "file_id": "midia-privada"},
            )
            for conta, numero in zip(contas, numeros)
        ]
    )
    gravacoes = Audio.objects.bulk_create(
        [
            Audio(
                evento=evento,
                participante=pessoa,
                perfil=perfil,
                enviado_em=agora,
                duracao_ms=1500,
                tamanho_bytes=400,
                hash_calculado=f"hash-privado-{numero}",
                chave_arquivo=f"objeto-privado-{numero}",
                estado=Audio.Estado.DISPONIVEL,
            )
            for pessoa, perfil, evento, numero in zip(pessoas, perfis, eventos, numeros)
        ]
    )
    Rejeicao.objects.bulk_create(
        [Rejeicao(audio=audio, rejeitada_por=responsavel, motivo="Sem voz") for audio in gravacoes]
    )
    Marco.objects.bulk_create([Marco(participante=pessoa, limite_ms=60000) for pessoa in pessoas])
    PreferenciaLembrete.objects.bulk_create([PreferenciaLembrete(participante=pessoa) for pessoa in pessoas])
    Lembrete.objects.bulk_create(
        [
            Lembrete(participante=pessoa, data_local=timezone.localdate(), periodo=Lembrete.Periodo.MANHA)
            for pessoa in pessoas
        ]
    )
    perguntas = Pergunta.objects.bulk_create([Pergunta(texto=f"Pergunta {numero}?") for numero in numeros])
    Sugestao.objects.bulk_create(
        [
            Sugestao(evento=evento, pergunta=pergunta, ciclo=1, texto=pergunta.texto)
            for evento, pergunta in zip(eventos, perguntas)
        ]
    )


@pytest.fixture(autouse=True)
def navegador(admin_client, client):
    for navegador in (admin_client, client):
        navegador.defaults["HTTP_USER_AGENT"] = "Mozilla/5.0"


@pytest.fixture
def amostra(admin_user):
    criar_dados(1, 2, admin_user)


def test_consulta_restrita_sem_segredos(client, admin_client, amostra):
    equipe = baker.make(User, is_staff=True)
    equipe.user_permissions.add(*Permission.objects.filter(content_type__app_label="falae"))
    client.force_login(equipe)
    for modelo in (*SOMENTE_LEITURA, Audio):
        registro = modelo.objects.first()
        nome = modelo._meta.model_name
        detalhe = reverse(f"admin:falae_{nome}_change", args=[registro.pk])
        for url in (lista(modelo), detalhe):
            assert client.get(url).status_code == 403, nome
            resposta = admin_client.get(url)
            assert resposta.status_code == 200, nome
            pagina = resposta.content.decode()
            assert "-privado" not in pagina and "-privada" not in pagina and "983712" not in pagina, nome
            if modelo is EventoTelegram and url == detalhe:
                assert "Exemplo" in pagina
        assert admin_client.post(detalhe, {}).status_code == 403, nome
        assert admin_client.get(reverse(f"admin:falae_{nome}_add")).status_code == 403, nome
        excluir = reverse(f"admin:falae_{nome}_delete", args=[registro.pk])
        assert admin_client.post(excluir, {"post": "yes"}).status_code == 403, nome


def test_filtros_nao_consultam_segredos_pela_url(admin_client, amostra):
    for modelo, campo in (
        (SolicitacaoVinculo, "hmac_codigo"),
        (EventoTelegram, "conteudo_temporario_cifrado"),
        (Audio, "chave_arquivo"),
    ):
        resposta = admin_client.get(lista(modelo), {f"{campo}__startswith": "teste"})
        assert resposta.status_code == 400, modelo


def test_representacoes_sem_consultas_ou_segredos(amostra):
    registros = [modelo.objects.first() for modelo in CONSULTAS if modelo is not Piloto]
    registros.append(Piloto.atual())
    with CaptureQueriesContext(connection) as consultas:
        textos = [str(registro) for registro in registros]
    assert not consultas
    for texto in textos:
        assert texto and " object (" not in texto and "-privad" not in texto


def test_participante_sem_consultas_preserva_nome_quando_disponivel(amostra):
    participante = Participante.objects.only("pk").first()
    carregado = Participante.objects.select_related("usuario").get(pk=participante.pk)
    parcial = Participante.objects.select_related("usuario").defer("usuario__username").get(pk=participante.pk)
    nome = carregado.usuario.get_username()
    with CaptureQueriesContext(connection) as consultas:
        assert str(participante) == str(parcial) == f"Participante {participante.pk}"
        assert str(carregado) == nome
    assert not consultas


def test_busca_e_filtros(admin_client, amostra):
    Pergunta.objects.create(numero_catalogo_inicial=4321, texto="O que você comeu hoje?")
    for modelo, termo in (
        (Audio, "pessoa1"),
        (Pergunta, "4321"),
        (VinculoTelegram, "pessoa1"),
        (VinculoTelegram, "10001"),
        (SolicitacaoVinculo, "20001"),
        (ConversaTelegram, "10001"),
        (EventoTelegram, "20001"),
        (EventoTelegram, "20001 30001"),
        (EventoTelegram, "30001"),
        (EventoTelegram, "40001"),
        (Sugestao, "30001"),
    ):
        resposta = admin_client.get(lista(modelo), {"q": termo})
        assert resposta.context["cl"].result_count == 1, (modelo, termo)
    Perfil.objects.filter(participante__usuario__username="pessoa2").update(
        ano_nascimento=1989, uf="", pais="PT", sexo=Perfil.Sexo.MASCULINO
    )
    filtros = {"ano_nascimento": 1990, "sexo__exact": Perfil.Sexo.FEMININO, "pais__exact": "BR", "uf__exact": "PE"}
    resultado = admin_client.get(lista(Perfil), filtros).context["cl"]
    assert {filtro.field.name for filtro in resultado.filter_specs} >= {"ano_nascimento", "sexo", "pais", "uf"}
    assert [perfil.municipio for perfil in resultado.result_list] == ["Recife"]
    filtros_audio = {f"perfil__{campo}": valor for campo, valor in filtros.items()}
    resultado = admin_client.get(lista(Audio), filtros_audio).context["cl"]
    assert [audio.participante.usuario.username for audio in resultado.result_list] == ["pessoa1"]


def test_filtros_de_evento(admin_client, amostra):
    EventoTelegram.objects.filter(id_mensagem_telegram=30001).update(
        direcao=EventoTelegram.Direcao.SAIDA,
        resultado=EventoTelegram.Resultado.ENVIADO,
        tipo=EventoTelegram.Tipo.LEMBRETE,
    )
    for campo, valor in (
        ("direcao", EventoTelegram.Direcao.SAIDA),
        ("resultado", EventoTelegram.Resultado.ENVIADO),
        ("tipo", EventoTelegram.Tipo.LEMBRETE),
    ):
        resposta = admin_client.get(lista(EventoTelegram), {f"{campo}__exact": valor})
        assert [evento.id_mensagem_telegram for evento in resposta.context["cl"].result_list] == [30001]
        assert escape(valor.label) in resposta.content.decode()


def verificar_listagem(navegador, modelo, total):
    tamanho = 100 if modelo is EventoTelegram else 500
    with CaptureQueriesContext(connection) as consultas:
        resposta = navegador.get(lista(modelo))
    assert resposta.status_code == 200, modelo
    resultado = resposta.context["cl"]
    assert resultado.list_per_page == tamanho, modelo
    assert resultado.result_count == total, modelo
    assert len(resultado.result_list) == min(total, tamanho), modelo
    assert len(consultas) == CONSULTAS[modelo], modelo


def test_listagens_sem_consulta_por_linha(admin_client, admin_user, amostra):
    totais = {modelo: modelo.objects.count() for modelo in CONSULTAS if modelo is not Piloto}
    for modelo, total in totais.items():
        verificar_listagem(admin_client, modelo, total)
    criar_dados(3, 499, admin_user)
    for modelo, total in totais.items():
        verificar_listagem(admin_client, modelo, total + 499)


def test_listagem_do_piloto_unico(admin_client):
    verificar_listagem(admin_client, Piloto, 0)
    Piloto.objects.create(pausado=True)
    verificar_listagem(admin_client, Piloto, 1)
