import hashlib
import uuid
from datetime import datetime, timedelta, timezone as dt_timezone

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from livekit import api

from classroom.models import Classroom
from classroom.provider import identity_for, require_configuration
from .models import PresenceEvent


def verified_event(body, authorization):
    require_configuration()
    receiver = api.WebhookReceiver(api.TokenVerifier(settings.LIVEKIT_API_KEY, settings.LIVEKIT_API_SECRET))
    return receiver.receive(body.decode("utf-8"), authorization)


@transaction.atomic
def receive(body, authorization):
    event = verified_event(body, authorization)
    if event.event not in {"participant_joined", "participant_left"}:
        return False
    if not event.id or len(event.id) > 128:
        raise ValidationError("Invalid webhook identifier")
    # IDs are opaque provider values: native releases can use EV_... instead of UUID.
    event_id = uuid.uuid5(uuid.NAMESPACE_URL, "livekit-webhook:" + event.id)
    digest = hashlib.sha256(body).hexdigest()
    old = PresenceEvent.objects.filter(pk=event_id).first()
    if old:
        if old.digest != digest:
            raise ValidationError("Conflicting webhook identifier")
        return False
    room = Classroom.objects.select_related("booking").filter(room_name=event.room.name).first()
    if not room or not event.room.sid or not event.participant.sid:
        return False
    booking = room.booking
    participant = next((uid for uid in (booking.student_id, booking.teacher_id) if event.participant.identity == identity_for(booking.pk, uid)), None)
    if participant is None or event.participant.permission.hidden or event.participant.kind != 0:
        return False
    occurred = datetime.fromtimestamp(event.created_at, dt_timezone.utc)
    if occurred < booking.starts_at - timedelta(minutes=settings.CLASSROOM_EARLY_MINUTES) or occurred > booking.ends_at + timedelta(days=1) or occurred > timezone.now() + timedelta(minutes=2):
        return False
    # Lock only the classroom: retries of one event cannot race. No financial writes.
    Classroom.objects.select_for_update().get(pk=room.pk)
    existing, created = PresenceEvent.objects.get_or_create(pk=event_id, defaults={"booking": booking, "participant_id": participant,
        "kind": event.event, "room_sid": event.room.sid, "participant_sid": event.participant.sid,
        "occurred_at": occurred, "digest": digest})
    if existing.digest != digest:
        raise ValidationError("Conflicting webhook identifier")
    return created
