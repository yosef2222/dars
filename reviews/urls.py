from django.urls import path
from . import views

urlpatterns = [
    path("", views.mine, name="my_reviews"),
    path("received/", views.received, name="received_reviews"),
    path("moderation/", views.moderation_queue, name="review_moderation"),
    path("moderation/<uuid:review_id>/", views.moderation_detail, name="review_moderation_detail"),
    path("reports/", views.report_queue, name="review_reports"),
    path("reports/<uuid:report_id>/", views.report_detail, name="review_report_detail"),
    path("lesson/<uuid:booking_id>/", views.write, name="write_review"),
    path("<uuid:review_id>/report/", views.report_review, name="report_review"),
]
