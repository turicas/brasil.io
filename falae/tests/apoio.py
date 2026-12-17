from django.contrib.auth.models import Group, User
from django.utils import timezone
from model_bakery import baker

from falae.models import Aceite, CondicoesParticipacao, Participante, Perfil, Piloto


def convidar(usuario: User) -> None:
    grupo, _ = Group.objects.get_or_create(name="Falaê")
    usuario.groups.add(grupo)


def abrir_piloto() -> CondicoesParticipacao:
    versao = CondicoesParticipacao.vigente()
    if not versao:
        versao = CondicoesParticipacao.objects.create(texto="Combinados do piloto", exige_aceite=True)
        versao.publicar(baker.make(User, is_superuser=True, is_staff=True))
    piloto = Piloto.atual()
    if piloto.pausado:
        piloto.pausado = False
        piloto.save()
    return versao


def participante_ativo(usuario: User | None = None) -> Participante:
    usuario = usuario or baker.make(User, is_active=True)
    convidar(usuario)
    versao = abrir_piloto()
    participante = Participante.objects.create(usuario=usuario, maioridade_em=timezone.now())
    Aceite.objects.create(participante=participante, condicoes=versao, ip_origem="127.0.0.1")
    Perfil.objects.create(
        participante=participante,
        versao=1,
        pais="BR",
        uf="PE",
        municipio="Recife",
        sexo=Perfil.Sexo.FEMININO,
        ano_nascimento=1990,
    )
    return participante
