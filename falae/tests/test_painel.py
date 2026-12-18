import hashlib
from datetime import datetime, timedelta
from datetime import timezone as fuso
from itertools import count

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from lxml.html import fromstring
from model_bakery import baker

from falae.lembrete import ativar
from falae.models import Audio, CondicoesParticipacao, EventoTelegram, Perfil, Piloto, VinculoTelegram
from falae.templatetags.tempo_falae import duracao
from falae.tests.apoio import participante_ativo

pytestmark = pytest.mark.django_db
sequencia = count(100000)


def vincular(pessoa):
    codigo = next(sequencia)
    baker.make(
        VinculoTelegram, participante=pessoa, id_conversa_telegram=codigo, id_usuario_telegram=codigo, bloqueado=False
    )


@pytest.fixture
def navegador(client):
    client.defaults["HTTP_USER_AGENT"] = "Mozilla/5.0 (X11; Linux x86_64) Firefox/128.0"
    return client


@pytest.fixture
def titular(navegador):
    pessoa = participante_ativo()
    vincular(pessoa)
    navegador.force_login(pessoa.usuario)
    return pessoa


def perfil(pessoa, uf="PE", ano=1990, sexo=1):
    anterior = pessoa.perfis.order_by("-versao").first()
    return baker.make(
        Perfil,
        participante=pessoa,
        versao=anterior.versao + 1,
        pais="BR" if uf else "PT",
        uf=uf,
        municipio="Local sigiloso",
        sexo=sexo,
        ano_nascimento=ano,
    )


def gravar(versao, ms=60000, quando=None):
    codigo = next(sequencia)
    quando = quando or timezone.now()
    evento = baker.make(
        EventoTelegram,
        id_atualizacao_telegram=codigo,
        id_conversa_telegram=codigo,
        id_usuario_telegram=codigo,
        enviado_em=quando,
        dados={},
    )
    return baker.make(
        Audio,
        participante=versao.participante,
        perfil=versao,
        evento=evento,
        enviado_em=quando,
        estado=Audio.Estado.DISPONIVEL,
        duracao_ms=ms,
        hash_calculado=hashlib.sha256(str(codigo).encode()).hexdigest(),
        chave_arquivo=f"privado/{codigo}.ogg",
    )


def gravar_total(versao, total):
    quantidade = (total + 179999) // 180000
    base, resto = divmod(total, quantidade)
    for indice in range(quantidade):
        gravar(versao, base + (indice < resto))


def indisponibilizar(audio):
    outro_estado = next(estado for estado in Audio.Estado if estado != Audio.Estado.DISPONIVEL)
    Audio.objects.filter(pk=audio.pk).update(estado=outro_estado)


def test_individual_vazio_e_atalhos(navegador, titular):
    resposta = navegador.get(reverse("falae:painel"))
    assert resposta.status_code == 200
    assert "private" in resposta["Cache-Control"]
    html = resposta.content.decode()
    assert "30 minutos" in html
    for nome in ("geral", "participacao", "perfil", "lembretes"):
        assert reverse("falae:" + nome) in html
    assert reverse("falae:excluir_todos") not in html
    assert not resposta.context["pagina"].object_list


def test_gravacoes_do_titular_disponiveis_paginadas(navegador, titular):
    versao = perfil(titular)
    instante = datetime(2024, 1, 1, 23, 59, tzinfo=fuso.utc)
    antigas = [gravar(versao, quando=instante) for _ in range(20)]
    gravar(versao, quando=instante + timedelta(minutes=5))
    recente = gravar(versao, quando=instante + timedelta(hours=4))
    indisponibilizar(gravar(versao))
    gravar(perfil(participante_ativo()))
    resposta = navegador.get(reverse("falae:painel"))
    pagina = resposta.context["pagina"]
    assert resposta.context["totais"] == {"duracao_ms": 1320000, "audios": 22, "dias": 2}
    assert len(pagina) == 20 and pagina[0] == recente
    html = resposta.content.decode()
    assert html.count(reverse("falae:excluir_todos")) == 1
    assert html.count('id="gravacoes"') == 1
    assert reverse("falae:excluir", args=[recente.pk]) in html
    assert "?pagina=2" in html
    for valor in ("2", "999"):
        ultima = navegador.get(reverse("falae:painel"), {"pagina": valor})
        assert list(ultima.context["pagina"]) == [antigas[1], antigas[0]]
        assert "?pagina=1" in ultima.content.decode()


