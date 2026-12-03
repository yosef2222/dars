from django.urls import path

from . import views

urlpatterns = [
    path("", views.agreement_list, name="agreements"),
    path("generate/<int:application_id>/", views.generate, name="generate_agreement"),
    path("<uuid:contract_id>/", views.detail, name="agreement_detail"),
    path("<uuid:contract_id>/accept/", views.accept, name="accept_agreement"),
    path("<uuid:contract_id>/signed-copy/", views.signed_copy, name="record_signed_agreement"),
    path("<uuid:contract_id>/activate/", views.activate, name="activate_agreement"),
    path("<uuid:contract_id>/end/", views.end, name="end_agreement"),
    path("<uuid:contract_id>/download/<str:kind>/", views.download, name="download_agreement"),
]
