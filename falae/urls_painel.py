from django.urls import path

from falae import painel

urlpatterns = [
    path("painel/", painel.individual, name="painel"),
    path("geral/", painel.geral, name="geral"),
]
