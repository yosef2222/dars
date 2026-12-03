from django.urls import path

from . import views


urlpatterns = [
    path("", views.schedule, name="schedule"),
    path("availability/", views.availability, name="teacher_availability"),
    path("availability/<uuid:slot_id>/withdraw/", views.withdraw, name="withdraw_slot"),
    path("book/<uuid:credit_id>/", views.choose_time, name="book_lesson"),
    path("lessons/<uuid:booking_id>/", views.detail, name="booking_detail"),
    path("lessons/<uuid:booking_id>/cancel/", views.cancel, name="cancel_booking"),
]
