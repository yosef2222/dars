from django.urls import path
from . import views

urlpatterns = [
    path("", views.history, name="recording_history"),
    path("status/", views.status, name="recording_status"),
    path("action/", views.action, name="recording_action"),
    path("<uuid:recording_id>/audio/", views.audio, name="recording_audio"),
]
