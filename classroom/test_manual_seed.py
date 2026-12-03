import io
import json
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import GuardianLink, User
from payments.models import LessonCredit, Order
from scheduling.models import AvailabilitySlot, Booking
from scheduling.services import cancel_booking
from .services import access_problem


@override_settings(DEBUG=True, PAYMENTS_MODE="demo", CLASSROOM_MODE="local", RECORDING_MODE="disabled", LIVEKIT_URL="ws://127.0.0.1:7880", LIVEKIT_API_URL="http://127.0.0.1:7880", LIVEKIT_API_KEY="test-local-key", LIVEKIT_API_SECRET="test-local-secret-with-more-than-32-characters")
class ManualSeedTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="dars-manual-seed-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        folder_patch = patch("classroom.management.commands.seed_manual_demo.demo_folder", return_value=self.folder)
        folder_patch.start()
        self.addCleanup(folder_patch.stop)
        storage = override_settings(STORAGES={**settings.STORAGES, "private": {"BACKEND": "django.core.files.storage.FileSystemStorage", "OPTIONS": {"location": str(self.folder / "private")}}})
        storage.enable()
        self.addCleanup(storage.disable)

    def seed(self):
        call_command("seed_manual_demo", stdout=io.StringIO())
        return json.loads((self.folder / "data.json").read_text(encoding="utf-8"))

    def test_repeat_keeps_credentials_and_bookings_and_provides_realistic_access(self):
        first = self.seed()
        counts = (User.objects.count(), Order.objects.count(), Booking.objects.count())
        second = self.seed()
        self.assertEqual(first["accounts"], second["accounts"])
        self.assertEqual(first["fixtures"], second["fixtures"])
        self.assertEqual(counts, (User.objects.count(), Order.objects.count(), Booking.objects.count()))
        for item in first["accounts"].values():
            self.assertTrue(User.objects.get(pk=item["id"]).check_password(item["password"]))
        student = User.objects.get(pk=first["accounts"]["student"]["id"])
        parent = User.objects.get(pk=first["accounts"]["parent"]["id"])
        admin = User.objects.get(pk=first["accounts"]["admin"]["id"])
        self.assertTrue(admin.is_staff and admin.is_superuser)
        self.assertTrue(GuardianLink.objects.filter(guardian=parent, student=student).exists())
        self.assertEqual(LessonCredit.objects.filter(order__student=student, status="available").count(), 4)
        booking = Booking.objects.select_related("student", "teacher", "contract", "credit__order").get(pk=first["fixtures"]["classroom_booking_id"])
        self.assertIsNone(access_problem(booking))
        self.client.force_login(student)
        self.assertEqual(self.client.get(first["urls"]["classroom"]).status_code, 200)
        self.client.force_login(parent)
        self.assertEqual(self.client.get(first["urls"]["classroom"]).status_code, 404)
        self.assertTrue((self.folder / "START-HERE.md").exists())

    def test_preserves_manual_cancellation_instead_of_restoring_booking(self):
        first = self.seed()
        student = User.objects.get(pk=first["accounts"]["student"]["id"])
        booking_id = first["fixtures"]["future_booking_id"]
        cancel_booking(student, booking_id, "Manual test cancellation")
        second = self.seed()
        self.assertEqual(second["fixtures"]["future_booking_id"], booking_id)
        self.assertEqual(Booking.objects.get(pk=booking_id).status, "cancelled_early")

    def test_never_promotes_preexisting_reserved_email(self):
        user = User.objects.create_user("admin-manual@example.test", "Unchanged-password-123", full_name="Existing user")
        with self.assertRaisesMessage(CommandError, "outside this manifest"):
            self.seed()
        user.refresh_from_db()
        self.assertFalse(user.is_staff or user.is_superuser)
        self.assertEqual(User.objects.count(), 1)
        self.assertTrue(user.check_password("Unchanged-password-123"))

    def test_new_current_lesson_does_not_move_existing_slots_or_lessons(self):
        first = self.seed()
        slots = list(AvailabilitySlot.objects.values_list("pk", "starts_at", "ends_at"))
        old_booking = Booking.objects.get(pk=first["fixtures"]["classroom_booking_id"])
        later = timezone.now() + timedelta(hours=2)
        with patch("django.utils.timezone.now", return_value=later):
            second = self.seed()
        self.assertNotEqual(first["fixtures"]["classroom_booking_id"], second["fixtures"]["classroom_booking_id"])
        for pk, starts, ends in slots:
            unchanged = AvailabilitySlot.objects.get(pk=pk)
            self.assertEqual((unchanged.starts_at, unchanged.ends_at), (starts, ends))
        old_booking.refresh_from_db()
        self.assertEqual(old_booking.status, "confirmed")

    def test_production_is_rejected_before_any_accounts_are_created(self):
        with override_settings(DEBUG=False):
            with self.assertRaises(CommandError):
                self.seed()
        self.assertFalse(User.objects.exists())
