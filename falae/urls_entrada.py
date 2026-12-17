from django.urls import path

from falae import entrada

urlpatterns = [
    path("", entrada.inicio, name="inicio"),
]
