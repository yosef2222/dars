import base64
import hashlib
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import close_old_connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from livekit import api
from accounts.models import User

from classroom.models import AccessEvent, Classroom
from classroom.provider import identity_for
from classroom.tests import LOCAL
from payments.models import CreditEntry, LessonCredit
from scheduling.models import AvailabilitySlot, Booking
from scheduling.tests import ScheduleFixtures
from .models import Outcome, OutcomeEvent, PresenceEvent, TeacherAccrual
from .presence import receive
from .services import act, support_queue


class OutcomeFixtures(ScheduleFixtures):
    def setup_outcome(self):
        self.setup_schedule()
        self.booking = self.book()
        self.support = self.make_user("support@example.test", "support")
        self.end_lesson()

    def end_lesson(self):
        start = timezone.now() - timedelta(hours=2 + Booking.objects.exclude(pk=self.booking.pk).count() * 2)
        end = start + timedelta(minutes=50)
        Booking.objects.filter(pk=self.booking.pk).update(starts_at=start, ends_at=end)
        AvailabilitySlot.objects.filter(pk=self.slot.pk).update(starts_at=start, ends_at=end)
        self.booking.refresh_from_db()

    def proposal(self, result="completed"):
        return act(self.teacher, self.booking.pk, "propose", 0, result, "Teacher report: lesson finished.")

    def support_decision(self, result, revision=0, actor=None):
        return act(actor or self.support, self.booking.pk, "resolve", revision, result, "Reviewed participant statements and available connection evidence.")


