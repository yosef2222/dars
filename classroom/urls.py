from django.urls import include, path

from . import views


urlpatterns = [
    path("<uuid:booking_id>/recordings/", include("recordings.urls")),
    path("<uuid:booking_id>/", views.classroom, name="classroom"),
    path("<uuid:booking_id>/access/", views.access, name="classroom_access"),
    path("<uuid:booking_id>/status/", views.status, name="classroom_status"),
]
