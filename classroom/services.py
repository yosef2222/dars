from datetime import timedelta

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from accounts.models import User
from core.audit import record
from scheduling.models import Booking
from . import provider
from .models import AccessEvent, Classroom


def participant_booking(actor, booking_id, lock=False):
    query = Booking.objects.select_for_update(of=("self",)) if lock else Booking.objects
    booking = query.select_related("student", "teacher", "credit__order", "contract").get(pk=booking_id)
    if not actor.is_authenticated or not User.objects.filter(pk=actor.pk, is_active=True).exists() or actor.pk not in {booking.student_id, booking.teacher_id}:
        raise PermissionDenied
    return booking


def access_problem(booking, now=None):
    now = now or timezone.now()
    if booking.status != "confirmed" or booking.credit.status != "reserved" or booking.credit.order.status != "paid":
        return _("This booking is no longer available for classroom entry.")
    if not booking.student.is_active or not booking.teacher.is_active:
        return _("A participant account is unavailable. Please contact support.")
    if booking.contract.status != "active":
        return _("The teaching agreement is no longer active. Classroom entry is unavailable.")
    if booking.is_demo and (not settings.DEBUG or settings.PAYMENTS_MODE != "demo"):
        return _("Test bookings cannot be used in this environment.")
    if now < booking.starts_at - timedelta(minutes=settings.CLASSROOM_EARLY_MINUTES):
        return _("Classroom entry opens 10 minutes before the lesson.")
    if now >= booking.ends_at + timedelta(minutes=settings.CLASSROOM_LATE_MINUTES):
        return _("The classroom entry window has ended.")
    return None


def entry_window(booking):
    return booking.starts_at - timedelta(minutes=settings.CLASSROOM_EARLY_MINUTES), booking.ends_at + timedelta(minutes=settings.CLASSROOM_LATE_MINUTES)


def schedule_close(booking_id, reason):
    # Called inside the cancellation transaction; the worker performs remote I/O later.
    Classroom.objects.filter(booking_id=booking_id).exclude(status="closed").update(status="closing", close_reason=reason)


def issue_access(actor, booking_id):
    provider.require_configuration()
    with transaction.atomic():
        booking = participant_booking(actor, booking_id, lock=True)
        problem = access_problem(booking)
        if problem:
            raise ValidationError(problem)
        room, _created = Classroom.objects.get_or_create(booking=booking, defaults={"room_name": "dars-" + booking.pk.hex})
        if room.status in {"closing", "closed"}:
            raise ValidationError(_("This classroom is closed."))
        room_id, room_name = room.pk, room.room_name
    # The media server does not share the PostgreSQL transaction. A repeated name
    # is intentional; LiveKit returns the existing room rather than a second room.
    try:
        sid = provider.create_room(room_name)
    except Exception as exc:
        Classroom.objects.filter(pk=room_id).update(last_error=type(exc).__name__[:80])
        raise ValidationError(_("The video server is temporarily unavailable. Please try again.")) from None
    with transaction.atomic():
        booking = participant_booking(actor, booking_id, lock=True)
        room = Classroom.objects.select_for_update().get(pk=room_id)
        problem = access_problem(booking)
        if problem or room.status in {"closing", "closed"}:
            # Also covers deletion racing with a delayed create_room response.
            room.status = "closing"
            room.close_reason = "access_changed"
            room.save(update_fields=["status", "close_reason"])
            denied = problem or _("This classroom is closed.")
        else:
            room.status, room.provider_sid = "ready", sid
            room.prepared_at, room.last_error = timezone.now(), ""
            room.save(update_fields=["status", "provider_sid", "prepared_at", "last_error"])
            role = "teacher" if actor.pk == booking.teacher_id else "student"
            seconds = min(settings.CLASSROOM_TOKEN_SECONDS, max(1, int((entry_window(booking)[1] - timezone.now()).total_seconds())))
            token = provider.create_token(room_name, provider.identity_for(booking.pk, actor.pk), role, seconds)
            AccessEvent.objects.create(classroom=room, actor=actor)
            record(actor, "classroom_access_issued", room)
            denied = None
    if denied:
        raise ValidationError(denied)
    return {"url": settings.LIVEKIT_URL, "token": token, "room": room_name, "expires_in": seconds, "closes_at": entry_window(booking)[1].isoformat()}


def reconcile_classrooms():
    """Bounded, retryable cleanup. Run continuously even when no pages are open."""
    provider.require_configuration()
    now = timezone.now()
    expired = now - timedelta(minutes=settings.CLASSROOM_LATE_MINUTES)
    query = Classroom.objects.exclude(status="closed").filter(Q(status="closing") | ~Q(booking__status="confirmed") | Q(booking__ends_at__lte=expired) |
        Q(booking__teacher__is_active=False) | Q(booking__student__is_active=False) | ~Q(booking__contract__status="active") | ~Q(booking__credit__status="reserved") | ~Q(booking__credit__order__status="paid"))
    closed = failed = 0
    for room_id in list(query.values_list("pk", flat=True)[:100]):
        with transaction.atomic():
            room = Classroom.objects.select_for_update().get(pk=room_id)
            if room.status == "closed":
                continue
            room.status = "closing"
            room.close_reason = room.close_reason or "window_or_access_ended"
            room.close_attempts = F("close_attempts") + 1
            room.save(update_fields=["status", "close_reason", "close_attempts"])
            name = room.room_name
        try:
            provider.delete_room(name)
        except Exception as exc:
            Classroom.objects.filter(pk=room_id).update(last_error=type(exc).__name__[:80])
            failed += 1
        else:
            Classroom.objects.filter(pk=room_id).update(status="closed", closed_at=timezone.now(), last_error="")
            closed += 1
    return {"closed": closed, "failed": failed}
