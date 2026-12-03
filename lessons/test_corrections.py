import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, close_old_connections, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import GuardianLink, User
from catalog.models import TeacherOffering
from classroom.tests import LOCAL
from payments.models import CreditEntry
from reviews.services import can_report, moderate, public_reviews, submit, with_ratings
from scheduling.services import book_slot, publish_slot
from .corrections import correct
from .ledger import booking_balance, earnings_totals
from .models import AccrualAdjustment, Outcome, OutcomeCorrection, OutcomeEvent, TeacherAccrual
from .services import act
from .tests import OutcomeFixtures


class CorrectionFixtures(OutcomeFixtures):
    def setup_correction(self, result="completed"):
        self.setup_outcome()
        self.support_decision(result)
        self.outcome = Outcome.objects.get(booking=self.booking)

    def correction(self, result="technical_cancelled", revision=None, token=None, actor=None, note="Reviewed new evidence with both participants."):
        return correct(actor or self.reviewer, self.booking.pk, self.outcome.revision if revision is None else revision,
            result, note, token or uuid.uuid4())


@override_settings(**LOCAL)
class CorrectionTests(CorrectionFixtures, TestCase):
    def setUp(self):
        self.setup_correction()

    def test_reversal_preserves_initial_decision_and_accrual(self):
        initial = TeacherAccrual.objects.get()
        original = (initial.pk, initial.amount, initial.created_at)
        author, instant = self.outcome.resolved_by_id, self.outcome.resolved_at
        events = list(OutcomeEvent.objects.values())
        self.booking.contract.rate_per_lesson = Decimal("9.999")
        self.booking.contract.save(update_fields=["rate_per_lesson"])
        item = self.correction()
        initial.refresh_from_db(); self.credit.refresh_from_db(); self.outcome.refresh_from_db()
        self.assertEqual((initial.pk, initial.amount, initial.created_at), original)
        self.assertEqual((self.outcome.resolved_by_id, self.outcome.resolved_at), (author, instant))
        self.assertEqual(list(OutcomeEvent.objects.values()), events)
        self.assertEqual(self.credit.status, "available")
        self.assertEqual(item.teacher_delta, Decimal("-7.125"))
        self.assertEqual(AccrualAdjustment.objects.get().amount, Decimal("-7.125"))
        self.assertEqual(booking_balance(self.booking.pk), 0)
        self.assertEqual(earnings_totals(self.teacher)[0]["total"], 0)

    def test_repeated_and_later_retry_never_repeat_financial_entries(self):
        token = uuid.uuid4()
        first = self.correction(token=token)
        self.assertEqual(self.correction(token=token).pk, first.pk)
        self.correction("completed", revision=2)
        self.assertEqual(self.correction(token=token).pk, first.pk)
        self.assertEqual(OutcomeCorrection.objects.count(), 2)
        self.assertEqual(AccrualAdjustment.objects.count(), 2)
        self.assertEqual(CreditEntry.objects.filter(operation_key__startswith="correction:").count(), 2)
        self.assertEqual(booking_balance(self.booking.pk), Decimal("7.125"))

    def test_same_charge_result_changes_history_without_money_entries(self):
        before = CreditEntry.objects.count()
        item = self.correction("student_no_show")
        self.assertEqual(item.teacher_delta, 0)
        self.assertFalse(AccrualAdjustment.objects.exists())
        self.assertEqual(CreditEntry.objects.count(), before)
        self.assertEqual(booking_balance(self.booking.pk), Decimal("7.125"))

    def test_stale_revision_and_changed_request_payload_are_rejected(self):
        token = uuid.uuid4()
        self.correction(token=token)
        for values in ({"revision": 1}, {"token": token, "result": "teacher_no_show"}, {"token": token, "note": "Changed reason"}):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                self.correction(**values)
        self.assertEqual(AccrualAdjustment.objects.count(), 1)

    def test_only_an_unrelated_active_administrator_can_correct(self):
        parent = self.make_user("correction-parent@example.test", "guardian")
        GuardianLink.objects.create(guardian=parent, student=self.student)
        for actor in (self.support, self.student, self.teacher, parent):
            with self.subTest(actor=actor.pk), self.assertRaises(PermissionDenied):
                self.correction(actor=actor)
        parent.groups.add(self.reviewer.groups.get(name="administrator"))
        self.teacher.groups.add(self.reviewer.groups.get(name="administrator"))
        for actor in (parent, self.teacher):
            with self.assertRaises(PermissionDenied): self.correction(actor=actor)
        User.objects.filter(pk=self.reviewer.pk).update(is_active=False)
        with self.assertRaises(PermissionDenied): self.correction()
        self.assertFalse(OutcomeCorrection.objects.exists())

    def test_credit_reused_by_a_later_booking_is_preserved(self):
        self.correction()
        slot = publish_slot(self.teacher, self.starts + timedelta(days=2), 50)
        later = book_slot(self.student, self.credit.pk, slot.pk, uuid.uuid4())
        with self.assertRaises(ValidationError): self.correction("completed", revision=2)
        later.refresh_from_db(); self.credit.refresh_from_db()
        self.assertEqual(later.status, "confirmed")
        self.assertEqual(self.credit.status, "reserved")
        self.assertEqual(booking_balance(self.booking.pk), 0)
        self.assertEqual(OutcomeCorrection.objects.count(), 1)
        # A nonfinancial classification correction remains possible.
        self.correction("teacher_no_show", revision=2)
        self.credit.refresh_from_db()
        self.assertEqual(self.credit.status, "reserved")

    def test_failure_after_credit_change_rolls_back_the_whole_correction(self):
        with patch("lessons.corrections.AccrualAdjustment.objects.create", side_effect=RuntimeError("synthetic failure")):
            with self.assertRaises(RuntimeError): self.correction()
        self.credit.refresh_from_db(); self.outcome.refresh_from_db()
        self.assertEqual(self.credit.status, "consumed")
        self.assertEqual(self.outcome.final_result, "completed")
        self.assertFalse(OutcomeCorrection.objects.exists())
        self.assertFalse(CreditEntry.objects.filter(operation_key__startswith="correction:").exists())

    def test_invalid_reason_result_token_and_missing_cancellation_are_rejected(self):
        for kwargs in ({"note": " "}, {"note": "a"*2001}, {"result": "completed"}, {"result": "unknown"}, {"result": "cancelled_late"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValidationError): self.correction(**kwargs)
        with self.assertRaises(ValidationError):
            correct(self.reviewer, self.booking.pk, 1, "technical_cancelled", "Reason", "not-a-UUID")
        self.assertFalse(OutcomeCorrection.objects.exists())

    def test_an_inconsistent_teacher_balance_blocks_a_correction(self):
        TeacherAccrual.objects.filter(booking=self.booking).update(amount=Decimal("8.000"))
        with self.assertRaises(ValidationError): self.correction()
        self.assertFalse(OutcomeCorrection.objects.exists())

    def test_demo_corrections_remain_forbidden_with_debug_off(self):
        with override_settings(DEBUG=False), self.assertRaises(ValidationError): self.correction()

    def test_correction_models_reject_edit_delete_and_duplicate_revision(self):
        item = self.correction()
        for value in (item, item.adjustment):
            with self.assertRaises(ValidationError): value.save()
            with self.assertRaises(ValidationError): value.delete()
        with self.assertRaises(IntegrityError), transaction.atomic():
            OutcomeCorrection.objects.create(outcome=self.outcome, actor=self.reviewer, revision=2,
                from_result="completed", to_result="teacher_no_show", note="Duplicate", teacher_delta=0, currency="OMR", credit_before="consumed", credit_after="available")

    def test_previous_settlement_retries_cannot_override_a_correction(self):
        self.correction()
        with self.assertRaises(ValidationError):
            act(self.support, self.booking.pk, "resolve", 0, "technical_cancelled", "Stale settlement retry")
        self.assertEqual(OutcomeCorrection.objects.count(), 1)

    def test_review_and_rating_follow_the_current_result_without_rewriting_content(self):
        review = submit(self.student, self.booking.pk, 5, "Original learner feedback")
        moderate(self.reviewer, review.pk, "published", 0, "Publication review")
        original = (review.rating, review.text)
        self.assertTrue(public_reviews().filter(pk=review.pk).exists())
        self.correction("student_no_show")
        review.refresh_from_db()
        self.assertEqual((review.rating, review.text), original)
        self.assertEqual(review.status, "published")
        self.assertFalse(public_reviews().filter(pk=review.pk).exists())
        row = with_ratings(TeacherOffering.objects.filter(pk=self.offering.pk)).get()
        self.assertEqual(row.demo_rating_count, 0)
        outsider = self.make_user("correction-outsider@example.test", "student")
        self.assertFalse(can_report(outsider, review))
        with self.assertRaises(ValidationError): moderate(self.reviewer, review.pk, "published", 1, "Cannot republish")
        self.correction("completed", revision=2)
        self.assertTrue(public_reviews().filter(pk=review.pk).exists())
        self.assertEqual(review.events.count(), 2)

    def test_http_preview_is_read_only_and_confirmation_requires_csrf_and_acknowledgement(self):
        url = reverse("correct_lesson_result", args=[self.booking.pk])
        self.client.force_login(self.reviewer)
        response = self.client.get(url)
        token = response.context["form"].initial["request_token"]
        data = {"revision": 1, "request_token": token, "result": "technical_cancelled", "note": "<script>unsafe</script> Reviewed evidence."}
        response = self.client.post(url, {**data, "stage": "preview"})
        self.assertContains(response, "Review the correction")
        self.assertContains(response, "-7.125")
        self.assertNotContains(response, "<script>unsafe</script>")
        self.assertFalse(OutcomeCorrection.objects.exists())
        response = self.client.post(url, {**data, "stage": "confirm"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(OutcomeCorrection.objects.exists())
        csrf = Client(enforce_csrf_checks=True); csrf.force_login(self.reviewer)
        self.assertEqual(csrf.post(url, {**data, "stage": "confirm", "acknowledge": "on"}).status_code, 403)
        response = self.client.post(url, {**data, "stage": "confirm", "acknowledge": "on", "amount": "999999", "teacher": self.student.pk})
        self.assertRedirects(response, reverse("lesson_result", args=[self.booking.pk]))
        self.assertEqual(AccrualAdjustment.objects.get().amount, Decimal("-7.125"))
        for actor in (self.support, self.teacher, self.student):
            self.client.force_login(actor)
            self.assertEqual(self.client.get(url).status_code, 403)


@override_settings(**LOCAL)
class InitiallyReleasedCorrectionTests(CorrectionFixtures, TestCase):
    def setUp(self):
        self.setup_correction("teacher_no_show")

    def test_first_award_can_be_an_adjustment_without_a_base_accrual(self):
        self.correction("completed")
        self.assertFalse(TeacherAccrual.objects.exists())
        self.assertEqual(AccrualAdjustment.objects.get().amount, Decimal("7.125"))
        self.assertEqual(earnings_totals(self.teacher)[0]["total"], Decimal("7.125"))


@override_settings(**LOCAL, RECORDING_MODE="disabled")
class CorrectionSeedTests(TestCase):
    def test_repeat_preserves_corrections_and_manual_changes(self):
        import io
        import json
        from pathlib import Path
        import tempfile
        from django.core.management import call_command
        from scheduling.models import Booking
        with tempfile.TemporaryDirectory(prefix="dars-correction-seed-") as temporary:
            root = Path(temporary)
            storage = {**settings.STORAGES, "private": {"BACKEND": "django.core.files.storage.FileSystemStorage", "OPTIONS": {"location": root / "private"}}}
            with patch("classroom.management.commands.seed_manual_demo.demo_folder", return_value=root), override_settings(STORAGES=storage):
                call_command("seed_manual_demo", stdout=io.StringIO())
                call_command("seed_correction_demo", stdout=io.StringIO())
                data = json.loads((root / "data.json").read_text(encoding="utf-8"))
                booking_id = data["outcomes"]["correction_ready"]["booking_id"]
                admin = User.objects.get(pk=data["accounts"]["admin"]["id"])
                correct(admin, booking_id, 2, "teacher_no_show", "Manual administrator review", uuid.uuid4())
                counts = (Booking.objects.count(), OutcomeCorrection.objects.count(), AccrualAdjustment.objects.count(), CreditEntry.objects.count())
                call_command("seed_correction_demo", stdout=io.StringIO())
                self.assertEqual(counts, (Booking.objects.count(), OutcomeCorrection.objects.count(), AccrualAdjustment.objects.count(), CreditEntry.objects.count()))
                self.assertEqual(Booking.objects.get(pk=booking_id).status, "teacher_no_show")
                self.assertTrue((root / "CORRECTIONS.md").exists())


@override_settings(**LOCAL)
class CorrectionConcurrencyTests(CorrectionFixtures, TransactionTestCase):
    serialized_rollback = True
    def setUp(self):
        self.setup_correction()

    def race(self, calls):
        barrier = Barrier(2)
        def run(call):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                call()
                return "ok"
            except ValidationError:
                return "conflict"
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(run, calls))

    def test_parallel_same_request_is_applied_once(self):
        token = uuid.uuid4()
        self.assertEqual(self.race([lambda: self.correction(token=token)]*2), ["ok", "ok"])
        self.assertEqual(OutcomeCorrection.objects.count(), 1)
        self.assertEqual(AccrualAdjustment.objects.count(), 1)
        self.assertEqual(booking_balance(self.booking.pk), 0)

    def test_parallel_different_decisions_have_one_winner(self):
        self.assertCountEqual(self.race([lambda: self.correction(), lambda: self.correction("student_no_show")]), ["ok", "conflict"])
        self.assertEqual(OutcomeCorrection.objects.count(), 1)

    def test_rebooking_and_recharging_cannot_use_the_same_credit(self):
        self.correction()
        slot = publish_slot(self.teacher, self.starts + timedelta(days=2), 50)
        results = self.race([lambda: self.correction("completed", revision=2),
            lambda: book_slot(self.student, self.credit.pk, slot.pk, uuid.uuid4())])
        self.assertCountEqual(results, ["ok", "conflict"])
        self.credit.refresh_from_db()
        self.assertIn(self.credit.status, {"reserved", "consumed"})
        self.assertEqual(booking_balance(self.booking.pk), Decimal("7.125") if self.credit.status == "consumed" else 0)
