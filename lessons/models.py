import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils.translation import gettext_lazy as _


class Result(models.TextChoices):
    COMPLETED = "completed", _("Lesson completed")
    STUDENT_ABSENT = "student_no_show", _("Learner did not attend")
    TEACHER_ABSENT = "teacher_no_show", _("Teacher did not attend")
    BOTH_ABSENT = "both_no_show", _("Neither participant attended")
    LATE_CANCEL = "cancelled_late", _("Late cancellation approved")
    TECHNICAL = "technical_cancelled", _("Cancelled after a technical problem")


class Outcome(models.Model):
    booking = models.OneToOneField("scheduling.Booking", on_delete=models.PROTECT, related_name="outcome")
    status = models.CharField(max_length=16, default="pending", choices=[("pending", _("Awaiting a result")), ("proposed", _("Awaiting learner confirmation")), ("disputed", _("Needs support review")), ("resolved", _("Final result"))])
    proposed_result = models.CharField(max_length=24, choices=Result, blank=True)
    final_result = models.CharField(max_length=24, choices=Result, blank=True)
    revision = models.PositiveIntegerField(default=0)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    policy_version = models.CharField(max_length=24, default="outcomes-v1", editable=False)


class OutcomeEvent(models.Model):
    outcome = models.ForeignKey(Outcome, on_delete=models.PROTECT, related_name="events")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    action = models.CharField(max_length=16, choices=[("propose", _("Result proposed")), ("dispute", _("Review requested")), ("confirm", _("Confirmed by learner")), ("resolve", _("Support decision"))])
    result = models.CharField(max_length=24, choices=Result, blank=True)
    note = models.TextField(max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]


class TeacherAccrual(models.Model):
    booking = models.OneToOneField("scheduling.Booking", on_delete=models.PROTECT, related_name="accrual")
    teacher = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="accruals")
    amount = models.DecimalField(max_digits=10, decimal_places=3)
    currency = models.CharField(max_length=3)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "pk"]
        constraints = [models.CheckConstraint(condition=models.Q(amount__gt=0), name="accrual_positive_amount")]


class CorrectionRecord(models.Model):
    """Business actions append records; editing/deleting loaded rows is blocked."""
    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError(_("Correction records cannot be changed or deleted."))
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError(_("Correction records cannot be changed or deleted."))


class OutcomeCorrection(CorrectionRecord):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    outcome = models.ForeignKey(Outcome, on_delete=models.PROTECT, related_name="corrections")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    revision = models.PositiveIntegerField()
    from_result = models.CharField(max_length=24, choices=Result)
    to_result = models.CharField(max_length=24, choices=Result)
    note = models.TextField(max_length=2000)
    teacher_delta = models.DecimalField(max_digits=10, decimal_places=3)
    currency = models.CharField(max_length=3)
    credit_before = models.CharField(max_length=16)
    credit_after = models.CharField(max_length=16)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["outcome", "revision"], name="one_correction_per_outcome_revision"),
            models.CheckConstraint(condition=~models.Q(from_result=models.F("to_result")), name="correction_changes_result"),
        ]


class AccrualAdjustment(CorrectionRecord):
    correction = models.OneToOneField(OutcomeCorrection, on_delete=models.PROTECT, related_name="adjustment")
    teacher = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="accrual_adjustments")
    amount = models.DecimalField(max_digits=10, decimal_places=3)
    currency = models.CharField(max_length=3)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "pk"]
        constraints = [models.CheckConstraint(condition=~models.Q(amount=0), name="adjustment_amount_nonzero")]


class PresenceEvent(models.Model):
    id = models.UUIDField(primary_key=True, editable=False)
    booking = models.ForeignKey("scheduling.Booking", on_delete=models.PROTECT, related_name="presence_events")
    participant = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    kind = models.CharField(max_length=24, choices=[("participant_joined", _("Connected")), ("participant_left", _("Disconnected"))])
    room_sid = models.CharField(max_length=100)
    participant_sid = models.CharField(max_length=100)
    occurred_at = models.DateTimeField()
    received_at = models.DateTimeField(auto_now_add=True)
    digest = models.CharField(max_length=64)
    is_synthetic = models.BooleanField(default=False, editable=False)

    class Meta:
        ordering = ["occurred_at", "received_at", "pk"]
