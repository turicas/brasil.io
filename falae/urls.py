from django.urls import include, path

app_name = "falae"
urlpatterns = [
    path("", include(f"falae.urls_{modulo}")) for modulo in ("entrada", "conversa", "audio", "lembrete", "painel")
]
