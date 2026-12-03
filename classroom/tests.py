import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

import jwt
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import close_old_connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import GuardianLink
from contracts.models import Contract
from scheduling.models import AvailabilitySlot, Booking
from scheduling.services import cancel_booking
from scheduling.tests import ScheduleFixtures
from .models import AccessEvent, Classroom
from .provider import identity_for
from .services import issue_access, reconcile_classrooms


LOCAL = {"DEBUG": True, "PAYMENTS_MODE": "demo", "CLASSROOM_MODE": "local", "LIVEKIT_URL": "ws://127.0.0.1:7880", "LIVEKIT_API_URL": "http://127.0.0.1:7880", "LIVEKIT_API_KEY": "test-local-key", "LIVEKIT_API_SECRET": "test-local-secret-with-more-than-32-characters"}


class ClassroomFixtures(ScheduleFixtures):
    def setup_classroom(self):
        self.setup_schedule()
        self.booking = self.book()
        self.set_window(timezone.now() + timedelta(minutes=5))

    def set_window(self, starts):
        ends = starts + timedelta(minutes=50)
        AvailabilitySlot.objects.filter(pk=self.slot.pk).update(starts_at=starts, ends_at=ends)
        Booking.objects.filter(pk=self.booking.pk).update(starts_at=starts, ends_at=ends)
        self.booking.refresh_from_db()

    def access(self, actor=None):
        with patch("classroom.provider.create_room", return_value="RM_test"):
            return issue_access(actor or self.student, self.booking.pk)


