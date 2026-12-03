from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from accounts.models import User
from accounts.roles import has_role
from classroom.services import schedule_close
from core.audit import record
from payments.models import CreditEntry, LessonCredit, Order
from payments.providers import require_demo
from payments.services import eligible_students
from scheduling.models import AvailabilitySlot, Booking
from scheduling.services import lock_people, visible_bookings
from .models import Outcome, OutcomeEvent, Result, TeacherAccrual

CHARGED_RESULTS = {Result.COMPLETED, Result.STUDENT_ABSENT, Result.LATE_CANCEL}


def require_support(actor):
    if not has_role(actor, "support", "administrator"):
        raise PermissionDenied


def can_read(actor, booking):
    return (has_role(actor, "support", "administrator") or
            visible_bookings(actor).filter(pk=booking.pk).exists())


def support_queue():
    return Booking.objects.filter(status="confirmed").filter(
        Q(outcome__status="disputed") | Q(cancellation_requested_at__isnull=False) |
        Q(ends_at__lte=timezone.now())).select_related("student", "teacher", "outcome", "credit__order").order_by("starts_at", "pk")


@transaction.atomic
def act(actor, booking_id, action, revision, result="", note=""):
    candidate = Booking.objects.select_related("credit").get(pk=booking_id)
    if not can_read(actor, candidate):
        raise PermissionDenied
    # Same order as booking/cancellation, before acquiring the outcome row.
    lock_people(actor.pk, candidate.student_id, candidate.teacher_id)
    actor = User.objects.get(pk=actor.pk)
    if not actor.is_active or not can_read(actor, candidate):
        raise PermissionDenied
    order = Order.objects.select_for_update().get(pk=candidate.credit.order_id)
    credit = LessonCredit.objects.select_for_update().get(pk=candidate.credit_id)
    AvailabilitySlot.objects.select_for_update().get(pk=candidate.slot_id)
    booking = Booking.objects.select_for_update().get(pk=booking_id)
    if booking.is_demo:
        require_demo()
    if action == "propose":
        if actor.pk != booking.teacher_id:
            raise PermissionDenied
    elif action == "confirm":
        if actor.pk != booking.student_id:
            raise PermissionDenied
    elif action == "dispute":
        if actor.pk != booking.teacher_id and not eligible_students(actor).filter(pk=booking.student_id).exists():
            raise PermissionDenied
    elif action == "resolve":
        require_support(actor)
        if actor.pk in (booking.teacher_id, booking.student_id) or eligible_students(actor).filter(pk=booking.student_id).exists():
            raise PermissionDenied
    else:
        raise ValidationError(_("Choose an available action."))
    outcome = Outcome.objects.select_for_update().filter(booking=booking).first()
    if outcome and outcome.status == "resolved":
        # Safe network retries of exactly the final decision; conflicts stay visible.
        if not outcome.corrections.exists() and ((action == "confirm" and outcome.resolved_by_id == actor.pk and outcome.final_result == Result.COMPLETED) or (action == "resolve" and outcome.resolved_by_id == actor.pk and outcome.final_result == result)):
            return outcome
        raise ValidationError(_("This lesson already has a final result."))
    if booking.status != "confirmed" or credit.status != "reserved" or order.status != "paid":
        raise ValidationError(_("This booking has no reserved paid lesson to settle."))
    if booking.ends_at > timezone.now():
        # Only a previously recorded late cancellation can be reviewed before the end.
        if action != "resolve" or not booking.cancellation_requested_at or result not in {Result.LATE_CANCEL, Result.TECHNICAL}:
            raise ValidationError(_("Wait until the scheduled lesson has ended."))
    if revision != (outcome.revision if outcome else 0):
        raise ValidationError(_("The result changed. Refresh the page before deciding."))
    note = note.strip() if isinstance(note, str) else ""
    if len(note) > 2000 or (action != "confirm" and not note):
        raise ValidationError(_("Explain your decision in up to 2000 characters."))
    if action in {"propose", "resolve"} and result not in Result.values:
        raise ValidationError(_("Choose a valid lesson result."))
    if result == Result.LATE_CANCEL and not booking.cancellation_requested_at:
        raise ValidationError(_("There is no late cancellation request for this booking."))
    if outcome is None:
        outcome = Outcome.objects.create(booking=booking)
    if action == "propose":
        if outcome.status != "pending":
            raise ValidationError(_("A result was already submitted. Ask support to review any correction."))
        outcome.proposed_result = result
        outcome.status = "proposed" if result == Result.COMPLETED and not booking.cancellation_requested_at else "disputed"
    elif action == "dispute":
        if outcome.events.filter(action="dispute").exists():
            raise ValidationError(_("A review was already requested. Support will assess the recorded information."))
        outcome.status = "disputed"
        result = ""
    else:
        if action == "confirm":
            if outcome.status != "proposed" or outcome.proposed_result != Result.COMPLETED:
                raise ValidationError(_("Only an undisputed completed lesson can be confirmed."))
            result = Result.COMPLETED
        # No presence threshold automatically assigns fault or money.
        if result in {Result.STUDENT_ABSENT, Result.LATE_CANCEL} and not note:
            raise ValidationError(_("Explain your decision in up to 2000 characters."))
        credit.status = "consumed" if result in CHARGED_RESULTS else "available"
        credit.save(update_fields=["status"])
        CreditEntry.objects.create(credit=credit, operation_key=f"settle:{booking.pk}", action="consume" if result in CHARGED_RESULTS else "release")
        if result in CHARGED_RESULTS:
            TeacherAccrual.objects.create(booking=booking, teacher_id=booking.teacher_id, amount=booking.teacher_fee, currency=booking.currency)
        booking.status = result
        booking.save(update_fields=["status"])
        outcome.status = "resolved"
        outcome.final_result = result
        outcome.resolved_at = timezone.now()
        outcome.resolved_by = actor
        schedule_close(booking.pk, "lesson_settled")
    outcome.revision += 1
    outcome.save()
    OutcomeEvent.objects.create(outcome=outcome, actor=actor, action=action, result=result, note=note)
    record(actor, "lesson_" + action, booking, result=result, outcome_revision=outcome.revision)
    return outcome
