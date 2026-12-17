from project.utils.errors import report_error

LIMITE = 500


class FalhaDeFila(Exception):
    def __init__(self, enfileiradas: int):
        self.enfileiradas = enfileiradas
        super().__init__(enfileiradas)


def saturada(nome: str, ocupacao: int):
    report_error("Falaê: fila saturada, há pendências.", {"fila": nome, "ocupacao": ocupacao}, "warning")


def capacidade(nome: str, ocupacao: int, lote: int, pendentes) -> tuple[int, bool]:
    """Só sinaliza saturação se a falta de espaço impedir parte deste lote."""
    vagas = max(0, min(lote, LIMITE - ocupacao))
    cheia = vagas < lote and pendentes[vagas : vagas + 1].exists()
    if cheia:
        saturada(nome, ocupacao)
    return vagas, cheia
