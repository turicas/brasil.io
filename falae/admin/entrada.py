from django import forms
from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin
from django.contrib.auth.models import Group

from falae.acesso import GRUPO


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