@override_settings(**LOCAL)
class ClassroomTests(ClassroomFixtures, TestCase):
    def setUp(self):
        self.setup_classroom()

    def test_one_room_for_booking_and_two_participant_tokens(self):
        first = self.access()
        second = self.access(self.teacher)
        again = self.access()
        self.assertEqual(first["room"], second["room"])
        self.assertEqual(first["room"], again["room"])
        self.assertEqual(Classroom.objects.count(), 1)
        self.assertEqual(AccessEvent.objects.count(), 3)
        self.assertEqual(Classroom.objects.get().status, "ready")

    def test_signed_token_is_scoped_and_short_lived(self):
        response = self.access()
        token = jwt.decode(response["token"], settings.LIVEKIT_API_SECRET, algorithms=["HS256"], issuer=settings.LIVEKIT_API_KEY)
        self.assertEqual(token["sub"], identity_for(self.booking.pk, self.student.pk))
        self.assertNotIn(self.student.email, str(token))
        grant = token["video"]
        self.assertTrue(grant["roomJoin"])
        self.assertEqual(grant["room"], response["room"])
        for field in ("roomAdmin", "roomCreate", "roomList", "roomRecord", "canPublishData", "canUpdateOwnMetadata"):
            self.assertFalse(grant[field])
        self.assertEqual(grant["canPublishSources"], ["camera", "microphone"])
        self.assertLessEqual(token["exp"] - token["nbf"], 120)
        self.assertNotEqual(identity_for(self.booking.pk, self.teacher.pk), token["sub"])
        self.assertNotEqual(identity_for(uuid.uuid4(), self.student.pk), token["sub"])

    def test_parent_payer_and_unrelated_reviewer_cannot_enter(self):
        parent = self.make_user("guardian-room@example.test", "guardian")
        GuardianLink.objects.create(guardian=parent, student=self.student)
        for actor in (parent, self.reviewer):
            with self.assertRaises(PermissionDenied):
                self.access(actor)
            self.client.force_login(actor)
            for name in ("classroom", "classroom_status"):
                self.assertEqual(self.client.get(reverse(name, args=[self.booking.pk])).status_code, 404)
            self.assertEqual(self.client.post(reverse("classroom_access", args=[self.booking.pk])).status_code, 404)
        self.assertFalse(Classroom.objects.exists())

    def test_entry_window_boundaries(self):
        self.set_window(timezone.now() + timedelta(minutes=11))
        with self.assertRaises(ValidationError):
            self.access()
        with patch("classroom.services.timezone.now", return_value=self.booking.starts_at - timedelta(minutes=10)):
            self.access()
        with patch("classroom.services.timezone.now", return_value=self.booking.ends_at + timedelta(minutes=15)):
            with self.assertRaises(ValidationError):
                self.access()

    def test_cancelled_unpaid_or_unreserved_booking_cannot_enter(self):
        Booking.objects.filter(pk=self.booking.pk).update(status="cancelled_by_teacher")
        with self.assertRaises(ValidationError):
            self.access()
        Booking.objects.filter(pk=self.booking.pk).update(status="confirmed")
        self.credit.status = "available"
        self.credit.save()
        with self.assertRaises(ValidationError):
            self.access()
        self.credit.status = "reserved"
        self.credit.save()
        self.credit.order.status = "pending"
        self.credit.order.save()
        with self.assertRaises(ValidationError):
            self.access()
        self.assertFalse(Classroom.objects.exists())

    def test_inactive_participant_and_ended_agreement_cannot_enter(self):
        self.teacher.is_active = False
        self.teacher.save()
        with self.assertRaises(ValidationError):
            self.access()
        self.teacher.is_active = True
        self.teacher.save()
        Contract.objects.filter(pk=self.booking.contract_id).update(status="terminated")
        with self.assertRaises(ValidationError):
            self.access()

    def test_disabled_production_and_remote_configuration_fail_closed(self):
        for changes in ({"CLASSROOM_MODE": "disabled"}, {"DEBUG": False}, {"LIVEKIT_URL": "ws://example.com:7880"}, {"LIVEKIT_API_URL": "http://example.com:7880"}, {"LIVEKIT_API_SECRET": "short"}):
            with override_settings(**changes), self.assertRaises(ValidationError):
                self.access()
        self.assertFalse(Classroom.objects.exists())

    def test_room_api_failure_returns_retryable_error_without_token(self):
        with patch("classroom.provider.create_room", side_effect=RuntimeError("private provider response must not leak")):
            with self.assertRaises(ValidationError) as raised:
                issue_access(self.student, self.booking.pk)
        self.assertNotIn("private", str(raised.exception))
        self.assertEqual(Classroom.objects.get().status, "pending")
        self.assertEqual(Classroom.objects.get().last_error, "RuntimeError")
        self.assertFalse(AccessEvent.objects.exists())
        self.access()
        self.assertEqual(Classroom.objects.count(), 1)

    def test_cancellation_schedules_server_cleanup_and_blocks_further_tokens(self):
        self.access()
        with patch("classroom.provider.delete_room") as delete:
            cancel_booking(self.teacher, self.booking.pk, "Local cancellation")
            delete.assert_not_called()
            self.assertEqual(Classroom.objects.get().status, "closing")
            with self.assertRaises(ValidationError):
                self.access()
            self.assertEqual(reconcile_classrooms(), {"closed": 1, "failed": 0})
            self.assertEqual(reconcile_classrooms(), {"closed": 0, "failed": 0})
            delete.assert_called_once()
        self.assertEqual(Classroom.objects.get().status, "closed")
        self.credit.refresh_from_db()
        self.assertEqual(self.credit.status, "available")

    def test_cleanup_failure_is_retained_for_retry(self):
        self.access()
        cancel_booking(self.teacher, self.booking.pk, "Unavailable")
        with patch("classroom.provider.delete_room", side_effect=TimeoutError):
            self.assertEqual(reconcile_classrooms()["failed"], 1)
        room = Classroom.objects.get()
        self.assertEqual(room.status, "closing")
        self.assertEqual(room.close_attempts, 1)
        with patch("classroom.provider.delete_room"):
            self.assertEqual(reconcile_classrooms()["closed"], 1)
        room.refresh_from_db()
        self.assertEqual(room.status, "closed")
        self.assertEqual(room.close_attempts, 2)

    def test_end_window_closes_room_without_consuming_lesson(self):
        self.access()
        self.set_window(timezone.now() - timedelta(minutes=66))
        with patch("classroom.provider.delete_room"):
            self.assertEqual(reconcile_classrooms()["closed"], 1)
        self.credit.refresh_from_db()
        self.assertEqual(self.credit.status, "reserved")

    def test_late_cancellation_request_does_not_close_confirmed_room(self):
        self.access()
        cancel_booking(self.student, self.booking.pk, "Late request")
        with patch("classroom.provider.delete_room") as delete:
            self.assertEqual(reconcile_classrooms()["closed"], 0)
            delete.assert_not_called()
        self.assertEqual(Classroom.objects.get().status, "ready")

    def test_account_blocking_closes_existing_room(self):
        self.access()
        self.student.is_active = False
        self.student.save()
        with patch("classroom.provider.delete_room"):
            self.assertEqual(reconcile_classrooms()["closed"], 1)

    def test_cancel_racing_with_remote_room_creation_never_returns_token(self):
        def delayed_create(_name):
            cancel_booking(self.teacher, self.booking.pk, "Cancellation during API call")
            return "RM_delayed"
        with patch("classroom.provider.create_room", side_effect=delayed_create):
            with self.assertRaises(ValidationError):
                issue_access(self.student, self.booking.pk)
        self.assertEqual(Classroom.objects.get().status, "closing")
        self.assertFalse(AccessEvent.objects.exists())

    def test_delayed_create_after_cleanup_is_queued_for_cleanup_again(self):
        def delayed_create(_name):
            cancel_booking(self.teacher, self.booking.pk, "Concurrent cancellation")
            with patch("classroom.provider.delete_room"):
                self.assertEqual(reconcile_classrooms()["closed"], 1)
            return "RM_created_after_delete"
        with patch("classroom.provider.create_room", side_effect=delayed_create):
            with self.assertRaises(ValidationError):
                issue_access(self.student, self.booking.pk)
        self.assertEqual(Classroom.objects.get().status, "closing")
        with patch("classroom.provider.delete_room"):
            self.assertEqual(reconcile_classrooms()["closed"], 1)

    def test_closed_classroom_does_not_reopen(self):
        self.access()
        Classroom.objects.update(status="closed")
        with patch("classroom.provider.create_room") as create:
            with self.assertRaises(ValidationError):
                issue_access(self.student, self.booking.pk)
            create.assert_not_called()

    def test_get_does_not_issue_access_and_tokens_are_never_stored(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse("classroom", args=[self.booking.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Classroom.objects.exists())
        self.assertNotContains(response, settings.LIVEKIT_API_SECRET)
        self.assertContains(response, 'type="module"')
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertEqual(response["Referrer-Policy"], "same-origin")
        self.assertEqual(response["Permissions-Policy"], "camera=(self), microphone=(self), display-capture=()")
        self.access()
        self.assertFalse(any("token" in field.name for field in AccessEvent._meta.fields))

    def test_csrf_and_object_permissions_on_access_endpoint(self):
        self.client.force_login(self.student)
        url = reverse("classroom_access", args=[self.booking.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.student)
        self.assertEqual(client.post(url).status_code, 403)
        with patch("classroom.provider.create_room", return_value="RM_http"):
            response = self.client.post(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertIn("token", response.json())

    def test_status_is_read_only_and_detects_cancellation(self):
        self.client.force_login(self.teacher)
        url = reverse("classroom_status", args=[self.booking.pk])
        self.assertTrue(self.client.get(url).json()["allowed"])
        self.assertFalse(Classroom.objects.exists())
        cancel_booking(self.teacher, self.booking.pk, "Cancel")
        self.assertFalse(self.client.get(url).json()["allowed"])

    def test_both_languages_and_safe_name_serialization(self):
        self.student.full_name = '</script><script>alert("x")</script>'
        self.student.save()
        self.client.force_login(self.student)
        for language, label, direction in (("ar", "غرفة الدرس المرئية", "rtl"), ("en", "Video classroom", "ltr")):
            self.client.cookies["django_language"] = language
            response = self.client.get(reverse("classroom", args=[self.booking.pk]))
            self.assertContains(response, label)
            self.assertContains(response, f'dir="{direction}"')
            self.assertNotContains(response, self.student.full_name)


@override_settings(**LOCAL)
class ClassroomConcurrencyTests(ClassroomFixtures, TransactionTestCase):
    serialized_rollback = True

    def setUp(self):
        self.setup_classroom()

    def test_simultaneous_participants_share_the_same_room(self):
        barrier = Barrier(2)
        def enter(actor):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return issue_access(actor, self.booking.pk)["room"]
            finally:
                close_old_connections()
        with patch("classroom.provider.create_room", return_value="RM_concurrent"), ThreadPoolExecutor(max_workers=2) as pool:
            rooms = list(pool.map(enter, (self.student, self.teacher)))
        self.assertEqual(rooms[0], rooms[1])
        self.assertEqual(Classroom.objects.count(), 1)
        self.assertEqual(AccessEvent.objects.count(), 2)
