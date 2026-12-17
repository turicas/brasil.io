from django.urls import path

from falae import entrada

urlpatterns = [
    path("", entrada.inicio, name="inicio"),
    path("participacao/", entrada.participacao, name="participacao"),
    path("privacidade-do-robo/", entrada.privacidade, name="privacidade"),
    path("perfil/", entrada.perfil, name="perfil"),
]