@pytest.mark.parametrize(
    "total, marco", [(1799999, "30 minutos"), (1800000, "1 hora"), (3600000, "10 horas"), (36000000, None)]
)
def test_proximo_marco(navegador, titular, total, marco):
    gravar_total(perfil(titular), total)
    resposta = navegador.get(reverse("falae:painel"))
    assert resposta.context["marco"] == marco


def test_pausa_e_novo_aceite_preservam_acesso(navegador, titular):
    audio = gravar(perfil(titular))
    baker.make(
        CondicoesParticipacao,
        publicada_por=titular.usuario,
        exige_aceite=True,
        publicada_em=timezone.now(),
        texto="Novos combinados",
    )
    Piloto.objects.filter(pk=Piloto.atual().pk).update(pausado=True)
    for nome in ("painel", "geral"):
        resposta = navegador.get(reverse("falae:" + nome))
        html = resposta.content.decode()
        assert "coleta está pausada" in html
        assert "combinados mudaram" in html
        assert reverse("falae:participacao") in html
        if nome == "painel":
            assert reverse("falae:excluir", args=[audio.pk]) in html


@pytest.mark.parametrize("nome", ["painel", "geral"])
def test_paineis_exigem_vinculo_e_grupo(navegador, nome):
    url = reverse(f"falae:{nome}")
    assert url == f"/falae/{nome}/"
    assert navegador.get(url).status_code in (302, 403)
    pessoa = participante_ativo()
    navegador.force_login(pessoa.usuario)
    assert navegador.get(url).status_code in (302, 403)
    vincular(pessoa)
    pessoa.usuario.groups.clear()
    assert navegador.get(url).status_code in (302, 403)


def test_geral_suprime_ate_haver_cinco_pessoas_distintas(navegador, titular):
    pessoas = [titular] + [participante_ativo() for _ in range(4)]
    for pessoa in pessoas[:4]:
        gravar(perfil(pessoa, "RR"))
    gravar(perfil(titular, "RR"))
    indisponibilizar(gravar(perfil(pessoas[4], "RR")))
    url = reverse("falae:geral")
    resposta = navegador.get(url)
    assert resposta.context["totais"] == {"audios": 5, "pessoas": 4, "duracao_ms": 300000}
    assert "private" in resposta["Cache-Control"]
    assert not resposta.context["localidades"]
    assert ">Roraima<" not in resposta.content.decode()
    gravar(perfil(pessoas[4], "RR"))
    perfil(titular, "AC")
    resposta = navegador.get(url)
    html = resposta.content.decode()
    assert ">Roraima<" in html
    assert "Local sigiloso" not in html and ">Acre<" not in html
    assert pessoas[4].usuario.username not in html
    assert "Feminino" not in html and "privado/" not in html
    assert "<progress" in html and "<table" in html


def test_outras_localidades_conta_uma_pessoa_uma_vez(navegador, titular):
    url = reverse("falae:geral")
    for uf in ("AP", "SE"):
        gravar(perfil(titular, uf))
    for uf in ("AP", "AP", "SE"):
        gravar(perfil(participante_ativo(), uf))
    assert not navegador.get(url).context["localidades"]
    gravar(perfil(participante_ativo(), "AP"), 31234)
    resposta = navegador.get(url)
    html = resposta.content.decode()
    assert "Outras localidades" in html
    assert ">Amapá<" not in html and ">Sergipe<" not in html
    assert "211234" not in html and "120000" not in html
    assert len(resposta.context["localidades"]) == 1
    assert resposta.context["localidades"][0]["duracao_ms"] == 331234


def test_uma_uf_pequena_nao_pode_ser_deduzida_por_subtracao(navegador, titular):
    for uf in ("PE", "RJ"):
        for _ in range(5):
            gravar(perfil(participante_ativo(), uf), 60000 if uf == "PE" else 90000)
    gravar(perfil(titular, "AM"), 45678)
    resposta = navegador.get(reverse("falae:geral"))
    assert len(resposta.context["localidades"]) == 1
    html = resposta.content.decode()
    assert ">Rio de Janeiro<" in html and ">Amazonas<" not in html and ">Pernambuco<" not in html
    assert "Outras localidades" not in html and "45678" not in html
    assert duracao(45678) not in html


def test_meta_ultrapassada_nao_altera_total(navegador, titular):
    gravar_total(perfil(titular), 37000000)
    resposta = navegador.get(reverse("falae:geral"))
    assert duracao(37000000) in resposta.content.decode()
    assert resposta.context["progresso"] == 100
    assert "102,77%" in resposta.content.decode()


