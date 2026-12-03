from django.core.exceptions import PermissionDenied, ValidationError
from django.test import SimpleTestCase, TestCase, override_settings

from classroom.test_remote import REMOTE
from classroom.tests import LOCAL
from core.recording_config import validate_recording
from payments.models import Order
from scheduling.models import Booking
from .services import claim_next, decide, gate, prune_workfiles, status_for
from .tests import RecordingFixtures


class RecordingModeTests(SimpleTestCase):
    def test_only_matching_modes_are_allowed(self):
        for mode in ("disabled", "local-sdk", "remote-sdk", "unknown"):
            for classroom in ("disabled", "local", "remote"):
                for debug in (True, False):
                    with self.subTest(mode=mode, classroom=classroom, debug=debug):
                        if (mode, classroom, debug) in {("local-sdk", "local", True), ("remote-sdk", "remote", False)}:
                            validate_recording(mode, classroom, debug)
                        else:
                            with self.assertRaises(ValueError):
                                validate_recording(mode, classroom, debug)

    @override_settings(RECORDING_MODE="disabled", CLASSROOM_MODE="disabled", DEBUG=False)
    def test_cleanup_worker_runs_with_adapters_off_and_never_claims_capture(self):
        import io
        from pathlib import Path
        import tempfile
        from unittest.mock import patch
        from django.core.management import call_command
        with tempfile.TemporaryDirectory() as temporary:
            stop = Path(temporary) / "stop"
            with override_settings(RECORDING_STOP_FILE=stop), \
                    patch("recordings.management.commands.run_recording_worker.sweep", side_effect=stop.touch) as sweep, \
                    patch("recordings.management.commands.run_recording_worker.prune_workfiles") as prune, \
                    patch("recordings.management.commands.run_recording_worker.claim_next") as claim, \
                    patch("recordings.management.commands.run_recording_worker.require_recorder") as require:
                call_command("run_recording_worker", "--cleanup-only", stdout=io.StringIO())
                sweep.assert_called_once()
                prune.assert_called_once()
                claim.assert_not_called()
                require.assert_not_called()


@override_settings(**LOCAL, RECORDING_MODE="local-sdk")
class RemoteRecordingTests(RecordingFixtures, TestCase):
    def setUp(self):
        self.setup_recording()
        remote = override_settings(**{**REMOTE, "RECORDING_MODE": "remote-sdk"})
        remote.enable()
        self.addCleanup(remote.disable)
        # These are new records in Django's disposable test database only.
        Order.objects.filter(pk=self.booking.credit.order_id).update(is_demo=False)
        Booking.objects.filter(pk=self.booking.pk).update(is_demo=False)

    def test_remote_consents_queue_and_withdrawal_blocks_subsequent_writes(self):
        self.assertTrue(status_for(self.student, self.booking.pk)["canAgree"])
        item = decide(self.student, self.booking.pk, "agree")
        self.assertIsNone(claim_next())
        decide(self.teacher, self.booking.pk, "agree", item.pk)
        item_id, lease = claim_next()
        self.assertTrue(gate(item_id, lease, start=True))
        written = []
        self.assertTrue(gate(item_id, lease, write=lambda: written.append("before")))
        decide(self.teacher, self.booking.pk, "withdraw", item.pk)
        self.assertFalse(gate(item_id, lease, write=lambda: written.append("after")))
        self.assertEqual(written, ["before"])

    def test_invalid_remote_configuration_disables_ui_and_queue(self):
        for options in ({"LIVEKIT_URL": "ws://video.example.com"}, {"LIVEKIT_AUTO_CREATE_DISABLED": False},
                {"RECORDING_MODE": "local-sdk"}, {"DEBUG": True}):
            with self.subTest(options=options), override_settings(**options):
                self.assertFalse(status_for(self.student, self.booking.pk)["allowed"])
                with self.assertRaises(ValidationError):
                    decide(self.student, self.booking.pk, "agree")

    def test_demo_bookings_stay_forbidden_in_remote_recording(self):
        Booking.objects.filter(pk=self.booking.pk).update(is_demo=True)
        with self.assertRaises(PermissionDenied):
            status_for(self.student, self.booking.pk)
        with self.assertRaises(ValidationError):
            decide(self.student, self.booking.pk, "agree")

    def test_ready_audio_access_is_still_limited_to_participants(self):
        item, expected = self.ready_file()
        from django.urls import reverse
        url = reverse("recording_audio", args=[self.booking.pk, item.pk])
        for actor in (self.student, self.teacher):
            self.client.force_login(actor)
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.stream_body(response), expected)
        self.client.force_login(self.reviewer)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_orphan_pcm_cleanup_preserves_active_recent_and_unrelated_files(self):
        import os
        from pathlib import Path
        import tempfile
        import time
        import uuid
        item = self.queued()
        item_id, lease = claim_next()
        with tempfile.TemporaryDirectory() as temporary, override_settings(RECORDING_WORK_ROOT=temporary):
            root = Path(temporary)
            active = root / f"{item_id}-{lease}.wav"
            stale = root / f"{item_id}-{uuid.uuid4()}.wav"
            recent = root / f"{uuid.uuid4()}-{uuid.uuid4()}.wav"
            unrelated = root / "notes.wav"
            for path in (active, stale, recent, unrelated):
                path.write_bytes(b"synthetic PCM")
                if path != recent:
                    os.utime(path, (time.time() - 700, time.time() - 700))
            self.assertEqual(prune_workfiles(), 1)
            self.assertFalse(stale.exists())
            self.assertTrue(active.exists() and recent.exists() and unrelated.exists())
            decide(self.student, self.booking.pk, "withdraw", item_id)
            # Stopping still owns the file until finish/sweep releases the lease.
            self.assertEqual(prune_workfiles(), 0)
            from .models import AudioRecording
            AudioRecording.objects.filter(pk=item_id).update(status="failed")
            self.assertEqual(prune_workfiles(), 1)
