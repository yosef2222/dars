import io
import json
import tempfile
import uuid
import wave
from asgiref.sync import async_to_sync
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

import jwt
import numpy as np
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.core.files.base import ContentFile
from django.db import close_old_connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from pathlib import Path

from accounts.models import GuardianLink
from classroom.models import Classroom
from classroom.tests import ClassroomFixtures, LOCAL
from scheduling.models import Booking
from .capture import PcmMixer, load_job
from .models import AudioRecording, RecordingConsent
from .services import claim_next, decide, finish, gate, prepare_file, status_for, sweep


class RecordingFixtures(ClassroomFixtures):
    def stream_body(self, response):
        async def collect():
            return b"".join([block async for block in response.streaming_content])
        return async_to_sync(collect)()
    def setup_recording(self):
        self.setup_classroom()
        Classroom.objects.create(booking=self.booking, room_name="dars-" + self.booking.pk.hex, status="ready")

    def queued(self):
        item = decide(self.student, self.booking.pk, "agree")
        decide(self.teacher, self.booking.pk, "agree", item.pk)
        item.refresh_from_db()
        return item

    def ready_file(self):
        item = self.queued()
        item_id, lease = claim_next()
        self.assertTrue(gate(item_id, lease, start=True))
        self.assertTrue(prepare_file(item_id, lease))
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as output:
            output.setnchannels(2); output.setsampwidth(2); output.setframerate(16000)
            output.writeframes(b"\x00\x00\x00\x00" * 1600)
        item.file.save("test-audio.wav", ContentFile(buffer.getvalue()), save=False)
        finish(item_id, lease, filename=item.file.name, digest="0" * 64, size=len(buffer.getvalue()), samples=1600, received=(1600, 1600))
        item.refresh_from_db()
        return item, buffer.getvalue()


