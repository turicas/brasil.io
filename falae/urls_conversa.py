from django.urls import path

from .robo.entrada import webhook

urlpatterns = [
    path("webhook/telegram/", webhook, name="webhook"),
]
