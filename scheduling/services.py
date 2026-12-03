from datetime import datetime, time, timedelta, timezone as datetime_timezone
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from accounts.models import GuardianLink, User
from contracts.services import current_contracts
from core.audit import record
from payments.models import CreditEntry, LessonCredit, Order
from payments.providers import require_demo
from payments.services import eligible_students
from .models import AvailabilitySlot, Booking, BookingEvent, BookingStatus


def require_teacher(actor):
    if not actor.is_authenticated or not actor.is_active or not actor.groups.filter(name="teacher").exists():
        raise PermissionDenied


def lock_people(*ids):
    return list(User.objects.select_for_update().filter(pk__in=set(ids)).order_by("pk"))


def valid_start(starts_at):
    now = timezone.now()
    if timezone.is_naive(starts_at) or starts_at < now + timedelta(hours=settings.BOOKING_MIN_NOTICE_HOURS) or starts_at > now + timedelta(days=settings.BOOKING_HORIZON_DAYS):
        raise ValidationError(_("Choose a time at least one hour ahead and within the next 90 days."))


def agreement_for(teacher_id, starts_at, minutes, currency=None):
    teacher = User.objects.get(pk=teacher_id)
    if not teacher.is_active or not teacher.groups.filter(name="teacher").exists() or not hasattr(teacher, "teaching_application") or teacher.teaching_application.status != "approved":
        raise ValidationError(_("This teacher is not currently available for booking."))
    day = starts_at.astimezone(ZoneInfo("Asia/Muscat")).date()
    query = current_contracts(teacher_id).filter(starts_on__lte=day, lesson_minutes=minutes).filter(Q(ends_on__isnull=True) | Q(ends_on__gte=day))
    if currency:
        query = query.filter(currency=currency)
    agreement = query.first()
    if agreement is None:
        raise ValidationError(_("An active agreement must cover this lesson's date, duration and currency."))
    return agreement


def overlap(query, start, end):
    # Half-open intervals allow adjacent lessons: 10:00-10:50 and 10:50-11:40.
    return query.filter(starts_at__lt=end, ends_at__gt=start)


def participants_busy(teacher_id, student_id, start, end):
    people = {teacher_id, student_id}
    return overlap(Booking.objects.filter(status=BookingStatus.CONFIRMED).filter(Q(teacher_id__in=people) | Q(student_id__in=people)), start, end).exists()


@transaction.atomic
def publish_slot(actor, starts_at, lesson_minutes):
    require_teacher(actor)
    lock_people(actor.pk)
    valid_start(starts_at)
    if not isinstance(lesson_minutes, int) or not 15 <= lesson_minutes <= 180:
        raise ValidationError(_("Choose a lesson duration between 15 and 180 minutes."))
    agreement_for(actor.pk, starts_at, lesson_minutes)
    # Add elapsed minutes in UTC, including when local clocks move for DST.
    ends_at = starts_at.astimezone(datetime_timezone.utc) + timedelta(minutes=lesson_minutes)
    if overlap(AvailabilitySlot.objects.filter(teacher=actor, withdrawn_at__isnull=True), starts_at, ends_at).exists() or participants_busy(actor.pk, actor.pk, starts_at, ends_at):
        raise ValidationError(_("This time overlaps an existing slot or lesson."))
    try:
        with transaction.atomic():
            slot = AvailabilitySlot.objects.create(teacher=actor, starts_at=starts_at, ends_at=ends_at, lesson_minutes=lesson_minutes)
    except IntegrityError as exc:
        if getattr(getattr(exc.__cause__, "diag", None), "constraint_name", "") == "teacher_slots_no_overlap":
            raise ValidationError(_("This time overlaps an existing slot or lesson.")) from None
        raise
    record(actor, "slot_published", slot)
    return slot


@transaction.atomic
def withdraw_slot(actor, slot_id):
    require_teacher(actor)
    lock_people(actor.pk)
    slot = AvailabilitySlot.objects.select_for_update().get(pk=slot_id)
    if slot.teacher_id != actor.pk:
        raise PermissionDenied
    if slot.withdrawn_at:
        return slot
    if slot.bookings.filter(status=BookingStatus.CONFIRMED).exists():
        raise ValidationError(_("This time is booked. Cancel the lesson from its details instead."))
    if slot.starts_at <= timezone.now():
        raise ValidationError(_("Past availability cannot be changed."))
    slot.withdrawn_at = timezone.now()
    slot.save(update_fields=["withdrawn_at"])
    record(actor, "slot_withdrawn", slot)
    return slot


