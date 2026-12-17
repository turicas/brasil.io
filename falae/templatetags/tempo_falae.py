from django import template

register = template.Library()


@register.filter
def duracao(ms: int | None) -> str:
    """Exibe horas acumuladas, minutos e segundos sem arredondar marcos para cima."""
    minutos, segundos = divmod((ms or 0) // 1000, 60)
    horas, minutos = divmod(minutos, 60)
    return f"{horas:02d}:{minutos:02d}:{segundos:02d}"
