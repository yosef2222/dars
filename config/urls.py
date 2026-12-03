from django.contrib import admin
from django.urls import include, path
from core.health import health

urlpatterns = [
    path("health/", health, name="health"),
    path("admin/", admin.site.urls),
    path("", include("accounts.urls")),
    path("teaching/", include("teachers.urls")),
    path("agreements/", include("contracts.urls")),
    path("catalog/", include("catalog.urls")),
    path("purchases/", include("payments.urls")),
    path("schedule/", include("scheduling.urls")),
    path("classroom/", include("classroom.urls")),
    path("lessons/", include("lessons.urls")),
    path("reviews/", include("reviews.urls")),
]