def managed_credits(actor):
    return LessonCredit.objects.filter(order__student__in=eligible_students(actor)).select_related("order__student", "order__teacher", "order__program__subject")


def visible_bookings(actor):
    linked = GuardianLink.objects.filter(guardian=actor).values("student_id") if actor.is_active and actor.groups.filter(name="guardian").exists() else []
    return Booking.objects.filter(Q(student=actor) | Q(teacher=actor) | Q(student_id__in=linked)).select_related("student", "teacher", "credit__order", "slot").distinct()


def available_slots(credit):
    order = credit.order
    contract = current_contracts(order.teacher_id).filter(lesson_minutes=order.lesson_minutes, currency=order.currency).first()
    if contract is None or not User.objects.filter(pk=order.teacher_id, is_active=True, teaching_application__status="approved", teaching_application__subjects=order.program.subject_id, groups__name="teacher").exists():
        return AvailabilitySlot.objects.none()
    occupied = Booking.objects.filter(slot_id=OuterRef("pk"), status=BookingStatus.CONFIRMED)
    people = {order.teacher_id, order.student_id}
    busy = Booking.objects.filter(status=BookingStatus.CONFIRMED).filter(Q(teacher_id__in=people) | Q(student_id__in=people)).filter(starts_at__lt=OuterRef("ends_at"), ends_at__gt=OuterRef("starts_at"))
    query = AvailabilitySlot.objects.filter(teacher_id=credit.order.teacher_id, withdrawn_at__isnull=True,
        lesson_minutes=credit.order.lesson_minutes, starts_at__gte=timezone.now() + timedelta(hours=settings.BOOKING_MIN_NOTICE_HOURS), starts_at__lte=timezone.now() + timedelta(days=settings.BOOKING_HORIZON_DAYS)
        ).annotate(is_booked=Exists(occupied), participants_busy=Exists(busy)).filter(is_booked=False, participants_busy=False)
    if contract.ends_on:
        query = query.filter(starts_at__lt=datetime.combine(contract.ends_on + timedelta(days=1), time.min, tzinfo=ZoneInfo("Asia/Muscat")))
    return query


@transaction.atomic
def book_slot(actor, credit_id, slot_id, token):
    candidate = LessonCredit.objects.select_related("order").get(pk=credit_id)
    order = candidate.order
    if not eligible_students(actor).filter(pk=order.student_id).exists():
        raise PermissionDenied
    lock_people(actor.pk, order.student_id, order.teacher_id)
    if not eligible_students(actor).filter(pk=order.student_id).exists():
        raise PermissionDenied
    existing = Booking.objects.filter(request_token=token).first()
    if existing:
        if existing.booked_by_id != actor.pk or existing.credit_id != credit_id or existing.slot_id != slot_id:
            raise PermissionDenied
        return existing
    # Same ordering is used by cancellation: users -> order -> credit -> slot -> booking.
    order = Order.objects.select_for_update().get(pk=order.pk)
    credit = LessonCredit.objects.select_for_update().get(pk=credit_id)
    slot = AvailabilitySlot.objects.select_for_update().get(pk=slot_id)
    if order.is_demo:
        require_demo()
    if order.status != "paid" or credit.status != "available":
        raise ValidationError(_("Choose an available paid lesson credit."))
    if slot.teacher_id != order.teacher_id or slot.lesson_minutes != order.lesson_minutes or slot.ends_at - slot.starts_at != timedelta(minutes=order.lesson_minutes):
        raise ValidationError(_("This time does not match the purchased lesson."))
    valid_start(slot.starts_at)
    if slot.withdrawn_at or slot.bookings.filter(status=BookingStatus.CONFIRMED).exists():
        raise ValidationError(_("This time has already been booked or withdrawn. Please choose another."))
    contract = agreement_for(order.teacher_id, slot.starts_at, order.lesson_minutes, order.currency)
    if not order.teacher.teaching_application.subjects.filter(pk=order.program.subject_id).exists():
        raise ValidationError(_("This program is not covered by the approved teaching subjects."))
    if order.student_id == order.teacher_id or participants_busy(order.teacher_id, order.student_id, slot.starts_at, slot.ends_at):
        raise ValidationError(_("The learner or teacher already has a lesson at this time."))
    try:
        with transaction.atomic():
            booking = Booking.objects.create(request_token=token, slot=slot, credit=credit, teacher_id=order.teacher_id, student_id=order.student_id, booked_by=actor,
                starts_at=slot.starts_at, ends_at=slot.ends_at, lesson_minutes=order.lesson_minutes, contract=contract, teacher_fee=contract.rate_per_lesson, currency=contract.currency, is_demo=order.is_demo)
    except IntegrityError as exc:
        if getattr(getattr(exc.__cause__, "diag", None), "constraint_name", "") in {"one_active_booking_per_slot", "one_active_booking_per_credit", "teacher_bookings_no_overlap", "student_bookings_no_overlap"}:
            raise ValidationError(_("The lesson or time has just become unavailable. Please refresh and try again.")) from None
        raise
    credit.status = "reserved"
    credit.save(update_fields=["status"])
    CreditEntry.objects.create(credit=credit, action="reserve", operation_key=f"reserve:{booking.pk}")
    BookingEvent.objects.create(booking=booking, actor=actor, action="booked")
    record(actor, "lesson_booked", booking)
    return booking


