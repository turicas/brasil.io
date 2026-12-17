from django.urls import path

from falae.lembrete.preferencia import preferencias

urlpatterns = [path("lembretes/", preferencias, name="lembretes")]
