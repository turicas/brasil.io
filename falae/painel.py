from collections import defaultdict

from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from falae.acesso import vinculado
from falae.catalogo import UF
from falae.models import Audio, Piloto

META_MS = 36_000_000
MARCOS = ((1_800_000, "30 minutos"), (3_600_000, "1 hora"), (META_MS, "10 horas"))
MINIMO_PESSOAS = 5


def _avisos(participante):
    return {"pausado": Piloto.atual().pausado, "renovar": not participante.aceite_valido()}


@never_cache
@require_safe
@vinculado
def individual(request):
    participante = request.user.participante_falae
    audios = participante.audios.armazenadas().annotate(rejeitada=Q(rejeicao__isnull=False))
    aceitas = Q(rejeicao__isnull=True)
    totais = audios.aggregate(
        duracao_ms=Sum("duracao_ms", filter=aceitas, default=0),
        audios=Count("pk", filter=aceitas),
        dias=Count(TruncDate("enviado_em"), distinct=True, filter=aceitas),
        armazenados=Count("pk"),
    )
    paginador = Paginator(audios, 20)
    paginador.count = totais.pop("armazenados")
    marco = next((nome for limite, nome in MARCOS if totais["duracao_ms"] < limite), None)
    contexto = {
        **_avisos(participante),
        "participante": participante,
        "pagina": paginador.get_page(request.GET.get("pagina")),
        "totais": totais,
        "marco": marco,
        "fuso": timezone.get_current_timezone_name(),
    }
    return render(request, "falae/painel/individual.html", contexto)


def _linha(nome, contribuicoes):
    return {
        "nome": nome,
        "audios": sum(linha["audios"] for linha in contribuicoes),
        "duracao_ms": sum(linha["tempo"] for linha in contribuicoes),
    }


def _coletivo():
    """Calcula totais e linhas publicáveis a partir do mesmo recorte do banco."""
    contribuicoes = (
        Audio.objects.disponiveis()
        .order_by()
        .values("perfil__uf", "participante_id")
        .annotate(audios=Count("pk"), tempo=Sum("duracao_ms"))
    )
    por_uf = defaultdict(list)
    pessoas = set()
    for linha in contribuicoes:
        pessoas.add(linha["participante_id"])
        por_uf[linha["perfil__uf"]].append(linha)
    totais = {
        "pessoas": len(pessoas),
        "audios": sum(linha["audios"] for linha in contribuicoes),
        "duracao_ms": sum(linha["tempo"] for linha in contribuicoes),
    }
    visiveis = []
    pequenas = []
    for uf, grupo in por_uf.items():
        if len(grupo) >= MINIMO_PESSOAS:
            visiveis.append(_linha(UF(uf).label if uf else "Fora do Brasil", grupo))
        else:
            pequenas.extend(grupo)
    visiveis.sort(key=lambda linha: (-linha["duracao_ms"], linha["nome"]))
    if pequenas:
        localidades = {linha["perfil__uf"] for linha in pequenas}
        autores = {linha["participante_id"] for linha in pequenas}
        if len(localidades) > 1 and len(autores) >= MINIMO_PESSOAS:
            visiveis.append(_linha("Outras localidades", pequenas))
        elif visiveis:
            # Sem supressão complementar, a diferença para o total revelaria o grupo protegido.
            visiveis.pop()
    return totais, visiveis


@never_cache
@require_safe
@vinculado
def geral(request):
    totais, localidades = _coletivo()
    percentual = (totais["duracao_ms"] * 10000 // META_MS) / 100
    contexto = {
        **_avisos(request.user.participante_falae),
        "totais": totais,
        "percentual": percentual,
        "progresso": min(100, percentual),
        "localidades": localidades,
    }
    return render(request, "falae/painel/geral.html", contexto)
