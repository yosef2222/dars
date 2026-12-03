import uuid
from datetime import timedelta
from pathlib import Path
import time

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone, translation
from django.utils.translation import gettext as _, gettext_noop

from classroom.models import Classroom
from classroom.provider import require_configuration
from classroom.services import access_problem, participant_booking
from core.audit import record
from core.recording_config import validate_recording
from scheduling.services import lock_people
from .models import AudioRecording, OPEN_STATES, RecordingConsent


POLICY_TEXT = gettext_noop("I agree to record the microphones of both participants for reviewing this lesson. Only the learner and teacher can play or download the file. It is available for 7 days. Either participant can stop recording; this keeps the audio already recorded. Joining the lesson without recording is allowed.")


def require_recorder():
    require_configuration()
    try:
        validate_recording(settings.RECORDING_MODE, settings.CLASSROOM_MODE, settings.DEBUG)
    except ValueError:
        raise ValidationError(_("Audio recording is not configured.")) from None


def prune_workfiles():
    """Bounded cleanup of old orphan PCM after a crash, never an active lease.

    Only the recorder's exact UUID-UUID.wav names in its own configured folder
    are eligible. Recent files and symlinks are left alone. No database change
    or recursive directory traversal occurs here.
    """
    folder = Path(settings.RECORDING_WORK_ROOT)
    if not folder.is_dir() or folder.is_symlink():
        return 0
    removed, examined = 0, 0
    cutoff = time.time() - 600
    for path in folder.iterdir():
        name = path.name
        if len(name) != 77 or name[36] != "-" or not name.endswith(".wav"):
            continue
        try:
            recording_id, lease = uuid.UUID(name[:36]), uuid.UUID(name[37:-4])
        except ValueError:
            continue
        examined += 1
        try:
            if not path.is_symlink() and path.is_file() and path.stat().st_mtime < cutoff:
                if not AudioRecording.objects.filter(pk=recording_id, lease=lease, status__in=OPEN_STATES).exists():
                    path.unlink()
                    removed += 1
        except OSError:
            pass  # Retry next sweep; unavailable storage must not stop jobs.
        if examined >= 100:
            break
    return removed


def capture_problem(booking):
    problem = access_problem(booking)
    if problem or not Classroom.objects.filter(booking=booking, status="ready").exists():
        return "lesson_unavailable"
    return ""


def both_agreed(item):
    return set(item.consents.filter(agreed=True).values_list("participant_id", flat=True)) == {item.booking.student_id, item.booking.teacher_id}


def state_label(status):
    return {"awaiting": _("Waiting for both consents"), "queued": _("Waiting for the recording worker"), "connecting": _("Connecting the audio recorder"),
        "recording": _("Audio recording is on"), "stopping": _("Stopping audio recording"), "processing": _("Preparing the audio file"),
        "ready": _("Audio file ready"), "failed": _("Recording failed"), "cancelled": _("Recording cancelled"), "expired": _("Audio file expired")}[status]


def history_for(actor, booking_id):
    booking = participant_booking(actor, booking_id)
    if booking.is_demo and (not settings.DEBUG or settings.PAYMENTS_MODE != "demo"):
        raise PermissionDenied
    return booking, booking.audio_recordings.prefetch_related("consents")


def status_for(actor, booking_id):
    booking, items = history_for(actor, booking_id)
    item = items.first()
    try:
        require_recorder()
        allowed = not capture_problem(booking)
    except ValidationError:
        allowed = False
    mine = item.consents.filter(participant=actor, agreed=True).exists() if item else False
    current = None if item is None else {"id": str(item.pk), "status": item.status, "label": str(state_label(item.status)), "mine": mine,
        "other": item.consents.filter(agreed=True).exclude(participant=actor).exists(), "error": item.error_code}
    return {"current": current, "canAgree": bool(allowed and (not item or item.status not in OPEN_STATES or (item.status == "awaiting" and not mine))),
        "canStop": bool(item and item.status in OPEN_STATES), "allowed": bool(allowed)}


