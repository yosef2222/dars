from django.urls import path
from . import views

urlpatterns = [
    path("support/", views.queue, name="lesson_support"),
    path("earnings/", views.earnings, name="teacher_earnings"),
    path("livekit-webhook/", views.webhook, name="lesson_webhook"),
    path("<uuid:booking_id>/correct/", views.correct_result, name="correct_lesson_result"),
    path("<uuid:booking_id>/", views.detail, name="lesson_result"),
]
