from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404

from falae.models import Audio, Participante, Rejeicao


@transaction.atomic
def rejeitar(gravacao: Audio, responsavel, motivo: str) -> Rejeicao:
    """Serializa a decisão com o cálculo de marcos e a exclusão pelo participante."""
    if not responsavel.is_active or not responsavel.is_superuser:
        raise PermissionDenied
    motivo = motivo.strip()
    if not motivo:
        raise ValidationError("Informe o motivo da rejeição.")
    get_object_or_404(Participante.objects.select_for_update(), pk=gravacao.participante_id)
    audio = get_object_or_404(Audio.objects.disponiveis().select_for_update(of=("self",)), pk=gravacao.pk)
    return Rejeicao.objects.create(audio=audio, rejeitada_por=responsavel, motivo=motivo)
