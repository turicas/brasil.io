from django.urls import include, path

app_name = "falae"
urlpatterns = [
    path("", include("falae.urls_entrada")),
    path("", include("falae.urls_conversa")),
    path("", include("falae.urls_audio")),
    path("", include("falae.urls_lembrete")),
]
