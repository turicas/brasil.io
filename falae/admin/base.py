from django.contrib import admin

BUSCA_PARTICIPANTE = ("participante__usuario__username", "=participante__id")


class AdministracaoPiloto(admin.ModelAdmin):
    list_per_page = 500
    actions = None

    def lookup_allowed(self, lookup, value):
        # O Admin permite filtrar pela URL até campos locais ocultos no formulário.
        if self.fields and lookup.split("__", 1)[0] not in self.fields:
            return False
        return super().lookup_allowed(lookup, value)

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return False

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
