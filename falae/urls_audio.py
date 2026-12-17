from django.urls import path

from .audio.confirmacao import excluir
from .audio.reproducao import ouvir

urlpatterns = [
    path("audios/<int:pk>/ouvir/", ouvir, name="ouvir"),
    path("audios/<int:pk>/excluir/", excluir, name="excluir"),
    path("audios/excluir/", excluir, name="excluir_todos"),
]