@transaction.atomic
def cancel_booking(actor, booking_id, reason):
    candidate = Booking.objects.get(pk=booking_id)
    if actor.pk != candidate.teacher_id and not eligible_students(actor).filter(pk=candidate.student_id).exists():
        raise PermissionDenied
    lock_people(actor.pk, candidate.student_id, candidate.teacher_id)
    if not User.objects.filter(pk=actor.pk, is_active=True).exists() or (actor.pk != candidate.teacher_id and not eligible_students(actor).filter(pk=candidate.student_id).exists()):
        raise PermissionDenied
    Order.objects.select_for_update().get(pk=candidate.credit.order_id)
    credit = LessonCredit.objects.select_for_update().get(pk=candidate.credit_id)
    slot = AvailabilitySlot.objects.select_for_update().get(pk=candidate.slot_id)
    booking = Booking.objects.select_for_update().get(pk=booking_id)
    if booking.status != BookingStatus.CONFIRMED:
        return booking
    reason = reason.strip() if isinstance(reason, str) else ""
    if not reason or len(reason) > 1000:
        raise ValidationError(_("Provide a cancellation reason of up to 1000 characters."))
    now = timezone.now()
    if booking.starts_at <= now:
        raise ValidationError(_("This lesson has already started. Its outcome requires review."))
    if actor.pk != booking.teacher_id and now > booking.starts_at - timedelta(hours=settings.BOOKING_EARLY_CANCEL_HOURS):
        if booking.cancellation_requested_at is None:
            booking.cancellation_requested_at = now
            booking.cancellation_requested_by = actor
            booking.cancellation_request_reason = reason
            booking.save(update_fields=["cancellation_requested_at", "cancellation_requested_by", "cancellation_request_reason"])
            BookingEvent.objects.create(booking=booking, actor=actor, action="cancellation_requested", note=reason)
            record(actor, "late_cancellation_requested", booking)
        return booking
    if credit.status != "reserved":
        raise ValidationError(_("The lesson credit needs review before this booking can be changed."))
    booking.status = BookingStatus.CANCELLED_TEACHER if actor.pk == booking.teacher_id else BookingStatus.CANCELLED_EARLY
    booking.cancelled_at = now
    booking.cancelled_by = actor
    booking.cancellation_reason = reason
    booking.save(update_fields=["status", "cancelled_at", "cancelled_by", "cancellation_reason"])
    credit.status = "available"
    credit.save(update_fields=["status"])
    CreditEntry.objects.get_or_create(operation_key=f"release:{booking.pk}", defaults={"credit": credit, "action": "release"})
    if actor.pk == booking.teacher_id:
        slot.withdrawn_at = now
        slot.save(update_fields=["withdrawn_at"])
    BookingEvent.objects.create(booking=booking, actor=actor, action=booking.status, note=reason)
    record(actor, "booking_cancelled", booking, reason=booking.status)
    from classroom.services import schedule_close
    schedule_close(booking.pk, "booking_cancelled")
    return booking
