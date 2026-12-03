import uuid

from django.conf import settings
from django.db import models

from core.storage import private_path, private_storage


OPEN_STATES = ("awaiting", "queued", "connecting", "recording", "stopping", "processing")


class AudioRecording(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    booking = models.ForeignKey("scheduling.Booking", on_delete=models.PROTECT, related_name="audio_recordings")
    status = models.CharField(max_length=16, default="awaiting", choices=[(x, x) for x in (*OPEN_STATES, "ready", "failed", "cancelled", "expired")])
    policy_version = models.CharField(max_length=20, default="audio-v1")
    is_synthetic = models.BooleanField(default=False, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    queued_at = models.DateTimeField(null=True)
    started_at = models.DateTimeField(null=True)
    ended_at = models.DateTimeField(null=True)
    heartbeat_at = models.DateTimeField(null=True)
    lease = models.UUIDField(null=True, editable=False)
    stop_reason = models.CharField(max_length=40, blank=True)
    error_code = models.CharField(max_length=40, blank=True)
    file = models.FileField(storage=private_storage, upload_to=private_path, blank=True)
    sha256 = models.CharField(max_length=64, blank=True)
    size = models.PositiveBigIntegerField(default=0)
    samples = models.PositiveBigIntegerField(default=0)
    student_samples = models.PositiveBigIntegerField(default=0)
    teacher_samples = models.PositiveBigIntegerField(default=0)
    expires_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["booking"], condition=models.Q(status__in=OPEN_STATES), name="one_open_audio_recording")]


class RecordingConsent(models.Model):
    recording = models.ForeignKey(AudioRecording, on_delete=models.PROTECT, related_name="consents")
    participant = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    agreed = models.BooleanField(default=False)
    agreed_at = models.DateTimeField(null=True)
    withdrawn_at = models.DateTimeField(null=True)
    language = models.CharField(max_length=2)
    text_snapshot = models.TextField()
    is_synthetic = models.BooleanField(default=False, editable=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["recording", "participant"], name="recording_participant_consent")]