@override_settings(**LOCAL, RECORDING_MODE="local-sdk")
class RecordingTests(RecordingFixtures, TestCase):
    def setUp(self):
        self.setup_recording()

    def test_one_consent_creates_no_job_or_file(self):
        item = decide(self.student, self.booking.pk, "agree")
        self.assertEqual(item.status, "awaiting")
        self.assertEqual(item.consents.count(), 1)
        self.assertIsNone(claim_next())
        self.assertFalse(item.file)
        consent = item.consents.get()
        self.assertTrue(any(digit in consent.text_snapshot for digit in ("7", "٧")))
        self.assertTrue(consent.agreed_at)

    def test_two_consents_queue_once_and_never_restart_after_stop(self):
        item = self.queued()
        self.assertEqual(item.status, "queued")
        decide(self.student, self.booking.pk, "agree", item.pk)
        self.assertEqual(AudioRecording.objects.count(), 1)
        decide(self.teacher, self.booking.pk, "stop", item.pk)
        self.assertIsNone(claim_next())
        new = decide(self.student, self.booking.pk, "agree")
        self.assertNotEqual(new.pk, item.pk)
        self.assertEqual(new.status, "awaiting")
        self.assertEqual(new.consents.count(), 1)

    def test_stale_consent_cannot_authorize_a_new_attempt(self):
        old = self.queued()
        decide(self.student, self.booking.pk, "withdraw", old.pk)
        current = decide(self.student, self.booking.pk, "agree")
        with self.assertRaises(ValidationError):
            decide(self.teacher, self.booking.pk, "agree", old.pk)
        self.assertEqual(current.consents.count(), 1)

    def test_unsupported_mode_and_production_fail_closed(self):
        for options in ({"RECORDING_MODE": "disabled"}, {"DEBUG": False}):
            with override_settings(**options):
                with self.assertRaises(ValidationError):
                    decide(self.student, self.booking.pk, "agree")
        self.assertFalse(AudioRecording.objects.exists())

    def test_parent_admin_outsider_cannot_consent_or_read_status(self):
        parent = self.make_user("audio-parent@example.test", "guardian")
        GuardianLink.objects.create(guardian=parent, student=self.student)
        outsider = self.make_user("audio-outsider@example.test", "student")
        for actor in (parent, outsider, self.reviewer):
            with self.assertRaises(PermissionDenied):
                decide(actor, self.booking.pk, "agree")
            with self.assertRaises(PermissionDenied):
                status_for(actor, self.booking.pk)

    def test_unavailable_lesson_and_room_cannot_queue(self):
        Classroom.objects.update(status="pending")
        with self.assertRaises(ValidationError):
            decide(self.student, self.booking.pk, "agree")
        Classroom.objects.update(status="ready")
        Booking.objects.filter(pk=self.booking.pk).update(status="cancelled_by_teacher")
        with self.assertRaises(ValidationError):
            decide(self.student, self.booking.pk, "agree")

    def test_claim_is_unique_and_recorder_token_is_subscribe_only(self):
        item = self.queued()
        item_id, lease = claim_next()
        self.assertEqual(item_id, item.pk)
        self.assertIsNone(claim_next())
        identities, token = load_job(item_id, lease)
        decoded = jwt.decode(token, settings.LIVEKIT_API_SECRET, algorithms=["HS256"])
        self.assertEqual(len(identities), 2)
        self.assertEqual(decoded["kind"], "egress")
        self.assertEqual(decoded["video"]["room"], Classroom.objects.get().room_name)
        self.assertFalse(decoded["video"]["canPublish"])
        self.assertFalse(decoded["video"]["canPublishData"])
        self.assertFalse(decoded["video"]["roomAdmin"])
        self.assertTrue(decoded["video"]["canSubscribe"])
        self.assertTrue(decoded["video"]["hidden"])

    def test_withdrawal_prevents_any_later_pcm_write(self):
        item = self.queued()
        item_id, lease = claim_next()
        self.assertTrue(gate(item_id, lease, start=True))
        writes = []
        self.assertTrue(gate(item_id, lease, write=lambda: writes.append("before")))
        decide(self.student, self.booking.pk, "withdraw", item_id)
        self.assertFalse(gate(item_id, lease, write=lambda: writes.append("after")))
        self.assertEqual(writes, ["before"])
        consent = item.consents.get(participant=self.student)
        self.assertFalse(consent.agreed)
        self.assertTrue(consent.withdrawn_at)

    def test_time_window_checks_apply_to_each_audio_block(self):
        item = self.queued()
        item_id, lease = claim_next()
        self.assertTrue(gate(item_id, lease, start=True))
        writes = []
        with patch("classroom.services.timezone.now", return_value=self.booking.ends_at + timedelta(minutes=15)):
            self.assertFalse(gate(item_id, lease, write=lambda: writes.append(1)))
        self.assertEqual(writes, [])

    def test_stale_worker_is_fenced_and_cannot_publish_file(self):
        item = self.queued()
        item_id, lease = claim_next()
        AudioRecording.objects.filter(pk=item_id).update(heartbeat_at=timezone.now() - timedelta(seconds=20))
        sweep()
        self.assertFalse(gate(item_id, lease, start=True))
        self.assertFalse(finish(item_id, lease, filename="untrusted.wav"))
        item.refresh_from_db()
        self.assertEqual(item.status, "failed")
        self.assertEqual(item.error_code, "worker_interrupted")
        self.assertFalse(item.file)

    def test_old_queue_cannot_surprise_start(self):
        item = self.queued()
        AudioRecording.objects.filter(pk=item.pk).update(queued_at=timezone.now() - timedelta(minutes=3))
        self.assertIsNone(claim_next())
        item.refresh_from_db()
        self.assertEqual(item.error_code, "queue_expired")

    def test_ready_file_retention_and_cleanup(self):
        item, _ = self.ready_file()
        storage, name = item.file.storage, item.file.name
        self.assertTrue(storage.exists(name))
        AudioRecording.objects.filter(pk=item.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.client.force_login(self.student)
        url = reverse("recording_audio", args=[self.booking.pk, item.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        with patch.object(storage, "delete", side_effect=PermissionError("File temporarily locked")):
            sweep()
        item.refresh_from_db()
        self.assertEqual(item.status, "ready")
        self.assertTrue(storage.exists(name))
        sweep()
        item.refresh_from_db()
        self.assertEqual(item.status, "expired")
        self.assertFalse(storage.exists(name))

    def test_protected_playback_ranges_head_and_download(self):
        item, content = self.ready_file()
        self.client.force_login(self.student)
        url = reverse("recording_audio", args=[self.booking.pk, item.pk])
        response = self.client.get(url, HTTP_RANGE="bytes=0-43")
        self.assertEqual(response.status_code, 206)
        self.assertEqual(self.stream_body(response), content[:44])
        self.assertEqual(response["Content-Range"], f"bytes 0-43/{len(content)}")
        response = self.client.get(url, HTTP_RANGE="bytes=-8")
        self.assertEqual(self.stream_body(response), content[-8:])
        response = self.client.head(url)
        self.assertEqual(response["Content-Length"], str(len(content)))
        for invalid in ("bytes=-0", "bytes=999999-", "bytes=4-2", "bytes=0-1,5-6", "bytes=" + "9" * 1000 + "-"):
            self.assertEqual(self.client.get(url, HTTP_RANGE=invalid).status_code, 416)
        response = self.client.get(url + "?download=1")
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertEqual(self.stream_body(response), content)
        self.assertIn("no-store", response["Cache-Control"])

    def test_files_are_readable_after_lesson_but_never_by_parent_or_other_booking(self):
        item, _ = self.ready_file()
        url = reverse("recording_audio", args=[self.booking.pk, item.pk])
        self.client.force_login(self.teacher)
        with patch("classroom.services.timezone.now", return_value=self.booking.ends_at + timedelta(hours=1)):
            self.assertEqual(self.client.get(reverse("recording_history", args=[self.booking.pk])).status_code, 200)
        self.client.force_login(self.reviewer)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(reverse("recording_audio", args=[uuid.uuid4(), item.pk])).status_code, 404)

    def test_csrf_checkbox_and_post_required_for_consent(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.student)
        url = reverse("recording_action", args=[self.booking.pk])
        self.assertEqual(client.get(url).status_code, 405)
        self.assertEqual(client.post(url, {"action": "agree", "agree": "yes"}).status_code, 403)
        client.get(reverse("classroom", args=[self.booking.pk]))
        csrf = client.cookies["csrftoken"].value
        self.assertEqual(client.post(url, {"action": "agree", "csrfmiddlewaretoken": csrf}).status_code, 409)
        self.assertFalse(AudioRecording.objects.exists())
        response = client.post(url, {"action": "agree", "agree": "yes", "csrfmiddlewaretoken": csrf})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["current"]["status"], "awaiting")

    def test_request_count_limit(self):
        AudioRecording.objects.bulk_create([AudioRecording(booking=self.booking, status="cancelled") for _ in range(20)])
        with self.assertRaises(ValidationError):
            decide(self.student, self.booking.pk, "agree")

    def test_abandoned_waiting_consent_closes_when_lesson_is_cancelled(self):
        item = decide(self.student, self.booking.pk, "agree")
        Booking.objects.filter(pk=self.booking.pk).update(status="cancelled_by_teacher")
        sweep()
        item.refresh_from_db()
        self.assertEqual(item.status, "cancelled")
        self.assertFalse(item.file)

    def test_pcm_stereo_silence_bounds_and_consumed_counts(self):
        mixer = PcmMixer()
        mixer.feed(0, np.array([100, 200, 300], dtype=np.int16))
        mixer.feed(1, np.array([-100, -200], dtype=np.int16))
        output = np.frombuffer(mixer.read(4), dtype="<i2").reshape(-1, 2)
        np.testing.assert_array_equal(output, [[100, -100], [200, -200], [300, 0], [0, 0]])
        self.assertEqual(mixer.received, [3, 2])
        mixer.feed(0, np.ones(64000, dtype=np.int16))
        self.assertEqual(len(mixer.buffers[0]), 64000)

    def test_sample_seed_is_marked_synthetic_and_repeatable(self):
        self.student.email = "student-manual@example.test"; self.student.save(update_fields=["email"])
        self.teacher.email = "teacher-manual@example.test"; self.teacher.save(update_fields=["email"])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "data.json").write_text(json.dumps({"fixtures": {"classroom_booking_id": str(self.booking.pk)}}), encoding="utf-8")
            with patch("classroom.management.commands.seed_manual_demo.demo_folder", return_value=path):
                call_command("seed_recording_sample", stdout=io.StringIO())
                call_command("seed_recording_sample", stdout=io.StringIO())
        self.assertEqual(AudioRecording.objects.count(), 1)
        item = AudioRecording.objects.get()
        self.assertTrue(item.is_synthetic)
        self.assertEqual(item.status, "ready")
        self.assertEqual(item.consents.filter(is_synthetic=True).count(), 2)


@override_settings(**LOCAL, RECORDING_MODE="local-sdk")
class RecordingConcurrencyTests(RecordingFixtures, TransactionTestCase):
    serialized_rollback = True

    def setUp(self):
        self.setup_recording()

    def together(self, first, second):
        barrier = Barrier(2)
        def run(function):
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                return function()
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(run, fn) for fn in (first, second)]
            return [future.result(timeout=15) for future in futures]

    def test_simultaneous_consents_create_one_queued_attempt(self):
        self.together(lambda: decide(self.student, self.booking.pk, "agree"), lambda: decide(self.teacher, self.booking.pk, "agree"))
        self.assertEqual(AudioRecording.objects.count(), 1)
        self.assertEqual(AudioRecording.objects.get().status, "queued")
        self.assertEqual(RecordingConsent.objects.count(), 2)

    def test_two_workers_claim_once(self):
        self.queued()
        results = self.together(claim_next, claim_next)
        self.assertEqual(sum(result is not None for result in results), 1)
