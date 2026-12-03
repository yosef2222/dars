import hashlib
from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from accounts.models import GuardianLink, User
from catalog.models import Program, TeacherOffering
from catalog.services import public_offerings
from contracts.forms import check_money
from core.audit import record
from .models import CreditEntry, DemoSale, LessonCredit, Order, OrderStatus, PaymentAttempt, PaymentReceipt
from .providers import demo_notification, require_demo, signature, verify_notification


def eligible_students(actor):
    if not actor.is_authenticated or not actor.is_active:
        return User.objects.none()
    own = Q(pk=actor.pk) if actor.groups.filter(name="student").exists() else Q(pk__in=[])
    linked = GuardianLink.objects.filter(guardian=actor).values("student_id") if actor.groups.filter(name="guardian").exists() else []
    return User.objects.filter(own | Q(pk__in=linked), is_active=True, student_profile__isnull=False, groups__name="student").distinct()


def visible_orders(actor):
    # A payer retains their receipts; a learner sees purchases assigned to them.
    return Order.objects.filter(Q(purchaser=actor) | Q(student=actor)).select_related("student", "payment", "credit")


@transaction.atomic
def create_order(actor, offering_id, student_id, token):
    require_demo()
    if not eligible_students(actor).filter(pk=student_id).exists():
        raise PermissionDenied
    candidate = TeacherOffering.objects.only("teacher_id").get(pk=offering_id)
    # Consistent user lock order also covers users with both teacher/student roles.
    list(User.objects.select_for_update().filter(pk__in=[actor.pk, student_id, candidate.teacher_id]).order_by("pk"))
    if not eligible_students(actor).filter(pk=student_id).exists():
        raise PermissionDenied
    existing = Order.objects.filter(checkout_token=token).first()
    if existing:
        if existing.purchaser_id != actor.pk or existing.student_id != student_id or existing.offering_id != offering_id:
            raise PermissionDenied
        return existing
    offering = TeacherOffering.objects.select_for_update(of=("self",)).select_related("teacher__teaching_application").get(pk=offering_id)
    program = Program.objects.select_for_update().get(pk=offering.program_id)
    if not public_offerings().filter(pk=offering.pk).exists() or offering.teacher_id == student_id:
        raise ValidationError(_("This lesson is no longer available for purchase."))
    amount = check_money(offering.price, offering.currency)
    order = Order.objects.create(checkout_token=token, purchaser=actor, student_id=student_id, offering=offering, teacher=offering.teacher, program=program,
        description_en=program.name_en, description_ar=program.name_ar, teacher_name=offering.teacher.teaching_application.public_name,
        lesson_minutes=program.duration_minutes, amount=amount, currency=offering.currency, is_demo=True)
    attempt = PaymentAttempt.objects.create(order=order, provider="demo", account="local-educational-demo", reference=f"DEMO-{order.pk}", expires_at=timezone.now() + timedelta(minutes=30))
    DemoSale.objects.create(attempt=attempt, amount=amount, currency=order.currency)
    record(actor, "order_created", order, mode="demo")
    return order


@transaction.atomic
def receive_notification(body, supplied_signature, source="callback"):
    result = verify_notification(body, supplied_signature)
    payment = PaymentAttempt.objects.filter(pk=result.payment_id).first()
    if payment is None:
        raise ValidationError(_("Invalid payment notification."))
    order = Order.objects.select_for_update().get(pk=payment.order_id)
    payment = PaymentAttempt.objects.select_for_update().get(pk=payment.pk)
    digest = hashlib.sha256(body).hexdigest()
    receipt, created = PaymentReceipt.objects.get_or_create(provider=result.provider, event_id=result.event_id,
        defaults={"attempt": payment, "digest": digest, "source": source})
    if not created:
        if receipt.digest != digest or receipt.attempt_id != payment.pk:
            record(None, "payment_event_conflict", order)
            return False
        return receipt.accepted
    expected = (payment.provider, payment.account, payment.reference, order.pk, order.amount, order.currency)
    actual = (result.provider, result.account, result.reference, result.order_id, result.amount, result.currency)
    if actual != expected or not order.is_demo:
        receipt.reason = "order_details_mismatch"
    elif payment.status != "pending" and payment.status != result.status:
        receipt.reason = "terminal_status_conflict"
    else:
        payment.status = result.status
        payment.checked_at = timezone.now()
        payment.save(update_fields=["status", "checked_at"])
        if result.status == "approved":
            order.status = OrderStatus.PAID
            order.paid_at = order.paid_at or timezone.now()
            credit, _created = LessonCredit.objects.get_or_create(order=order)
            CreditEntry.objects.get_or_create(operation_key=f"purchase:{order.pk}", defaults={"credit": credit})
        else:
            order.status = OrderStatus.FAILED
        order.save(update_fields=["status", "paid_at"])
        receipt.accepted = True
    receipt.save(update_fields=["reason", "accepted"])
    record(None, "payment_confirmed" if receipt.accepted else "payment_rejected", order, source=source, status=result.status, reason=receipt.reason)
    return receipt.accepted


def simulate_payment(actor, order_id, outcome):
    require_demo()
    if outcome not in {"approved", "declined", "cancelled"}:
        raise ValidationError(_("Choose a valid test outcome."))
    # Simulated gateway commit precedes notification, just as an external payment would.
    with transaction.atomic():
        order = Order.objects.get(pk=order_id, purchaser=actor, is_demo=True)
        sale = DemoSale.objects.select_for_update().select_related("attempt").get(attempt__order=order)
        if sale.status == "pending":
            sale.status = "cancelled" if timezone.now() > sale.attempt.expires_at else outcome
            sale.completed_at = timezone.now()
            sale.save(update_fields=["status", "completed_at"])
        body = demo_notification(sale)
    return receive_notification(body, signature(body))


def reconcile_order(actor, order_id):
    require_demo()
    order = Order.objects.get(pk=order_id, purchaser=actor, is_demo=True)
    sale = DemoSale.objects.select_related("attempt").get(attempt__order=order)
    if sale.status == "pending":
        return False
    body = demo_notification(sale)
    return receive_notification(body, signature(body), source="query")
