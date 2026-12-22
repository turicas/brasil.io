from datetime import date
from pathlib import Path

import pytest
from django.contrib.auth.models import Permission, User
from django.urls import reverse
from model_bakery import baker

from covid19.models import StateSpreadsheet


@pytest.mark.django_db
class TestAdminPlanilha:
    @pytest.fixture
    def planilha(self):
        autor = baker.make(User, is_staff=True, is_superuser=False)
        autor.user_permissions.add(Permission.objects.get(codename="change_statespreadsheet"))
        return baker.make(
            StateSpreadsheet,
            user=autor,
            state="PR",
            date=date.today(),
            status=StateSpreadsheet.DEPLOYED,
            data={"table": [{"state": "PR", "confirmed": 12}], "warnings": ["Verificar total"], "errors": []},
        )

    def test_autor_com_permissao_de_alteracao_so_pode_consultar(self, client, planilha):
        client.force_login(planilha.user)
        url = reverse("admin:covid19_statespreadsheet_change", args=[planilha.pk])

        resposta = client.get(url, HTTP_USER_AGENT="Mozilla/5.0")

        assert resposta.status_code == 200
        assert b"Verificar total" in resposta.content
        assert b'name="_save"' not in resposta.content

    @pytest.mark.parametrize("superusuario", [False, True])
    def test_bloqueia_post_e_preserva_dados_e_autoria(self, client, planilha, superusuario):
        autor = planilha.user
        dados = planilha.data
        usuario = baker.make(User, is_staff=True, is_superuser=True) if superusuario else autor
        client.force_login(usuario)
        url = reverse("admin:covid19_statespreadsheet_change", args=[planilha.pk])

        resposta = client.post(url, {"_save": "Salvar"}, HTTP_USER_AGENT="Mozilla/5.0")

        planilha.refresh_from_db()
        assert planilha.data == dados
        assert planilha.user == autor
        assert resposta.status_code == 403

    def test_permite_enviar_nova_planilha(self, admin_client):
        arquivo = Path(__file__).parent / "data" / "sample-PR.csv"
        with arquivo.open("rb") as planilha:
            resposta = admin_client.post(
                reverse("admin:covid19_statespreadsheet_add"),
                {
                    "date": date.today().isoformat(),
                    "state": "PR",
                    "boletim_urls": "https://brasil.io",
                    "file": planilha,
                },
                HTTP_USER_AGENT="Mozilla/5.0",
            )

        assert resposta.status_code == 302
        assert StateSpreadsheet.objects.get().table_data
