from django.urls import include, path

app_name = "falae"
urlpatterns = [
    path("", include("falae.urls_entrada")),
]
