import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, close_old_connections, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import GuardianLink
from catalog.models import Program, TeacherOffering
from catalog.services import public_offerings
from classroom.tests import LOCAL
from lessons.services import act
from lessons.tests import OutcomeFixtures
from scheduling.services import publish_slot
from scheduling.models import Booking
from .models import Review, ReviewEvent, ReviewReport
from .services import moderate, public_reviews, report, resolve_report, submit, with_ratings


class ReviewFixtures(OutcomeFixtures):
    def setup_review(self):
        self.setup_outcome()
        self.proposal()
        act(self.student, self.booking.pk, "confirm", 1)

    def write_review(self, rating=5, text="The explanations were clear. شرح واضح."):
        return submit(self.student, self.booking.pk, rating, text)

    def publish(self, item, note="No private details or abusive content."):
        return moderate(self.reviewer, item.pk, "published", item.revision, note)

    def another_completed(self):
        self.credit = self.paid_credit()
        self.slot = publish_slot(self.teacher, self.starts + timedelta(days=Booking.objects.count() + 2), 50)
        self.booking = self.book()
        self.end_lesson()
        self.proposal()
        act(self.student, self.booking.pk, "confirm", 1)


@override_settings(**LOCAL)
class ReviewTests(ReviewFixtures, TestCase):
    def setUp(self):
        self.setup_review()
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"

    def test_submit_repeat_and_replacement(self):
        item = self.write_review()
        self.assertEqual(item.status, "pending")
        self.assertFalse(public_reviews().exists())
        self.assertEqual(self.write_review().pk, item.pk)
        with self.assertRaises(ValidationError):
            self.write_review(rating=1)
        self.assertEqual(Review.objects.count(), 1)
        self.assertEqual(ReviewEvent.objects.count(), 1)

    def test_rating_and_text_validation_and_database_range(self):
        for value in (0, 6, True, "5", 2.5, None):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                self.write_review(value)
        for text in (" ", "a" * 2001, None):
            with self.assertRaises(ValidationError):
                self.write_review(text=text)
        item = self.write_review()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Review.objects.filter(pk=item.pk).update(rating=6)

    def test_only_actual_active_student_can_submit(self):
        parent = self.make_user("review-parent@example.test", "guardian")
        GuardianLink.objects.create(guardian=parent, student=self.student)
        outsider = self.make_user("other-reviewer@example.test", "student")
        for actor in (parent, outsider, self.teacher, self.support, self.reviewer, AnonymousUser()):
            with self.subTest(actor=str(actor)), self.assertRaises(PermissionDenied):
                submit(actor, self.booking.pk, 5, "A review.")
        from accounts.models import User
        User.objects.filter(pk=self.student.pk).update(is_active=False)
        with self.assertRaises(PermissionDenied):
            self.write_review()

    def test_absence_dispute_or_unsettled_credit_is_not_reviewable(self):
        from scheduling.models import Booking
        for status in ("confirmed", "teacher_no_show", "student_no_show", "cancelled_late", "technical_cancelled"):
            Booking.objects.filter(pk=self.booking.pk).update(status=status)
            with self.assertRaises(ValidationError):
                self.write_review()
        Booking.objects.filter(pk=self.booking.pk).update(status="completed")
        from payments.models import LessonCredit
        LessonCredit.objects.filter(pk=self.credit.pk).update(status="reserved")
        with self.assertRaises(ValidationError):
            self.write_review()

    def test_moderation_preserves_text_score_and_audits(self):
        item = self.write_review(rating=2, text="I needed more examples. أحتاج إلى أمثلة أكثر.")
        self.publish(item)
        self.publish(item)
        item.refresh_from_db()
        self.assertEqual(item.revision, 1)
        moderate(self.reviewer, item.pk, "hidden", 1, "Contact details need support review.")
        item.refresh_from_db()
        self.assertEqual(item.rating, 2)
        self.assertIn("I needed more examples", item.text)
        self.assertFalse(public_reviews().exists())
        self.assertEqual(list(item.events.values_list("action", flat=True)), ["submitted", "published", "hidden"])
        self.publish(item)
        self.assertTrue(public_reviews().exists())

    def test_stale_moderation_and_self_moderation_are_rejected(self):
        item = self.write_review()
        self.publish(item)
        with self.assertRaises(ValidationError):
            moderate(self.reviewer, item.pk, "hidden", 0, "Different decision.")
        for actor in (self.student, self.teacher, self.support):
            with self.assertRaises(PermissionDenied):
                moderate(actor, item.pk, "hidden", 1, "Reason.")
        self.teacher.groups.add(self.reviewer.groups.get(name="administrator"))
        with self.assertRaises(PermissionDenied):
            moderate(self.teacher, item.pk, "hidden", 1, "My own feedback.")

    def test_real_and_demo_aggregates_and_multiple_offerings(self):
        demo = self.write_review(5)
        self.publish(demo)
        self.another_completed()
        real = self.write_review(1)
        Review.objects.filter(pk=real.pk).update(is_demo=False)
        self.publish(real)
        program = Program.objects.create(subject=self.subject, slug="another-program", name_en="More mathematics", name_ar="رياضيات إضافية", duration_minutes=50, description_en="More", description_ar="المزيد")
        TeacherOffering.objects.create(teacher=self.teacher, program=program, price="12.345", currency="OMR", published=True)
        offerings = list(with_ratings(public_offerings()))
        self.assertEqual(len(offerings), 2)
        for offering in offerings:
            self.assertEqual(offering.rating_count, 1)
            self.assertEqual(offering.rating_average, 1)
            self.assertEqual(offering.demo_rating_count, 1)
            self.assertEqual(offering.demo_rating_average, 5)
        real.refresh_from_db()
        moderate(self.reviewer, real.pk, "hidden", real.revision, "Checking private information.")
        self.assertEqual(with_ratings(public_offerings()).first().rating_count, 0)
        with override_settings(DEBUG=False):
            self.assertFalse(public_reviews().exists())
            self.assertFalse(hasattr(with_ratings(public_offerings()).first(), "demo_rating_count"))
            with self.assertRaises(ValidationError):
                report(self.student, demo.pk, "Demo is disabled.")

    def test_public_profile_escapes_text_and_never_shows_learner_identity(self):
        self.student.full_name = "PRIVATE LEARNER NAME"
        self.student.save(update_fields=["full_name"])
        item = self.write_review(text='<script>alert("x")</script> شرح <img src=x onerror=alert(1)>')
        self.publish(item)
        response = self.client.get(reverse("public_teacher", args=[self.teacher.pk]))
        self.assertContains(response, "&lt;script&gt;")
        self.assertNotContains(response, '<script>alert("x")')
        self.assertNotContains(response, self.student.email)
        self.assertNotContains(response, self.student.full_name)
        self.assertNotContains(response, str(self.booking.pk))
        self.assertContains(response, "Verified learner")
        self.assertContains(response, "Demo rating")
        moderate(self.reviewer, item.pk, "hidden", 1, "Private details.")
        self.assertNotContains(self.client.get(reverse("public_teacher", args=[self.teacher.pk])), "&lt;script&gt;")

    def test_http_submission_csrf_and_ownership(self):
        url = reverse("write_review", args=[self.booking.pk])
        self.client.force_login(self.student)
        self.assertContains(self.client.get(url), "How was your lesson?")
        response = self.client.post(url, {"rating": 4, "text": "Useful exercises.", "status": "published", "teacher": self.student.pk})
        self.assertRedirects(response, url)
        self.assertEqual(Review.objects.get().status, "pending")
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get(url).status_code, 404)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.student)
        self.assertEqual(strict.post(url, {"rating": 5, "text": "test"}).status_code, 403)
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(reverse("review_moderation")).status_code, 403)

    def test_arabic_pages_and_status_filter(self):
        item = self.write_review()
        self.publish(item)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "ar"
        self.assertContains(self.client.get(reverse("public_teacher", args=[self.teacher.pk])), 'dir="rtl"')
        self.client.force_login(self.reviewer)
        self.assertContains(self.client.get(reverse("review_moderation"), {"status": "published"}), "5 / 5")
        self.assertEqual(self.client.get(reverse("review_moderation"), {"status": "fake"}).status_code, 404)

    def test_public_reviews_are_paginated(self):
        for index in range(11):
            if index:
                self.another_completed()
            self.publish(self.write_review(text=f"Feedback number {index}"))
        url = reverse("public_teacher", args=[self.teacher.pk])
        first = self.client.get(url)
        second = self.client.get(url, {"page": 2})
        self.assertEqual(first.context["reviews"].paginator.count, 11)
        self.assertEqual(len(first.context["reviews"]), 10)
        self.assertEqual(len(second.context["reviews"]), 1)
        self.assertContains(first, "Next page")

    def test_report_daily_limit_and_safe_retries(self):
        item = self.write_review()
        self.publish(item)
        first = report(self.teacher, item.pk, "Check the first review.")
        for index in range(4):
            self.another_completed()
            item = self.write_review(text=f"Another review {index}")
            self.publish(item)
            report(self.teacher, item.pk, "Please check.")
        self.another_completed()
        item = self.write_review()
        self.publish(item)
        with self.assertRaises(ValidationError):
            report(self.teacher, item.pk, "The sixth report in 24 hours.")
        self.assertEqual(report(self.teacher, first.review_id, "Repeated").pk, first.pk)


    def test_report_does_not_hide_or_change_score_and_support_response(self):
        item = self.write_review(2)
        self.publish(item)
        complaint = report(self.teacher, item.pk, "Please check this feedback.")
        self.assertEqual(report(self.teacher, item.pk, "Repeated request").pk, complaint.pk)
        item.refresh_from_db(); self.assertEqual(item.status, "published")
        resolve_report(self.support, complaint.pk, "The rating describes the learner experience. It remains published.")
        item.refresh_from_db(); self.assertEqual(item.rating, 2)
        self.assertEqual(item.status, "published")
        with self.assertRaises(PermissionDenied):
            resolve_report(self.teacher, complaint.pk, "Close my complaint.")
        with self.assertRaises(ValidationError):
            resolve_report(self.support, complaint.pk, "A different response.")

    def test_private_report_access_and_unpublished_review_confidentiality(self):
        item = self.write_review()
        outsider = self.make_user("report-outsider@example.test", "student")
        with self.assertRaises(PermissionDenied):
            report(outsider, item.pk, "Guessing a private review identifier.")
        complaint = report(self.student, item.pk, "A question about my submission.")
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(reverse("review_report_detail", args=[complaint.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("report_review", args=[item.pk])).status_code, 404)
        self.client.force_login(self.support)
        self.assertEqual(self.client.get(reverse("review_report_detail", args=[complaint.pk])).status_code, 200)
        self.assertEqual(self.client.post(reverse("review_moderation_detail", args=[item.pk]), {"decision": "published", "revision": 0, "note": "test"}).status_code, 403)


@override_settings(**LOCAL)
class ReviewConcurrencyTests(ReviewFixtures, TransactionTestCase):
    serialized_rollback = True

    def setUp(self):
        self.setup_review()

    def parallel(self, functions):
        barrier = Barrier(2)
        def run(function):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                function()
                return "ok"
            except ValidationError:
                return "conflict"
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(run, functions))

    def test_parallel_submissions_create_one_review(self):
        self.assertEqual(self.parallel([self.write_review, self.write_review]), ["ok", "ok"])
        self.assertEqual(Review.objects.count(), 1)
        self.assertEqual(ReviewEvent.objects.count(), 1)

    def test_parallel_opposite_publication_decisions_have_one_winner(self):
        item = self.write_review()
        self.assertCountEqual(self.parallel([
            lambda: moderate(self.reviewer, item.pk, "published", 0, "Approved."),
            lambda: moderate(self.reviewer, item.pk, "hidden", 0, "Needs review.")]), ["ok", "conflict"])
        item.refresh_from_db()
        self.assertEqual(ReviewEvent.objects.count(), 2)
        self.assertEqual(public_reviews().count(), int(item.status == "published"))

    def test_parallel_reports_create_one_case(self):
        item = self.write_review()
        self.publish(item)
        self.assertEqual(self.parallel([lambda: report(self.teacher, item.pk, "Check."), lambda: report(self.teacher, item.pk, "Check.")]), ["ok", "ok"])
        self.assertEqual(ReviewReport.objects.count(), 1)


