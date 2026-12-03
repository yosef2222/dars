from django.contrib import admin

from core.admin import WorkflowReadOnlyAdmin
from .models import AvailabilitySlot, Booking, BookingEvent


@admin.register(Booking)
class BookingAdmin(WorkflowReadOnlyAdmin):
    list_display = ["id", "teacher", "student", "starts_at", "status", "is_demo"]
    list_filter = ["status", "is_demo"]


for model in (AvailabilitySlot, BookingEvent):
    admin.site.register(model, WorkflowReadOnlyAdmin)
