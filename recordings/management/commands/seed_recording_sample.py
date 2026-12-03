"""An explicitly generated sound fixture, separate from real RTC tests."""
import hashlib
import io
import json
import wave
from datetime import timedelta
from pathlib import Path

import numpy as np
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core.audit import record
from recordings.models import AudioRecording, RecordingConsent
from recordings.services import require_recorder
from scheduling.models import Booking


class Command(BaseCommand):
    help = "Add a clearly marked synthetic two-tone WAV to the current manual-test booking, without recording any device."

    def handle(self, *args, **options):
        require_recorder()
        if settings.PAYMENTS_MODE != "demo" or settings.DATABASES["default"]["HOST"] != "127.0.0.1":
            raise CommandError("Only the localhost demo database is supported.")
        from classroom.management.commands.seed_manual_demo import demo_folder
        path = demo_folder() / "data.json"
        if not path.exists():
            raise CommandError("Run seed_manual_demo first.")
        manifest = json.loads(path.read_text(encoding="utf-8"))
        with transaction.atomic():
            booking = Booking.objects.select_for_update().get(pk=manifest["fixtures"]["classroom_booking_id"], is_demo=True,
                student__email="student-manual@example.test", teacher__email="teacher-manual@example.test")
            item = booking.audio_recordings.filter(is_synthetic=True).first()
            if item is None:
                rate, seconds = 16000, 4
                times = np.arange(rate * seconds) / rate
                tones = np.column_stack([np.sin(2 * np.pi * 440 * times), np.sin(2 * np.pi * 660 * times)])
                # Short fades avoid abrupt speaker clicks. No device is opened.
                envelope = np.ones(len(times))
                envelope[:800] = np.linspace(0, 1, 800); envelope[-800:] = np.linspace(1, 0, 800)
                pcm = (tones * envelope[:, None] * 4000).astype("<i2")
                stream = io.BytesIO()
                with wave.open(stream, "wb") as output:
                    output.setnchannels(2); output.setsampwidth(2); output.setframerate(rate); output.writeframes(pcm.tobytes())
                content = stream.getvalue()
                now = timezone.now()
                item = AudioRecording(booking=booking, status="ready", policy_version="audio-demo-v1", is_synthetic=True,
                    started_at=now - timedelta(seconds=seconds), ended_at=now, expires_at=now + timedelta(days=7), samples=len(times),
                    student_samples=len(times), teacher_samples=len(times), size=len(content), sha256=hashlib.sha256(content).hexdigest(), stop_reason="synthetic_fixture")
                try:
                    item.file.save("generated-two-tones.wav", ContentFile(content), save=False)
                    item.save()
                    for actor in (booking.student, booking.teacher):
                        RecordingConsent.objects.create(recording=item, participant=actor, agreed=True, agreed_at=now, language="en", is_synthetic=True,
                            text_snapshot="SYNTHETIC FIXTURE ONLY. No human consent or microphone recording is represented.")
                    record(None, "recording_demo_prepared", item, synthetic_fixture=True, generated_tones=True)
                except Exception:
                    if item.file.name:
                        item.file.storage.delete(item.file.name)
                    raise
        self.stdout.write("Synthetic audio sample ready; no microphone was used.")
        self.stdout.write("Audio files: http://127.0.0.1:8765" + reverse("recording_history", args=[booking.pk]))
