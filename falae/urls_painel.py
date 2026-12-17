from django.urls import path

from falae import painel

urlpatterns = [path("geral/", painel.geral, name="geral")]
