import uuid

from django.conf import settings
from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import DateTimeRangeField, RangeBoundary, RangeOperators
from django.db import models
from django.utils.translation import gettext_lazy as _


class TimeSpan(models.Func):
    function = "TSTZRANGE"
    output_field = DateTimeRangeField()


def interval_expression():
    return TimeSpan("starts_at", "ends_at", RangeBoundary())


class AvailabilitySlot(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    teacher = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="availability_slots")
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    lesson_minutes = models.PositiveSmallIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["starts_at"]
        constraints = [
            models.CheckConstraint(condition=models.Q(ends_at__gt=models.F("starts_at")), name="slot_positive_interval"),
            models.CheckConstraint(condition=models.Q(lesson_minutes__gte=15, lesson_minutes__lte=180), name="slot_duration_range"),
            ExclusionConstraint(name="teacher_slots_no_overlap", expressions=[("teacher", RangeOperators.EQUAL), (interval_expression(), RangeOperators.OVERLAPS)], condition=models.Q(withdrawn_at__isnull=True)),
        ]


class BookingStatus(models.TextChoices):
    CONFIRMED = "confirmed", _("Booked")
    CANCELLED_EARLY = "cancelled_early", _("Cancelled in advance")
    CANCELLED_TEACHER = "cancelled_by_teacher", _("Cancelled by teacher")
    COMPLETED = "completed", _("Lesson completed")
    STUDENT_ABSENT = "student_no_show", _("Learner did not attend")
    TEACHER_ABSENT = "teacher_no_show", _("Teacher did not attend")
    BOTH_ABSENT = "both_no_show", _("Neither participant attended")
    LATE_CANCEL = "cancelled_late", _("Late cancellation approved")
    TECHNICAL = "technical_cancelled", _("Cancelled after a technical problem")


class Booking(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    request_token = models.UUIDField(unique=True, editable=False)
    slot = models.ForeignKey(AvailabilitySlot, on_delete=models.PROTECT, related_name="bookings")
    credit = models.ForeignKey("payments.LessonCredit", on_delete=models.PROTECT, related_name="bookings")
    teacher = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="teaching_bookings")
    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="learning_bookings")
    booked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="bookings_made")
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    lesson_minutes = models.PositiveSmallIntegerField()
    contract = models.ForeignKey("contracts.Contract", on_delete=models.PROTECT, related_name="bookings")
    teacher_fee = models.DecimalField(max_digits=10, decimal_places=3)
    currency = models.CharField(max_length=3)
    status = models.CharField(max_length=24, choices=BookingStatus, default=BookingStatus.CONFIRMED)
    is_demo = models.BooleanField(default=False, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="bookings_cancelled")
    cancellation_reason = models.TextField(max_length=1000, blank=True)
    cancellation_requested_at = models.DateTimeField(null=True, blank=True)
    cancellation_requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="cancellations_requested")
    cancellation_request_reason = models.TextField(max_length=1000, blank=True)

    class Meta:
        ordering = ["starts_at"]
        constraints = [
            models.CheckConstraint(condition=models.Q(ends_at__gt=models.F("starts_at")), name="booking_positive_interval"),
            models.CheckConstraint(condition=~models.Q(student=models.F("teacher")), name="booking_participants_differ"),
            models.CheckConstraint(condition=models.Q(teacher_fee__gt=0), name="booking_positive_teacher_fee"),
            models.UniqueConstraint(fields=["slot"], condition=models.Q(status="confirmed"), name="one_active_booking_per_slot"),
            models.UniqueConstraint(fields=["credit"], condition=models.Q(status="confirmed"), name="one_active_booking_per_credit"),
            ExclusionConstraint(name="teacher_bookings_no_overlap", expressions=[("teacher", RangeOperators.EQUAL), (interval_expression(), RangeOperators.OVERLAPS)], condition=models.Q(status="confirmed")),
            ExclusionConstraint(name="student_bookings_no_overlap", expressions=[("student", RangeOperators.EQUAL), (interval_expression(), RangeOperators.OVERLAPS)], condition=models.Q(status="confirmed")),
        ]


class BookingEvent(models.Model):
    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name="events")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    action = models.CharField(max_length=24, choices=[("booked", _("Booked")), ("cancelled_early", _("Cancelled in advance")), ("cancelled_by_teacher", _("Cancelled by teacher")), ("cancellation_requested", _("Cancellation requested"))])
    note = models.TextField(max_length=1000, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