@override_settings(**LOCAL)
class OutcomeTests(OutcomeFixtures, TestCase):
    def setUp(self):
        self.setup_outcome()

    def test_proposal_then_confirmation_settles_once_with_snapshot_fee(self):
        self.proposal()
        self.credit.refresh_from_db()
        self.assertEqual(self.credit.status, "reserved")
        self.assertFalse(TeacherAccrual.objects.exists())
        self.booking.contract.rate_per_lesson = Decimal("9.999")
        self.booking.contract.save(update_fields=["rate_per_lesson"])
        act(self.student, self.booking.pk, "confirm", 1)
        act(self.student, self.booking.pk, "confirm", 1)
        self.assertEqual(TeacherAccrual.objects.get().amount, Decimal("7.125"))
        self.assertEqual(CreditEntry.objects.filter(operation_key=f"settle:{self.booking.pk}").count(), 1)
        self.assertEqual(OutcomeEvent.objects.count(), 2)
        self.booking.refresh_from_db(); self.credit.refresh_from_db()
        self.assertEqual(self.booking.status, "completed")
        self.assertEqual(self.credit.status, "consumed")

    def test_dispute_blocks_confirmation_and_support_resolves(self):
        self.proposal()
        act(self.student, self.booking.pk, "dispute", 1, note="Connection failed halfway through.")
        with self.assertRaises(ValidationError):
            act(self.student, self.booking.pk, "confirm", 1)
        self.credit.refresh_from_db()
        self.assertEqual(self.credit.status, "reserved")
        self.assertFalse(TeacherAccrual.objects.exists())
        self.support_decision("technical_cancelled", 2)
        self.credit.refresh_from_db()
        self.assertEqual(self.credit.status, "available")
        self.assertFalse(TeacherAccrual.objects.exists())

    def test_all_absence_rules(self):
        for result, charged in [("student_no_show", True), ("teacher_no_show", False), ("both_no_show", False)]:
            with self.subTest(result=result):
                self.support_decision(result)
                self.credit.refresh_from_db()
                self.assertEqual(self.credit.status, "consumed" if charged else "available")
                self.assertEqual(TeacherAccrual.objects.filter(booking=self.booking).exists(), charged)
                # Reset only inside an isolated savepoint-like fixture for the next case.
                if result != "both_no_show":
                    self.credit = self.paid_credit()
                    future = self.starts + timedelta(days=2 if charged else 3)
                    self.slot = self.publish_new_slot(future)
                    self.booking = self.book(credit=self.credit, slot=self.slot)
                    self.end_lesson_new()

    def publish_new_slot(self, future):
        from scheduling.services import publish_slot
        return publish_slot(self.teacher, future, 50)

    def end_lesson_new(self):
        # Keep historical fixtures non-overlapping even when final statuses are excluded.
        self.end_lesson()

    def test_teacher_absence_report_needs_support_not_student_confirmation(self):
        item = self.proposal("teacher_no_show")
        self.assertEqual(item.status, "disputed")
        with self.assertRaises(ValidationError):
            act(self.student, self.booking.pk, "confirm", 1)
        self.support_decision("teacher_no_show", 1)

    def test_roles_object_access_and_self_adjudication(self):
        outsider = self.make_user("outsider@example.test", "student")
        from accounts.models import GuardianLink
        parent = self.make_user("parent-outcome@example.test", "guardian")
        GuardianLink.objects.create(guardian=parent, student=self.student)
        for actor, action in [(outsider, "dispute"), (parent, "confirm"), (self.teacher, "resolve"), (self.support, "confirm"), (self.reviewer, "propose")]:
            with self.subTest(actor=actor.email, action=action), self.assertRaises(PermissionDenied):
                act(actor, self.booking.pk, action, 0, "completed", "test reason")
        act(parent, self.booking.pk, "dispute", 0, note="Please review this lesson.")
        self.teacher.groups.add(self.support.groups.get(name="support"))
        with self.assertRaises(PermissionDenied):
            self.support_decision("completed", 1, self.teacher)

    def test_early_unpaid_and_cancelled_bookings_cannot_settle(self):
        Booking.objects.filter(pk=self.booking.pk).update(ends_at=timezone.now() + timedelta(hours=1))
        with self.assertRaises(ValidationError):
            self.proposal()
        self.end_lesson()
        LessonCredit.objects.filter(pk=self.credit.pk).update(status="available")
        with self.assertRaises(ValidationError):
            self.support_decision("completed")
        self.assertFalse(Outcome.objects.exists())

    def test_late_request_required_and_review_can_close_future_booking(self):
        with self.assertRaises(ValidationError):
            self.support_decision("cancelled_late")
        Booking.objects.filter(pk=self.booking.pk).update(ends_at=timezone.now() + timedelta(hours=1), cancellation_requested_at=timezone.now(), cancellation_request_reason="Cannot attend.")
        self.support_decision("cancelled_late")
        self.assertEqual(TeacherAccrual.objects.count(), 1)

    def test_stale_or_conflicting_decision_never_changes_money(self):
        self.proposal()
        with self.assertRaises(ValidationError):
            self.support_decision("completed", 0)
        self.support_decision("teacher_no_show", 1)
        with self.assertRaises(ValidationError):
            self.support_decision("completed", 1)
        self.assertFalse(TeacherAccrual.objects.exists())

    def test_partial_financial_failure_rolls_back_everything(self):
        from unittest.mock import patch
        self.proposal()
        with patch("lessons.services.TeacherAccrual.objects.create", side_effect=RuntimeError("storage error")):
            with self.assertRaises(RuntimeError):
                act(self.student, self.booking.pk, "confirm", 1)
        self.credit.refresh_from_db(); self.booking.refresh_from_db()
        self.assertEqual(self.credit.status, "reserved")
        self.assertEqual(self.booking.status, "confirmed")
        self.assertEqual(Outcome.objects.get().status, "proposed")
        self.assertFalse(CreditEntry.objects.filter(action="consume").exists())

    def test_http_pages_arabic_permissions_and_csrf(self):
        self.proposal()
        self.client.force_login(self.student)
        url = reverse("lesson_result", args=[self.booking.pk])
        self.assertContains(self.client.get(url), "Confirm completed lesson")
        self.assertEqual(self.client.get(reverse("lesson_support")).status_code, 403)
        self.assertEqual(Client(enforce_csrf_checks=True).post(url, {}).status_code, 403)
        self.client.post(url, {"action": "confirm", "revision": 1, "amount": "9999", "teacher": self.student.pk})
        self.client.force_login(self.teacher)
        self.assertContains(self.client.get(reverse("teacher_earnings")), "7.125")
        self.assertContains(self.client.get(reverse("teacher_earnings")), "not bank transfers")
        self.client.force_login(self.support)
        self.assertEqual(self.client.get(reverse("lesson_support")).status_code, 200)
        self.assertEqual(self.client.get(reverse("recording_history", args=[self.booking.pk])).status_code, 404)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "ar"
        self.assertContains(self.client.get(url), 'dir="rtl"')

    def test_dispute_before_teacher_report_and_queue(self):
        act(self.student, self.booking.pk, "dispute", 0, note="Teacher did not arrive.")
        self.assertTrue(support_queue().filter(pk=self.booking.pk).exists())
        with self.assertRaises(ValidationError):
            self.proposal()
        with self.assertRaises(ValidationError):
            act(self.student, self.booking.pk, "dispute", 1, note="Repeated")


