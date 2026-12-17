from falae import lembrete, robo
from falae.audio.exclusao import recuperar
from falae.fila import FalhaDeFila
from project.utils.errors import report_error


def operacoes():
    telegram = robo.configurado()
    return {
        nome: operacao
        for nome, operacao, habilitada in (
            ("robo.recuperar", robo.recuperar, True),
            ("audio.recuperar", recuperar, True),
            ("lembrete.despachar", lembrete.despachar, telegram),
        )
        if habilitada
    }


def executar() -> dict[str, dict]:
    """Registra o resultado de cada operação, inclusive lotes parcialmente enfileirados."""
    resultados = {}
    for nome, operacao in operacoes().items():
        try:
            total = operacao()
        except Exception as erro:
            total = erro.enfileiradas if isinstance(erro, FalhaDeFila) else 0
            resultados[nome] = {"enfileiradas": total, "ok": False}
            report_error("Falaê: falha no despacho periódico.", {"operacao": nome, "enfileiradas": total}, "error")
        else:
            resultados[nome] = {"enfileiradas": total, "ok": True}
    return resultados
