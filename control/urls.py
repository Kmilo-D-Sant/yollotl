from django.urls import path
from . import views

urlpatterns = [
    path("", views.index, name="index"),
    path("historial/", views.historial, name="historial"),
    path("api/comando/", views.api_comando, name="api_comando"),
    path("api/estado/", views.api_estado, name="api_estado"),
    path("api/ultima-medicion/", views.ultima_medicion_api, name="ultima_medicion_api"),
    path("api/telemetria/", views.api_telemetria, name="api_telemetria"),
    path("api/consumo/", views.api_consumo, name="api_consumo"),
]
