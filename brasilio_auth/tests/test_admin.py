import pytest
from django.contrib.auth.models import Permission, User
from django.urls import reverse
from model_bakery import baker

from brasilio_auth.models import NewsletterSubscriber


@pytest.mark.django_db
class TestExportacaoNewsletter:
    @pytest.fixture
    def exportar(self, client):
        def baixar_csv(usuario):
            client.force_login(usuario)
            return client.get(reverse("admin:subscribers-export"), HTTP_USER_AGENT="Mozilla/5.0")

        return baixar_csv

    def test_nega_acesso_a_staff_sem_permissao(self, exportar):
        usuario = baker.make(User, is_staff=True, is_superuser=False)

        assert exportar(usuario).status_code == 403

    def test_exige_staff_mesmo_com_permissao_de_visualizacao(self, exportar):
        usuario = baker.make(User, is_staff=False)
        usuario.user_permissions.add(Permission.objects.get(codename="view_newslettersubscriber"))

        assert exportar(usuario).status_code == 302

    @pytest.mark.parametrize("permissao", ["view_newslettersubscriber", "change_newslettersubscriber"])
    def test_exporta_assinantes_com_permissao_de_consulta_ou_alteracao(self, exportar, permissao):
        usuario = baker.make(User, is_staff=True, is_superuser=False)
        usuario.user_permissions.add(Permission.objects.get(codename=permissao))
        assinante = baker.make(User, username="ana", email="ana@example.com")
        baker.make(NewsletterSubscriber, user=assinante)

        resposta = exportar(usuario)

        assert resposta.status_code == 200
        assert b"ana,ana@example.com" in b"".join(resposta.streaming_content)