@pytest.fixture
def gestor(navegador):
    usuario = baker.make(get_user_model(), is_active=True, is_staff=True, is_superuser=True)
    navegador.force_login(usuario)
    return navegador


def test_estatisticas_apenas_superusuario(gestor):
    url = reverse("admin:falae-estatisticas")
    lista = gestor.get(reverse("admin:falae_participante_changelist"))
    assert url in lista.content.decode()
    assert gestor.get(url).status_code == 200
    equipe = baker.make(get_user_model(), is_active=True, is_staff=True, is_superuser=False)
    gestor.force_login(equipe)
    assert gestor.get(url).status_code == 403


def test_estatisticas_vazias(gestor):
    resposta = gestor.get(reverse("admin:falae-estatisticas"))
    html = resposta.content.decode()
    assert "Estatísticas do Falaê" in html
    assert "Nenhuma conta ativa" in html
    assert "Nenhuma gravação" in html


def test_adesao_desde_o_convite_sem_duplicar_perfis(gestor):
    pessoa = participante_ativo()
    vincular(pessoa)
    gravar(perfil(pessoa), quando=timezone.now() - timedelta(days=31))
    segunda = participante_ativo()
    grupo = Group.objects.get(name="Falaê")
    grupo.user_set.add(baker.make(get_user_model(), username="semperfil", is_active=True))
    grupo.user_set.add(baker.make(get_user_model(), username="desativada", is_active=False))
    resposta = gestor.get(reverse("admin:falae-estatisticas"), {"dias": 7})
    assert [etapa["quantidade"] for etapa in resposta.context["etapas"]] == [3, 2, 2, 1, 1]
    html = resposta.content.decode()
    assert "semperfil" in html and segunda.usuario.username in html
    assert "desativada" not in html and "33,3%" in html
    assert not resposta.context["classificacao"]


def test_classificacao_desempate_e_filtro_de_envio(gestor):
    url = reverse("admin:falae-estatisticas")
    for nome, ms in [("bia", 90000), ("ana", 90000), ("caio", 60000), ("iza", 0)]:
        pessoa = participante_ativo()
        pessoa.usuario.username = nome
        pessoa.usuario.save(update_fields=["username"])
        versao = perfil(pessoa)
        if ms:
            gravar(versao, ms)
        else:
            indisponibilizar(gravar(versao))
        if nome == "caio":
            gravar(versao, 120000, timezone.now() - timedelta(days=10))
            codigo = pessoa.pk
    for dias in ("", "invalido", "30", "90", "7"):
        resposta = gestor.get(url, {"dias": dias})
        linhas = resposta.context["classificacao"]
        assert [linha["usuario"] for linha in linhas] == (
            ["ana", "bia", "caio"] if dias == "7" else ["caio", "ana", "bia"]
        )
        assert [linha["posicao"] for linha in linhas] == ([1, 1, 3] if dias == "7" else [1, 2, 2])
        html = resposta.content.decode()
        assert "America/Sao_Paulo" in html
        assert reverse("admin:falae_participante_change", args=[codigo]) in html
        assert f"{reverse('admin:falae_audio_changelist')}?participante__id__exact={codigo}" in html
        if dias != "7":
            assert linhas[0]["dias"] == 2 and linhas[0]["audios"] == 2
            assert linhas[0]["duracao_ms"] == 180000


def test_demografia_separa_perfil_atual_e_gravacoes_sem_cruzamento(gestor):
    pessoa = participante_ativo()
    antigo = perfil(pessoa, "PI", 1990, 1)
    gravar(antigo, 90000)
    gravar(antigo, 60000)
    atual = perfil(pessoa, "", 1987, 2)
    gravar(atual)
    resposta = gestor.get(reverse("admin:falae-estatisticas"))
    assert resposta.context["totais"] == {"pessoas": 1, "ufs": 1, "audios": 3, "duracao_ms": 210000}
    distribuicoes = resposta.context["distribuicoes"]
    assert len(distribuicoes) == 4
    for distribuicao in distribuicoes:
        assert len(distribuicao["linhas"]) == 2
        assert {(linha["pessoas"], linha["audios"], linha["duracao_ms"]) for linha in distribuicao["linhas"]} == {
            (1, 1, 60000),
            (0, 2, 150000),
        }
    html = resposta.content.decode()
    for valor in ("Piauí", "Fora do Brasil", "Feminino", "Masculino", "1987", "1990"):
        assert valor in html
    assert "Local sigiloso" not in html