@override_settings(**LOCAL)
class PresenceTests(OutcomeFixtures, TestCase):
    def setUp(self):
        self.setup_outcome()
        self.room = Classroom.objects.create(booking=self.booking, room_name="dars-" + self.booking.pk.hex, status="closed", provider_sid="RM-test")

    def message(self, **changes):
        data = {"id": str(uuid.uuid4()), "event": "participant_joined", "createdAt": str(int(self.booking.starts_at.timestamp())), "room": {"name": self.room.room_name, "sid": "RM-test"}, "participant": {"identity": identity_for(self.booking.pk, self.teacher.pk), "sid": "PA-test"}}
        data.update(changes)
        body = json.dumps(data).encode()
        token = api.AccessToken(settings.LIVEKIT_API_KEY, settings.LIVEKIT_API_SECRET).with_sha256(base64.b64encode(hashlib.sha256(body).digest()).decode()).to_jwt()
        return body, token

    def test_signed_duplicate_and_changed_body(self):
        body, token = self.message()
        self.assertTrue(receive(body, token))
        self.assertFalse(receive(body, token))
        with self.assertRaises(Exception):
            receive(body + b" ", token)
        self.assertEqual(PresenceEvent.objects.count(), 1)
        self.assertFalse(TeacherAccrual.objects.exists())
        self.credit.refresh_from_db(); self.assertEqual(self.credit.status, "reserved")

    def test_unknown_recorder_other_room_and_outside_window_are_ignored(self):
        for changes in [{"participant": {"identity": "recorder", "sid": "PA-recorder"}}, {"room": {"name": "other-room", "sid": "RM-other"}}, {"createdAt": "1"}, {"participant": {"identity": identity_for(self.booking.pk, self.teacher.pk), "sid": "PA-test", "permission": {"hidden": True}}}]:
            self.assertFalse(receive(*self.message(**changes)))
        self.assertFalse(PresenceEvent.objects.exists())

    def test_http_signed_post_without_session_and_bad_signature(self):
        body, token = self.message()
        client = Client(enforce_csrf_checks=True)
        url = reverse("lesson_webhook")
        self.assertEqual(client.post(url, body, content_type="application/webhook+json", HTTP_AUTHORIZATION=token).status_code, 204)
        self.assertEqual(client.post(url, body, content_type="application/webhook+json", HTTP_AUTHORIZATION="bad").status_code, 400)
        self.assertEqual(client.get(url).status_code, 405)

    def test_out_of_order_leave_join_are_preserved_not_guessed(self):
        receive(*self.message(event="participant_left"))
        receive(*self.message())
        self.assertEqual(PresenceEvent.objects.count(), 2)
        self.assertFalse(Outcome.objects.exists())

    def test_native_opaque_event_identifiers_are_idempotent(self):
        message = self.message(id="EV_native_opaque_id")
        self.assertTrue(receive(*message))
        self.assertFalse(receive(*message))
        self.assertEqual(PresenceEvent.objects.count(), 1)


@override_settings(**LOCAL)
class SettlementConcurrencyTests(OutcomeFixtures, TransactionTestCase):
    serialized_rollback = True
    def setUp(self):
        self.setup_outcome()
        self.proposal()

    def race(self, results):
        barrier = Barrier(2)
        def run(result):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                self.support_decision(result, 1)
                return "ok"
            except ValidationError:
                return "conflict"
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(run, results))

    def test_parallel_identical_decisions_settle_once(self):
        self.assertEqual(self.race(["completed", "completed"]), ["ok", "ok"])
        self.assertEqual(TeacherAccrual.objects.count(), 1)
        self.assertEqual(CreditEntry.objects.filter(action="consume").count(), 1)

    def test_parallel_opposite_decisions_have_one_winner(self):
        self.assertCountEqual(self.race(["completed", "teacher_no_show"]), ["ok", "conflict"])
        outcome = Outcome.objects.get()
        self.credit.refresh_from_db()
        self.assertEqual(self.credit.status, "consumed" if outcome.final_result == "completed" else "available")
        self.assertEqual(TeacherAccrual.objects.count(), int(outcome.final_result == "completed"))


@override_settings(**LOCAL, RECORDING_MODE="disabled")
class OutcomeSeedTests(TestCase):
    def test_repeat_preserves_manual_decisions_and_money(self):
        import io
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from django.core.management import call_command
        with tempfile.TemporaryDirectory(prefix="dars-outcome-seed-") as folder:
            root = Path(folder)
            storage = {**settings.STORAGES, "private": {"BACKEND": "django.core.files.storage.FileSystemStorage", "OPTIONS": {"location": root / "private"}}}
            with patch("classroom.management.commands.seed_manual_demo.demo_folder", return_value=root), override_settings(STORAGES=storage):
                call_command("seed_manual_demo", stdout=io.StringIO())
                call_command("seed_outcome_demo", stdout=io.StringIO())
                data = json.loads((root / "data.json").read_text(encoding="utf-8"))
                student = User.objects.get(pk=data["accounts"]["student"]["id"])
                booking_id = data["outcomes"]["awaiting_confirmation"]["booking_id"]
                act(student, booking_id, "confirm", 1)
                counts = (Booking.objects.count(), TeacherAccrual.objects.count(), CreditEntry.objects.count(), PresenceEvent.objects.count())
                call_command("seed_outcome_demo", stdout=io.StringIO())
                self.assertEqual(counts, (Booking.objects.count(), TeacherAccrual.objects.count(), CreditEntry.objects.count(), PresenceEvent.objects.count()))
                self.assertEqual(Booking.objects.get(pk=booking_id).status, "completed")
                self.assertEqual(len(data["outcomes"]), 7)
                self.assertTrue((root / "OUTCOMES.md").exists())