@transaction.atomic
def decide(actor, booking_id, action, expected_id=None):
    candidate = participant_booking(actor, booking_id)
    # Cancellation locks people before bookings. Follow that order before any
    # consent/audit insert takes a foreign-key lock on a participant account.
    lock_people(candidate.student_id, candidate.teacher_id)
    booking = participant_booking(actor, booking_id, lock=True)
    item = AudioRecording.objects.select_for_update().filter(booking=booking, status__in=OPEN_STATES).first()
    if expected_id and (item is None or str(item.pk) != str(expected_id)):
        raise ValidationError(_("The recording request changed. Refresh its status and try again."))
    if action == "agree":
        require_recorder()
        if capture_problem(booking):
            raise ValidationError(_("Join an available classroom before agreeing to recording."))
        if item is None:
            if booking.audio_recordings.count() >= 20:
                raise ValidationError(_("This lesson has reached its recording request limit."))
            item = AudioRecording.objects.create(booking=booking)
        if item.status != "awaiting":
            # A duplicate consent cannot start a second job.
            if item.consents.filter(participant=actor, agreed=True).exists():
                return item
            raise ValidationError(_("The recording request changed. Refresh its status and try again."))
        consent, created = RecordingConsent.objects.get_or_create(recording=item, participant=actor, defaults={"language": translation.get_language() or "en", "text_snapshot": _(POLICY_TEXT)})
        if not consent.agreed:
            consent.agreed, consent.agreed_at = True, timezone.now()
            consent.save(update_fields=["agreed", "agreed_at"])
            record(actor, "recording_consent_given", item, policy=item.policy_version)
        if both_agreed(item):
            item.status, item.queued_at = "queued", timezone.now()
            item.save(update_fields=["status", "queued_at"])
        return item
    if action not in {"withdraw", "stop"}:
        raise ValidationError(_("Choose a valid recording action."))
    if item is None:
        return None
    if action == "withdraw":
        RecordingConsent.objects.filter(recording=item, participant=actor).update(agreed=False, withdrawn_at=timezone.now())
    item.stop_reason = "consent_withdrawn" if action == "withdraw" else "manual_stop"
    item.status = "cancelled" if item.status in {"awaiting", "queued"} else "stopping"
    if item.status == "cancelled":
        item.ended_at = timezone.now()
    item.save(update_fields=["status", "stop_reason", "ended_at"])
    record(actor, "recording_stop_requested", item, reason=item.stop_reason)
    return item


def locked_item(recording_id):
    candidate = AudioRecording.objects.only("booking_id").get(pk=recording_id)
    from scheduling.models import Booking
    booking = Booking.objects.select_for_update(of=("self",)).select_related("student", "teacher", "credit__order", "contract").get(pk=candidate.booking_id)
    item = AudioRecording.objects.select_for_update().get(pk=recording_id)
    item.booking = booking
    return item


@transaction.atomic
def claim_next():
    require_recorder()
    for recording_id in list(AudioRecording.objects.filter(status="queued").order_by("queued_at").values_list("pk", flat=True)[:20]):
        item = locked_item(recording_id)
        if item.status != "queued":
            continue
        problem = capture_problem(item.booking)
        if problem or not both_agreed(item) or item.queued_at < timezone.now() - timedelta(minutes=2):
            item.status, item.error_code, item.ended_at = "failed", problem or "queue_expired", timezone.now()
            item.save(update_fields=["status", "error_code", "ended_at"])
            continue
        item.status, item.lease, item.heartbeat_at = "connecting", uuid.uuid4(), timezone.now()
        item.save(update_fields=["status", "lease", "heartbeat_at"])
        return item.pk, item.lease
    return None


@transaction.atomic
def gate(recording_id, lease, start=False, write=None):
    """The same lock serializes consent withdrawal and each permanent PCM write."""
    require_recorder()
    item = locked_item(recording_id)
    if item.lease != lease or item.status not in {"connecting", "recording"}:
        return False
    reason = capture_problem(item.booking) or ("consent_withdrawn" if not both_agreed(item) else "")
    if reason:
        item.status, item.stop_reason = "stopping", reason
        item.save(update_fields=["status", "stop_reason"])
        return False
    if start:
        item.status, item.started_at = "recording", timezone.now()
    if write:
        if item.status != "recording":
            return False
        write()
    item.heartbeat_at = timezone.now()
    item.save(update_fields=["status", "started_at", "heartbeat_at"])
    return True