def test_consultas_constantes(navegador, titular):
    titular.usuario.is_staff = True
    titular.usuario.is_superuser = True
    titular.usuario.save(update_fields=["is_staff", "is_superuser"])
    versao = perfil(titular)
    gravar(versao)
    rotas = ["falae:painel", "falae:geral", "admin:falae-estatisticas", "admin:falae_participante_changelist"]

    def consultas(nome):
        url = reverse(nome)
        with CaptureQueriesContext(connection) as captura:
            resposta = navegador.get(url)
            assert resposta.status_code == 200
        return len(captura)

    for nome in rotas:
        consultas(nome)
    poucas = {nome: consultas(nome) for nome in rotas}
    for _ in range(6):
        gravar(versao)
        outra = participante_ativo()
        vincular(outra)
        gravar(perfil(outra))
    muitas = {nome: consultas(nome) for nome in rotas}
    assert muitas == poucas


def test_link_admin_nao_formata_identificador_com_milhar(gestor):
    pessoa = baker.make("falae.Participante", pk=1234567)
    versao = baker.make(
        Perfil,
        participante=pessoa,
        versao=1,
        pais="BR",
        uf="AM",
        ano_nascimento=1998,
        sexo=1,
    )
    gravar(versao)
    resposta = gestor.get(reverse("admin:falae-estatisticas"))
    assert f'?participante__id__exact={pessoa.pk}"' in resposta.content.decode()


def test_painel_geral_vazio_e_progresso_fracionario(navegador, titular):
    url = reverse("falae:geral")
    resposta = navegador.get(url)
    assert resposta.context["totais"] == {"audios": 0, "pessoas": 0, "duracao_ms": 0}
    assert resposta.context["progresso"] == 0
    assert "cinco pessoas" in resposta.content.decode()
    gravar(perfil(titular), 36000)
    resposta = navegador.get(url)
    assert 'value="0.1"' in resposta.content.decode()
    assert "0,1%" in resposta.content.decode()


def test_admin_abre_gravacoes_da_pessoa(gestor):
    pessoa = participante_ativo()
    audio = gravar(perfil(pessoa))
    gravar(perfil(participante_ativo()))
    url = reverse("admin:falae_audio_changelist")
    resposta = gestor.get(url, {"participante__id__exact": pessoa.pk})
    assert resposta.status_code == 200
    assert list(resposta.context["cl"].result_list) == [audio]


def test_inicio_indica_apresentacao_sem_marcar_painel_como_atual(navegador, titular):
    pagina = fromstring(navegador.get(reverse("falae:inicio")).content.decode())
    [caminho] = pagina.xpath('//*[@aria-label="Caminho de navegação"]')
    assert " ".join(caminho.text_content().split()) == "Falaê > Apresentação"
    assert caminho.xpath('.//li[@aria-current="page"]')
    [menu] = pagina.xpath('//*[@aria-label="Menu do Falaê"]')
    assert not menu.xpath(".//*[@aria-current]")
    assert menu.xpath(".//a/@href") == [
        reverse(f"falae:{destino}") for destino in ("painel", "geral", "perfil", "lembretes", "participacao")
    ]


@pytest.mark.parametrize("nome", ["painel", "geral", "perfil", "lembretes", "participacao"])
def test_menu_interno_e_caminho_da_pagina(navegador, titular, nome):
    ativar(titular.vinculo, "America/Sao_Paulo")
    resposta = navegador.get(reverse(f"falae:{nome}"))
    assert resposta.status_code == 200
    pagina = fromstring(resposta.content.decode())
    [caminho] = pagina.xpath('//*[@aria-label="Caminho de navegação"]')
    assert caminho.xpath('.//a[@href="/falae/"]/text()') == ["Falaê"]
    [menu] = pagina.xpath('//*[@aria-label="Menu do Falaê"]')
    links = menu.xpath(".//a")
    assert [link.get("href") for link in links] == [
        reverse(f"falae:{destino}") for destino in ("painel", "geral", "perfil", "lembretes", "participacao")
    ]
    assert len({link.get("class") for link in links}) == 1
    [atual] = menu.xpath('.//a[@aria-current="page"]')
    assert atual.get("href") == reverse(f"falae:{nome}")
    assert atual.text in caminho.text_content()


def test_renovacao_do_aceite_volta_ao_painel(navegador, titular):
    versao = baker.make(
        CondicoesParticipacao,
        publicada_por=titular.usuario,
        exige_aceite=True,
        publicada_em=timezone.now(),
        texto="Combinados atualizados",
    )
    resposta = navegador.post(reverse("falae:participacao"), {"condicoes": versao.pk, "aceito": "on"})
    assert resposta.url == reverse("falae:painel")