@override_settings(**LOCAL, RECORDING_MODE="disabled")
class ReviewSeedTests(TestCase):
    def test_reseed_preserves_written_reviews_moderation_and_support_decisions(self):
        import io
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from django.core.management import call_command
        from accounts.models import User
        from lessons.models import TeacherAccrual
        from payments.models import CreditEntry
        from scheduling.models import Booking
        with tempfile.TemporaryDirectory(prefix="dars-review-seed-") as folder:
            root = Path(folder)
            storage = {**settings.STORAGES, "private": {"BACKEND": "django.core.files.storage.FileSystemStorage", "OPTIONS": {"location": root / "private"}}}
            with patch("classroom.management.commands.seed_manual_demo.demo_folder", return_value=root), override_settings(STORAGES=storage):
                call_command("seed_manual_demo", stdout=io.StringIO())
                call_command("seed_review_demo", stdout=io.StringIO())
                data = json.loads((root / "data.json").read_text(encoding="utf-8"))
                student = User.objects.get(pk=data["accounts"]["student"]["id"])
                admin = User.objects.get(pk=data["accounts"]["admin"]["id"])
                support = User.objects.get(pk=data["accounts"]["support"]["id"])
                own = submit(student, data["reviews"]["write"]["booking_id"], 2, "My preserved review.")
                moderate(admin, own.pk, "hidden", 0, "Please contact support about private details.")
                complaint = ReviewReport.objects.get(pk=data["reviews"]["reported"]["report_url"].strip("/").split("/")[-1])
                resolve_report(support, complaint.pk, "The original review is retained.")
                counts = (Booking.objects.count(), Review.objects.count(), ReviewEvent.objects.count(), TeacherAccrual.objects.count(), CreditEntry.objects.count())
                call_command("seed_review_demo", stdout=io.StringIO())
                own.refresh_from_db(); complaint.refresh_from_db()
                self.assertEqual(own.text, "My preserved review.")
                self.assertEqual(own.status, "hidden")
                self.assertEqual(complaint.status, "resolved")
                self.assertEqual(counts, (Booking.objects.count(), Review.objects.count(), ReviewEvent.objects.count(), TeacherAccrual.objects.count(), CreditEntry.objects.count()))
                self.assertTrue((root / "REVIEWS.md").exists())