@transaction.atomic
def request_worker_stop(recording_id, lease, reason):
    item = locked_item(recording_id)
    if item.lease == lease and item.status in {"connecting", "recording"}:
        item.status, item.stop_reason = "stopping", reason
        item.save(update_fields=["status", "stop_reason"])


@transaction.atomic
def prepare_file(recording_id, lease):
    item = locked_item(recording_id)
    if item.lease != lease or item.status not in {"connecting", "recording", "stopping"}:
        return False
    item.status, item.ended_at, item.heartbeat_at = "processing", timezone.now(), timezone.now()
    item.save(update_fields=["status", "ended_at", "heartbeat_at"])
    return True


@transaction.atomic
def finish(recording_id, lease, *, error="", filename="", digest="", size=0, samples=0, received=(0, 0)):
    item = locked_item(recording_id)
    if item.lease != lease or item.status not in {"connecting", "recording", "stopping", "processing"}:
        return False
    item.status, item.error_code, item.ended_at = ("failed" if error else "ready"), error, timezone.now()
    item.file.name, item.sha256, item.size, item.samples = filename, digest, size, samples
    item.student_samples, item.teacher_samples = received
    if not error:
        item.expires_at = timezone.now() + timedelta(days=7)
    item.save()
    record(None, "recording_failed" if error else "recording_ready", item, error=error, bytes=size)
    return True


def sweep():
    ended = timezone.now() - timedelta(minutes=settings.CLASSROOM_LATE_MINUTES)
    abandoned = AudioRecording.objects.filter(status__in=["awaiting", "queued"]).filter(
        Q(booking__ends_at__lte=ended) | ~Q(booking__status="confirmed") | Q(booking__student__is_active=False) | Q(booking__teacher__is_active=False)
        | ~Q(booking__contract__status="active") | Q(status="queued", queued_at__lt=timezone.now() - timedelta(minutes=2)))
    for recording_id in list(abandoned.values_list("pk", flat=True)[:100]):
        with transaction.atomic():
            item = locked_item(recording_id)
            if item.status not in {"awaiting", "queued"}:
                continue
            reason = capture_problem(item.booking) or ("queue_expired" if item.queued_at and item.queued_at < timezone.now() - timedelta(minutes=2) else "")
            if reason:
                item.status, item.stop_reason, item.ended_at = "cancelled", reason, timezone.now()
                item.save(update_fields=["status", "stop_reason", "ended_at"])
    cutoff = timezone.now() - timedelta(seconds=15)
    ids = AudioRecording.objects.filter(status__in=["connecting", "recording", "stopping", "processing"], heartbeat_at__lt=cutoff).values_list("pk", flat=True)
    for recording_id in list(ids[:100]):
        with transaction.atomic():
            item = locked_item(recording_id)
            if item.status in {"connecting", "recording", "stopping", "processing"} and item.heartbeat_at < cutoff:
                item.status, item.error_code, item.ended_at = "failed", "worker_interrupted", timezone.now()
                item.save(update_fields=["status", "error_code", "ended_at"])
                record(None, "recording_failed", item, error="worker_interrupted")
    for recording_id in list(AudioRecording.objects.filter(status="ready", expires_at__lte=timezone.now()).values_list("pk", flat=True)[:100]):
        with transaction.atomic():
            item = locked_item(recording_id)
            if item.status == "ready" and item.expires_at <= timezone.now():
                # A failed storage deletion leaves the item retryable; playback
                # already rejects expiry independently of this cleanup worker.
                try:
                    item.file.delete(save=False)
                except OSError:
                    # An open Windows file can be temporarily locked. Other
                    # jobs must still run; retry deletion on a later sweep.
                    continue
                item.status = "expired"
                item.save(update_fields=["file", "status"])
                record(None, "recording_expired", item)
