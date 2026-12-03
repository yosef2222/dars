import uuid

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _


class OrderStatus(models.TextChoices):
    PENDING = "pending", _("Awaiting payment")
    PAID = "paid", _("Paid")
    FAILED = "failed", _("Payment not completed")


class Order(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    checkout_token = models.UUIDField(unique=True, editable=False)
    purchaser = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="purchases")
    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="lesson_orders")
    offering = models.ForeignKey("catalog.TeacherOffering", on_delete=models.PROTECT)
    teacher = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="teaching_orders")
    program = models.ForeignKey("catalog.Program", on_delete=models.PROTECT)
    # These values are snapshots; later catalog edits do not change an order.
    description_en = models.CharField(max_length=200)
    description_ar = models.CharField(max_length=200)
    teacher_name = models.CharField(max_length=160)
    lesson_minutes = models.PositiveSmallIntegerField()
    amount = models.DecimalField(max_digits=10, decimal_places=3)
    currency = models.CharField(max_length=3)
    status = models.CharField(max_length=16, choices=OrderStatus, default=OrderStatus.PENDING)
    is_demo = models.BooleanField(default=False, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.CheckConstraint(condition=models.Q(amount__gt=0), name="order_positive_amount")]

    @property
    def title(self):
        from django.utils.translation import get_language
        return self.description_ar if get_language() == "ar" else self.description_en


class PaymentAttempt(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.OneToOneField(Order, on_delete=models.PROTECT, related_name="payment")
    provider = models.CharField(max_length=24)
    account = models.CharField(max_length=80)
    reference = models.CharField(max_length=100, unique=True)
    status = models.CharField(max_length=16, default="pending", choices=[("pending", _("Awaiting payment")), ("approved", _("Approved")), ("declined", _("Declined")), ("cancelled", _("Cancelled"))])
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    checked_at = models.DateTimeField(null=True, blank=True)


class PaymentReceipt(models.Model):
    """Only authenticated, normalized notifications, never card details/raw bodies."""
    provider = models.CharField(max_length=24)
    event_id = models.UUIDField()
    attempt = models.ForeignKey(PaymentAttempt, on_delete=models.PROTECT, related_name="receipts")
    digest = models.CharField(max_length=64)
    source = models.CharField(max_length=16)
    accepted = models.BooleanField(default=False)
    reason = models.CharField(max_length=80, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["provider", "event_id"], name="payment_provider_event_unique")]


class LessonCredit(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.OneToOneField(Order, on_delete=models.PROTECT, related_name="credit")
    status = models.CharField(max_length=16, choices=[("available", _("Available")), ("reserved", _("Reserved")), ("consumed", _("Used")), ("refunded", _("Refunded"))], default="available")
    created_at = models.DateTimeField(auto_now_add=True)


class CreditEntry(models.Model):
    credit = models.ForeignKey(LessonCredit, on_delete=models.PROTECT, related_name="entries")
    operation_key = models.CharField(max_length=100, unique=True)
    action = models.CharField(max_length=24, default="purchase")
    created_at = models.DateTimeField(auto_now_add=True)


class DemoSale(models.Model):
    """Local stand-in for the remote gateway's independent transaction storage."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    attempt = models.OneToOneField(PaymentAttempt, on_delete=models.PROTECT, related_name="demo_sale")
    amount = models.DecimalField(max_digits=10, decimal_places=3)
    currency = models.CharField(max_length=3)
    status = models.CharField(max_length=16, default="pending")
    completed_at = models.DateTimeField(null=True, blank=True)
