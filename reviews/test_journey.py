"""One business journey on one booking; media delivery is checked separately."""
import hashlib
import io
import math
import struct
import uuid
import wave
from datetime import timedelta
from unittest.mock import patch

from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from classroom.services import issue_access
from classroom.tests import LOCAL
from lessons.models import TeacherAccrual
from lessons.services import act
from payments.models import CreditEntry
from recordings.services import claim_next, decide, finish, gate, prepare_file
from scheduling.tests import ScheduleFixtures
from whiteboard.services import apply_operation, read_board
from .models import Review
from .services import moderate, submit


@override_settings(**LOCAL, RECORDING_MODE="local-sdk")
class FullJourneyTests(ScheduleFixtures, TestCase):
    def test_application_agreement_purchase_booking_classroom_board_recording_settlement_review(self):
        # Fixtures use the actual application, document, agreement and payment services.
        self.setup_schedule()
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, "approved")
        booking = self.book()
        self.assertEqual(booking.contract.status, "active")
        self.assertEqual(booking.credit.order.status, "paid")
        initial_fee = booking.teacher_fee
        # The public schedule is kept intact. Only the test clock advances.
        with patch("django.utils.timezone.now", return_value=self.starts + timedelta(minutes=1)), patch("classroom.provider.create_room", return_value="RM_journey"):
            student_access = issue_access(self.student, booking.pk)
            teacher_access = issue_access(self.teacher, booking.pk)
            self.assertEqual(student_access["room"], teacher_access["room"])
            message = {"type": "apply", "opId": str(uuid.uuid4()), "baseRevision": 0,
                "payload": {"kind": "text", "color": "#173f38", "x": 100, "y": 100, "text": "1/2 + 1/4 = 3/4 · الكسور"}}
            apply_operation(self.teacher, booking.pk, message)
            board = read_board(self.student, booking.pk)
            self.assertEqual(board["revision"], 1)
            recording = decide(self.student, booking.pk, "agree")
            self.assertIsNone(claim_next())
            decide(self.teacher, booking.pk, "agree", recording.pk)
            recording_id, lease = claim_next()
            self.assertTrue(gate(recording_id, lease, start=True))
            # Synthetic file tests the processing/storage boundary, not real WebRTC.
            output = io.BytesIO()
            samples = 1600
            with wave.open(output, "wb") as wav:
                wav.setnchannels(2); wav.setsampwidth(2); wav.setframerate(16000)
                wav.writeframes(b"".join(struct.pack("<hh", int(3000 * math.sin(2 * math.pi * 440 * i / 16000)), int(3000 * math.sin(2 * math.pi * 660 * i / 16000))) for i in range(samples)))
            decide(self.student, booking.pk, "stop", recording.pk)
            self.assertTrue(prepare_file(recording_id, lease))
            recording.file.save("journey-generated-tones.wav", ContentFile(output.getvalue()), save=False)
            self.assertTrue(finish(recording_id, lease, filename=recording.file.name, digest=hashlib.sha256(output.getvalue()).hexdigest(), size=len(output.getvalue()), samples=samples, received=(samples, samples)))
            self.credit.refresh_from_db()
            self.assertEqual(self.credit.status, "reserved")
            self.assertFalse(TeacherAccrual.objects.exists())
        with patch("django.utils.timezone.now", return_value=booking.ends_at + timedelta(minutes=1)):
            act(self.teacher, booking.pk, "propose", 0, "completed", "The lesson and practice exercises were completed.")
            act(self.student, booking.pk, "confirm", 1)
            act(self.student, booking.pk, "confirm", 1)
            self.credit.refresh_from_db()
            self.assertEqual(self.credit.status, "consumed")
            self.assertEqual(TeacherAccrual.objects.get().amount, initial_fee)
            self.assertEqual(CreditEntry.objects.filter(action="consume").count(), 1)
            review = submit(self.student, booking.pk, 4, "Journey feedback: clear fraction examples. أمثلة واضحة.")
            profile = reverse("public_teacher", args=[self.teacher.pk])
            self.assertNotContains(self.client.get(profile), "Journey feedback:")
            moderate(self.reviewer, review.pk, "published", 0, "Suitable for publication.")
            self.assertContains(self.client.get(profile), "Journey feedback:")
            submit(self.student, booking.pk, 4, review.text)
            self.assertEqual(Review.objects.count(), 1)
            self.client.force_login(self.student)
            self.assertEqual(self.client.get(reverse("recording_audio", args=[booking.pk, recording.pk])).status_code, 200)
