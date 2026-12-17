import hashlib
from datetime import datetime, timedelta
from datetime import timezone as fuso
from itertools import count

import pytest
from django.urls import reverse
from django.utils import timezone
from model_bakery import baker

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
    resposta = navegador.get(reverse("falae:inicio"))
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
    resposta = navegador.get(reverse("falae:inicio"))
    pagina = resposta.context["pagina"]
    assert resposta.context["totais"] == {"duracao_ms": 1320000, "audios": 22, "dias": 2}
    assert len(pagina) == 20 and pagina[0] == recente
    html = resposta.content.decode()
    assert html.count(reverse("falae:excluir_todos")) == 1
    assert html.count('id="gravacoes"') == 1
    assert reverse("falae:excluir", args=[recente.pk]) in html
    assert "?pagina=2" in html
    for valor in ("2", "999"):
        ultima = navegador.get(reverse("falae:inicio"), {"pagina": valor})
        assert list(ultima.context["pagina"]) == [antigas[1], antigas[0]]
        assert "?pagina=1" in ultima.content.decode()


@pytest.mark.parametrize(
    "total, marco", [(1799999, "30 minutos"), (1800000, "1 hora"), (3600000, "10 horas"), (36000000, None)]
)
def test_proximo_marco(navegador, titular, total, marco):
    gravar_total(perfil(titular), total)
    resposta = navegador.get(reverse("falae:inicio"))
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
    for nome in ("inicio", "geral"):
        resposta = navegador.get(reverse("falae:" + nome))
        html = resposta.content.decode()
        assert "coleta está pausada" in html
        assert "combinados mudaram" in html
        assert reverse("falae:participacao") in html
        if nome == "inicio":
            assert reverse("falae:excluir", args=[audio.pk]) in html


def test_geral_exige_vinculo_e_grupo(navegador):
    url = reverse("falae:geral")
    assert url == "/falae/geral/"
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
