from django.urls import path

from . import views

urlpatterns = [
    path("application/", views.application_view, name="teaching_application"),
    path("application/submit/", views.submit, name="submit_application"),
    path("application/documents/", views.upload_document, name="upload_application_document"),
    path("documents/<uuid:document_id>/", views.download_document, name="application_document"),
    path("documents/<uuid:document_id>/remove/", views.remove_document, name="remove_application_document"),
    path("review/", views.review_queue, name="application_review_queue"),
    path("review/<int:application_id>/", views.review_detail, name="application_review"),
]
