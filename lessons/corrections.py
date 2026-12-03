import uuid
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from accounts.models import GuardianLink, User
from accounts.roles import has_role
from core.audit import record
from payments.models import CreditEntry, LessonCredit, Order
from payments.providers import require_demo
from scheduling.models import AvailabilitySlot, Booking
from scheduling.services import lock_people
from .ledger import booking_balance
from .models import AccrualAdjustment, Outcome, OutcomeCorrection, Result
from .services import CHARGED_RESULTS


def can_correct(actor, booking):
    return (has_role(actor, "administrator") and actor.pk not in {booking.student_id, booking.teacher_id}
        and not GuardianLink.objects.filter(guardian=actor, student_id=booking.student_id).exists())


def correction_plan(booking, outcome, credit, order, result):
    """Read-only preview; the same checks run again under settlement locks."""
    if outcome is None or outcome.status != "resolved" or booking.status != outcome.final_result or order.status != "paid":
        raise ValidationError(_("Only a settled paid lesson can be corrected."))
    if result not in Result.values or result == outcome.final_result:
        raise ValidationError(_("Choose a different valid lesson result."))
    if result == Result.LATE_CANCEL and not booking.cancellation_requested_at:
        raise ValidationError(_("There is no late cancellation request for this booking."))
    if booking.ends_at > timezone.now() and (not booking.cancellation_requested_at or result not in {Result.LATE_CANCEL, Result.TECHNICAL}):
        raise ValidationError(_("Wait until the scheduled lesson has ended."))
    old_charged, new_charged = outcome.final_result in CHARGED_RESULTS, result in CHARGED_RESULTS
    expected = booking.teacher_fee if old_charged else Decimal("0")
    if booking_balance(booking.pk) != expected:
        raise ValidationError(_("The recorded teacher balance needs review before this result can be corrected."))
    if old_charged or old_charged != new_charged:
        other_usage = Booking.objects.filter(credit=credit, status__in=["confirmed", *CHARGED_RESULTS]).exclude(pk=booking.pk).exists()
        if other_usage or credit.status != ("consumed" if old_charged else "available"):
            raise ValidationError(_("This paid lesson has been reused or changed. Review its later bookings before changing the charge."))
    return {"delta": (booking.teacher_fee if new_charged else Decimal("0")) - expected,
        "new_credit": ("consumed" if new_charged else "available") if old_charged != new_charged else credit.status,
        "changes_charge": old_charged != new_charged, "result_label": Result(result).label,
        "new_balance": booking.teacher_fee if new_charged else Decimal("0")}


@transaction.atomic
def correct(actor, booking_id, revision, result, note, request_token):
    candidate = Booking.objects.select_related("credit").get(pk=booking_id)
    if not can_correct(actor, candidate):
        raise PermissionDenied
    # Match settlement/booking: people -> order -> credit -> slot -> booking -> outcome.
    lock_people(actor.pk, candidate.student_id, candidate.teacher_id)
    actor = User.objects.get(pk=actor.pk)
    if not can_correct(actor, candidate):
        raise PermissionDenied
    order = Order.objects.select_for_update().get(pk=candidate.credit.order_id)
    credit = LessonCredit.objects.select_for_update().get(pk=candidate.credit_id)
    AvailabilitySlot.objects.select_for_update().get(pk=candidate.slot_id)
    booking = Booking.objects.select_for_update().get(pk=booking_id)
    outcome = Outcome.objects.select_for_update().filter(booking=booking).first()
    if booking.is_demo or order.is_demo:
        require_demo()
    if type(request_token) is not uuid.UUID or type(revision) is not int:
        raise ValidationError(_("Refresh the correction form and try again."))
    note = note.strip() if isinstance(note, str) else ""
    if not note or len(note) > 2000:
        raise ValidationError(_("Explain your decision in up to 2000 characters."))
    existing = OutcomeCorrection.objects.filter(pk=request_token).first()
    if existing:
        if (existing.outcome_id == (outcome.pk if outcome else None) and existing.actor_id == actor.pk
                and existing.revision == revision + 1 and existing.to_result == result and existing.note == note):
            return existing
        raise ValidationError(_("This correction request was already used with different details."))
    if outcome is not None and revision != outcome.revision:
        raise ValidationError(_("The result changed. Refresh the page before deciding."))
    plan = correction_plan(booking, outcome, credit, order, result)
    before = credit.status
    if plan["changes_charge"]:
        credit.status = plan["new_credit"]
        credit.save(update_fields=["status"])
        CreditEntry.objects.create(credit=credit, operation_key=f"correction:{request_token}", action="consume" if credit.status == "consumed" else "release")
    delta = plan["delta"]
    item = OutcomeCorrection.objects.create(id=request_token, outcome=outcome, actor=actor, revision=outcome.revision + 1,
        from_result=outcome.final_result, to_result=result, note=note, teacher_delta=delta, currency=booking.currency,
        credit_before=before, credit_after=credit.status)
    if delta:
        AccrualAdjustment.objects.create(correction=item, teacher_id=booking.teacher_id, amount=delta, currency=booking.currency)
    booking.status = result
    booking.save(update_fields=["status"])
    # Original settlement author/time and events remain unchanged.
    outcome.final_result, outcome.revision = result, item.revision
    outcome.save(update_fields=["final_result", "revision"])
    record(actor, "lesson_corrected", booking, correction_id=str(item.pk), from_result=item.from_result, to_result=result,
        teacher_delta=str(delta), currency=booking.currency, outcome_revision=item.revision)
    return item
