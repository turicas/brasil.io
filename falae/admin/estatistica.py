from collections import defaultdict
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Exists, F, Max, OuterRef, Subquery, Sum
from django.db.models.functions import TruncDate
from django.shortcuts import render
from django.urls import path
from django.utils import timezone

from falae.acesso import GRUPO
from falae.models import Aceite, Audio, Perfil, VinculoTelegram

PERIODOS = (7, 30, 90)
DIMENSOES = {"pais": "País", "uf": "UF", "sexo": "Sexo biológico", "ano_nascimento": "Ano de nascimento"}


def _adesao():
    participante = OuterRef("participante_falae__pk")
    convites = (
        get_user_model()
        .objects.filter(groups__name=GRUPO, is_active=True)
        .annotate(
            aceitou=Exists(Aceite.objects.filter(participante=participante)),
            perfil_atual=Subquery(
                Perfil.objects.filter(participante=participante).order_by("-versao").values("pk")[:1]
            ),
            vinculou=Exists(VinculoTelegram.objects.filter(participante=participante)),
            gravou=Exists(Audio.objects.disponiveis().filter(participante=participante)),
        )
        .order_by("username")
        .values("pk", "username", "aceitou", "perfil_atual", "vinculou", "gravou")
    )
    total = len(convites)
    etapas = []
    for campo, nome in (
        ("pk", "Convidadas"),
        ("aceitou", "Com aceite"),
        ("perfil_atual", "Com perfil completo"),
        ("vinculou", "Vinculadas ao Telegram"),
        ("gravou", "Com gravação disponível"),
    ):
        pendentes = [conta for conta in convites if not conta[campo]]
        quantidade = total - len(pendentes)
        etapas.append(
            {
                "nome": nome,
                "quantidade": quantidade,
                "pendentes": pendentes,
                "percentual": 100 * quantidade / total if total else 0,
            }
        )
    return etapas, [conta["perfil_atual"] for conta in convites if conta["perfil_atual"]]


def _classificacao(audios):
    resultados = (
        audios.values("participante_id", usuario=F("participante__usuario__username"))
        .annotate(
            audios=Count("pk"),
            duracao_ms=Sum("duracao_ms"),
            dias=Count(TruncDate("enviado_em"), distinct=True),
            ultima=Max("enviado_em"),
        )
        .order_by("-duracao_ms", "usuario")
    )
    anterior = None
    for indice, linha in enumerate(resultados, 1):
        if linha["duracao_ms"] != anterior:
            posicao = indice
            anterior = linha["duracao_ms"]
        linha["posicao"] = posicao
    return resultados


def _distribuicoes(audios, perfis_atuais):
    """Conta pessoas pelo perfil atual e gravações pela versão do envio, sem cruzar dimensões."""

    def zerada():
        return {"pessoas": 0, "audios": 0, "duracao_ms": 0}

    dados = {campo: defaultdict(zerada) for campo in DIMENSOES}
    for perfil in Perfil.objects.filter(pk__in=perfis_atuais).order_by().values(*DIMENSOES):
        for campo, valor in perfil.items():
            dados[campo][valor]["pessoas"] += 1
    por_perfil = (
        audios.order_by()
        .values("perfil_id", *(f"perfil__{campo}" for campo in DIMENSOES))
        .annotate(quantidade=Count("pk"), tempo=Sum("duracao_ms"))
    )
    for perfil in por_perfil:
        for campo in DIMENSOES:
            linha = dados[campo][perfil[f"perfil__{campo}"]]
            linha["audios"] += perfil["quantidade"]
            linha["duracao_ms"] += perfil["tempo"]
    distribuicoes = []
    for campo, titulo in DIMENSOES.items():
        rotulos = dict(Perfil._meta.get_field(campo).flatchoices)
        linhas = [
            {"nome": rotulos.get(valor, valor) or "Fora do Brasil", **linha}
            for valor, linha in sorted(dados[campo].items())
        ]
        distribuicoes.append({"titulo": titulo, "linhas": linhas})
    ufs = sum(1 for uf, linha in dados["uf"].items() if uf and linha["audios"])
    return distribuicoes, ufs


class EstatisticaMixin:
    change_list_template = "admin/falae/participante/change_list.html"

    def get_urls(self):
        estatisticas = self.admin_site.admin_view(self.estatisticas_view)
        return [path("estatisticas/", estatisticas, name="falae-estatisticas"), *super().get_urls()]

    def estatisticas_view(self, request):
        if not request.user.is_superuser:
            raise PermissionDenied
        dias = next((opcao for opcao in PERIODOS if str(opcao) == request.GET.get("dias")), None)
        fim = timezone.now()
        inicio = fim - timedelta(days=dias) if dias else None
        audios = Audio.objects.disponiveis()
        if inicio:
            audios = audios.filter(enviado_em__range=(inicio, fim))
        etapas, perfis = _adesao()
        classificacao = _classificacao(audios)
        distribuicoes, ufs = _distribuicoes(audios, perfis)
        contexto = {
            **self.admin_site.each_context(request),
            "title": "Estatísticas do Falaê",
            "periodos": PERIODOS,
            "dias": dias,
            "inicio": inicio,
            "fim": fim,
            "fuso": timezone.get_current_timezone_name(),
            "etapas": etapas,
            "distribuicoes": distribuicoes,
            "classificacao": classificacao,
            "totais": {
                "pessoas": len(classificacao),
                "ufs": ufs,
                "duracao_ms": sum(linha["duracao_ms"] for linha in classificacao),
                "audios": sum(linha["audios"] for linha in classificacao),
            },
        }
        return render(request, "admin/falae/participante/estatisticas.html", contexto)
