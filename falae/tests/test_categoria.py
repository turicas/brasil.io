import pytest
from django.db import IntegrityError, transaction
from model_bakery import baker

from falae.models import Audio, EventoTelegram, Lembrete, Perfil
from falae.tests.apoio import participante_ativo

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "modelo,campo",
    [
        (Perfil, "sexo"),
        (Audio, "estado"),
        (Lembrete, "estado"),
        (Lembrete, "periodo"),
        (EventoTelegram, "direcao"),
        (EventoTelegram, "resultado"),
        (EventoTelegram, "tipo"),
    ],
)
def test_banco_recusa_categoria_desconhecida_sem_save(modelo, campo):
    pessoa = participante_ativo()
    if modelo is Perfil:
        registro = pessoa.perfis.get()
    elif modelo is Audio:
        registro = baker.make(Audio, participante=pessoa, perfil=pessoa.perfis.get())
    elif modelo is Lembrete:
        registro = baker.make(Lembrete, participante=pessoa)
    else:
        registro = baker.make(EventoTelegram)
    registros = modelo.objects.filter(pk=registro.pk)
    for valor in (0, 32767):
        with pytest.raises(IntegrityError) as erro, transaction.atomic():
            registros.update(**{campo: valor})
        assert erro.value.__cause__.diag.constraint_name == f"{modelo._meta.db_table}_{campo}"
