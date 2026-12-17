from django import forms
from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin
from django.contrib.auth.models import Group

from falae.acesso import GRUPO
from falae.combinados import TEXTO_INICIAL
from falae.models import Aceite, CondicoesParticipacao, Perfil, Piloto

from .base import BUSCA_PARTICIPANTE, AdministracaoPiloto


class FormularioGrupo(forms.ModelForm):
    def clean_name(self):
        nome = self.cleaned_data["name"]
        if nome == GRUPO:
            raise forms.ValidationError("Este nome é reservado para os convites do Falaê.")
        return nome


admin.site.unregister(Group)


@admin.register(Group)
class GrupoAdmin(GroupAdmin):
    def get_form(self, request, obj=None, **kwargs):
        if not request.user.is_superuser:
            kwargs["form"] = FormularioGrupo
        return super().get_form(request, obj, **kwargs)

    def has_change_permission(self, request, obj=None):
        if obj and obj.name == GRUPO and not request.user.is_superuser:
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if obj and obj.name == GRUPO and not request.user.is_superuser:
            return False
        return super().has_delete_permission(request, obj)


@admin.register(Piloto)
class PilotoAdmin(AdministracaoPiloto):
    list_display = ("__str__", "alterado_em", "aberto_desde")
    list_filter = ("pausado",)
    readonly_fields = ("alterado_em", "aberto_desde")
    fields = ("pausado", "alterado_em", "aberto_desde")

    def has_add_permission(self, request):
        return request.user.is_superuser and not Piloto.objects.exists()

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser


class Publicacao(forms.ModelForm):
    publicar = forms.BooleanField(
        label="Publicar esta versão ao salvar",
        required=False,
        help_text="Depois da publicação, não será possível editar este texto.",
    )
    exige_aceite = forms.TypedChoiceField(
        label="Quem já aceitou precisa renovar o aceite?",
        required=False,
        choices=(
            ("", "Escolha antes de publicar"),
            (True, "Sim, mudaram as condições"),
            (False, "Não, só revisei o texto"),
        ),
        coerce=lambda valor: valor == "True",
        empty_value=None,
        help_text=(
            "Se as condições mudarem, marque Sim. Até renovar o aceite, a pessoa não poderá contribuir "
            "nem receberá lembretes. Uma revisão de texto não dispensa um aceite obrigatório anterior."
        ),
    )

    def clean(self):
        dados = super().clean()
        if dados.get("publicar") and dados.get("exige_aceite") is None:
            self.add_error("exige_aceite", "Indique se será necessário renovar o aceite.")
        return dados


@admin.register(CondicoesParticipacao)
class CondicoesParticipacaoAdmin(AdministracaoPiloto):
    form = Publicacao
    list_display = ("__str__", "publicada_em", "publicada_por", "exige_aceite")
    list_select_related = ("publicada_por",)
    list_filter = ("exige_aceite", "publicada_em")
    search_fields = ("=id", "texto", "publicada_por__username")
    readonly_fields = ("publicada_em", "publicada_por")

    def get_fields(self, request, obj=None):
        if obj and obj.publicada_em:
            return ("texto", "exige_aceite", "publicada_em", "publicada_por")
        return ("texto", "exige_aceite", "publicar")

    def get_changeform_initial_data(self, request):
        atual = CondicoesParticipacao.vigente()
        return {"texto": atual.texto if atual else TEXTO_INICIAL}

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser and not (obj and obj.publicada_em)

    def save_model(self, request, obj, form, change):
        if form.cleaned_data.get("publicar"):
            obj.publicar(request.user)
        else:
            super().save_model(request, obj, form, change)


@admin.register(Perfil)
class PerfilAdmin(AdministracaoPiloto):
    list_display = ("participante", "versao", "criado_em", "sexo", "ano_nascimento", "pais", "uf", "municipio")
    fields = list_display
    list_select_related = ("participante__usuario",)
    list_filter = ("sexo", "ano_nascimento", "pais", "uf")
    search_fields = (*BUSCA_PARTICIPANTE, "municipio")
    ordering = ("-criado_em", "-pk")


@admin.register(Aceite)
class AceiteAdmin(AdministracaoPiloto):
    list_display = ("participante", "condicoes", "criado_em")
    list_select_related = ("participante__usuario", "condicoes")
    list_filter = ("condicoes", "criado_em")
    search_fields = BUSCA_PARTICIPANTE
