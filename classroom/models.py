import uuid

from django.db import models
from django.utils.translation import gettext_lazy as _


class Classroom(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    booking = models.OneToOneField("scheduling.Booking", on_delete=models.PROTECT, related_name="classroom")
    room_name = models.CharField(max_length=80, unique=True, editable=False)
    status = models.CharField(max_length=16, default="pending", choices=[("pending", _("Preparing")), ("ready", _("Ready")), ("closing", _("Closing")), ("closed", _("Closed"))])
    provider_sid = models.CharField(max_length=100, blank=True)
    close_reason = models.CharField(max_length=40, blank=True)
    last_error = models.CharField(max_length=80, blank=True)
    close_attempts = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    prepared_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)


class AccessEvent(models.Model):
    classroom = models.ForeignKey(Classroom, on_delete=models.PROTECT, related_name="access_events")
    actor = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    # No access token is stored. Issuance does not prove connection or attendance.
