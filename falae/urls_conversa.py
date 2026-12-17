from django.urls import path

from .robo.entrada import webhook
from .robo.vinculo import telegram

urlpatterns = [
    path("telegram/", telegram, name="telegram"),
    path("webhook/telegram/", webhook, name="webhook"),
]
