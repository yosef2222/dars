from django.urls import path

from . import views

urlpatterns = [path("", views.catalog, name="catalog"), path("manage/", views.manage, name="manage_catalog"), path("teachers/<int:teacher_id>/", views.teacher_card, name="public_teacher")]
