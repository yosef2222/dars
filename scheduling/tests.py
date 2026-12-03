import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, close_old_connections, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import GuardianLink, StudentProfile, TeacherProfile
from catalog.services import save_offering
from contracts.models import Contract
from contracts.services import activate_contract, agree_contract, end_contract, record_signed_copy
from payments.models import CreditEntry, LessonCredit
from payments.services import reconcile_order, simulate_payment
from payments.tests import PurchaseFixtures
from teachers.services import own_application
from .forms import AvailabilityForm
from .models import AvailabilitySlot, Booking, BookingEvent
from .services import available_slots, book_slot, cancel_booking, managed_credits, publish_slot, visible_bookings, withdraw_slot


class ScheduleFixtures(PurchaseFixtures):
    def setup_schedule(self):
        self.setup_purchase()
        self.starts = (timezone.now() + timedelta(days=3)).replace(second=0, microsecond=0)
        self.credit = self.paid_credit()
        self.slot = publish_slot(self.teacher, self.starts, 50)

    def paid_credit(self, actor=None, student=None):
        order = self.order(actor=actor, student=student)
        simulate_payment(actor or self.student, order.pk, "approved")
        return LessonCredit.objects.get(order=order)

    def book(self, actor=None, credit=None, slot=None, token=None):
        return book_slot(actor or self.student, (credit or self.credit).pk, (slot or self.slot).pk, token or uuid.uuid4())

    def second_teacher(self):
        first_teacher, first_application = self.teacher, self.application
        self.teacher = self.make_user("teacher-two@example.test", "teacher_candidate")
        TeacherProfile.objects.create(user=self.teacher)
        self.application = own_application(self.teacher)
        self.approve_application()
        contract = self.agreement()
        agree_contract(self.teacher, contract.pk)
        record_signed_copy(self.reviewer, contract.pk, self.checked_pdf())
        activate_contract(self.reviewer, contract.pk)
        second = self.teacher
        self.teacher, self.application = first_teacher, first_application
        return second

    def credit_with(self, teacher):
        offering = save_offering(self.reviewer, {"teacher": teacher, "program": self.program, "price": Decimal("12.345"), "published": True})
        original = self.offering
        self.offering = offering
        credit = self.paid_credit()
        self.offering = original
        return credit


@override_settings(DEBUG=True, PAYMENTS_MODE="demo")
class SchedulingTests(ScheduleFixtures, TestCase):
    def setUp(self):
        self.setup_schedule()

    def test_complete_http_booking_and_duplicate_post(self):
        self.client.force_login(self.student)
        url = reverse("book_lesson", args=[self.credit.pk])
        response = self.client.get(url)
        token = response.context["form"].initial["request_token"]
        data = {"slot": self.slot.pk, "request_token": token, "teacher_fee": "1000.000", "student": self.teacher.pk}
        response = self.client.post(url, data)
        booking = Booking.objects.get()
        self.assertRedirects(response, reverse("booking_detail", args=[booking.pk]))
        self.assertEqual(booking.teacher_fee, Decimal("7.125"))
        self.assertEqual(booking.student, self.student)
        self.assertRedirects(self.client.post(url, data), reverse("booking_detail", args=[booking.pk]))
        self.credit.refresh_from_db()
        self.assertEqual(self.credit.status, "reserved")
        self.assertEqual(CreditEntry.objects.filter(action="reserve").count(), 1)
        self.assertContains(self.client.get(reverse("schedule")), "Mathematics foundations")
        self.assertContains(self.client.get(reverse("booking_detail", args=[booking.pk])), "Asia/Muscat")

    def test_repeat_service_and_payment_do_not_duplicate_or_release_reserve(self):
        token = uuid.uuid4()
        booking = self.book(token=token)
        self.assertEqual(self.book(token=token).pk, booking.pk)
        self.assertTrue(reconcile_order(self.student, self.credit.order_id))
        self.credit.refresh_from_db()
        self.assertEqual(self.credit.status, "reserved")
        self.assertEqual(Booking.objects.count(), 1)
        self.assertEqual(BookingEvent.objects.count(), 1)

    def test_slot_is_removed_from_free_choices_after_booking(self):
        self.assertTrue(available_slots(self.credit).filter(pk=self.slot.pk).exists())
        self.book()
        self.assertFalse(available_slots(self.credit).filter(pk=self.slot.pk).exists())

    def test_availability_pagination_keeps_later_slots_accessible(self):
        start = self.starts + timedelta(days=10)
        AvailabilitySlot.objects.bulk_create([AvailabilitySlot(teacher=self.teacher, starts_at=start + timedelta(hours=index), ends_at=start + timedelta(hours=index, minutes=50), lesson_minutes=50) for index in range(51)])
        self.client.force_login(self.teacher)
        response = self.client.get(reverse("teacher_availability"), {"page": 2})
        self.assertEqual(len(response.context["slots"]), 2)
        self.assertContains(response, "Previous page")
        self.assertEqual(response.context["slots"].paginator.count, 52)

    def test_teacher_cannot_publish_overlaps_but_adjacent_slots_are_valid(self):
        with self.assertRaises(ValidationError):
            publish_slot(self.teacher, self.starts + timedelta(minutes=25), 50)
        next_slot = publish_slot(self.teacher, self.slot.ends_at, 50)
        self.assertEqual(next_slot.starts_at, self.slot.ends_at)
        with self.assertRaises(IntegrityError), transaction.atomic():
            AvailabilitySlot.objects.create(teacher=self.teacher, starts_at=self.starts + timedelta(minutes=1), ends_at=self.slot.ends_at, lesson_minutes=49)

    def test_only_teacher_can_publish_own_times(self):
        for actor in (self.student, self.reviewer):
            with self.assertRaises(PermissionDenied):
                publish_slot(actor, self.starts + timedelta(days=1), 50)
        self.client.force_login(self.teacher)
        local = timezone.localtime(self.starts + timedelta(days=1), ZoneInfo("Asia/Muscat"))
        response = self.client.post(reverse("teacher_availability"), {"starts_at": local.strftime("%Y-%m-%dT%H:%M"), "lesson_minutes": 50, "teacher": self.student.pk})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(AvailabilitySlot.objects.exclude(teacher=self.teacher).exists())

    def test_start_limits_naive_time_and_duration_are_rejected(self):
        for starts in (timezone.now() + timedelta(minutes=30), timezone.now() + timedelta(days=91), self.starts.replace(tzinfo=None)):
            with self.assertRaises(ValidationError):
                publish_slot(self.teacher, starts, 50)
        for minutes in (0, 181, 25):
            with self.assertRaises(ValidationError):
                publish_slot(self.teacher, self.starts + timedelta(days=1), minutes)

    def test_contract_must_cover_future_lesson_date(self):
        contract = Contract.objects.get(teacher=self.teacher, status="active")
        contract.ends_on = timezone.now().astimezone(ZoneInfo("Asia/Muscat")).date() + timedelta(days=1)
        contract.save()
        self.assertFalse(available_slots(self.credit).exists())
        with self.assertRaises(ValidationError):
            self.book()
        self.credit.refresh_from_db()
        self.assertEqual(self.credit.status, "available")

    def test_ended_contract_or_blocked_teacher_prevents_booking(self):
        end_contract(self.reviewer, Contract.objects.get(teacher=self.teacher, status="active").pk, "End cooperation")
        with self.assertRaises(ValidationError):
            self.book()
        self.assertFalse(Booking.objects.exists())

    def test_wrong_teacher_slot_and_wrong_duration_are_rejected(self):
        other = self.second_teacher()
        slot = publish_slot(other, self.starts, 50)
        with self.assertRaises(ValidationError):
            self.book(slot=slot)
        AvailabilitySlot.objects.filter(pk=self.slot.pk).update(lesson_minutes=25)
        with self.assertRaises(ValidationError):
            self.book()

    def test_only_available_paid_credits_can_be_reserved(self):
        for state in ("reserved", "consumed", "refunded"):
            LessonCredit.objects.filter(pk=self.credit.pk).update(status=state)
            with self.assertRaises(ValidationError):
                self.book()
        LessonCredit.objects.filter(pk=self.credit.pk).update(status="available")
        self.credit.order.status = "pending"
        self.credit.order.save()
        with self.assertRaises(ValidationError):
            self.book()

    def test_student_cannot_overlap_lessons_with_different_teachers(self):
        self.book()
        other = self.second_teacher()
        slot = publish_slot(other, self.starts + timedelta(minutes=20), 50)
        credit = self.credit_with(other)
        self.assertFalse(available_slots(credit).filter(pk=slot.pk).exists())
        with self.assertRaises(ValidationError):
            self.book(credit=credit, slot=slot)

    def test_one_credit_cannot_reserve_two_slots(self):
        self.book()
        slot = publish_slot(self.teacher, self.slot.ends_at, 50)
        with self.assertRaises(ValidationError):
            self.book(slot=slot)
        self.assertEqual(Booking.objects.count(), 1)

    def test_adjacent_bookings_are_allowed(self):
        first = self.book()
        slot = publish_slot(self.teacher, self.slot.ends_at, 50)
        credit = self.paid_credit()
        second = self.book(slot=slot, credit=credit)
        self.assertEqual(first.ends_at, second.starts_at)
        self.assertEqual(Booking.objects.filter(status="confirmed").count(), 2)

    def test_multi_role_user_cannot_learn_and_teach_at_the_same_time(self):
        # The two DB exclusions cover each role. User locks and this service cover
        # a person switching roles across two different lessons.
        from django.contrib.auth.models import Group
        self.teacher.groups.add(Group.objects.get(name="student"))
        StudentProfile.objects.create(user=self.teacher)
        other = self.second_teacher()
        original = self.offering
        self.offering = save_offering(self.reviewer, {"teacher": other, "program": self.program, "price": Decimal("12.345"), "published": True})
        learning_credit = self.paid_credit(actor=self.teacher, student=self.teacher)
        self.offering = original
        self.book()
        slot = publish_slot(other, self.starts, 50)
        with self.assertRaises(ValidationError):
            self.book(actor=self.teacher, credit=learning_credit, slot=slot)

    def test_early_cancel_releases_once_and_allows_rebooking(self):
        booking = self.book()
        cancel_booking(self.student, booking.pk, "Change of plans")
        cancel_booking(self.student, booking.pk, "Repeated submission")
        self.credit.refresh_from_db()
        booking.refresh_from_db()
        self.assertEqual(booking.status, "cancelled_early")
        self.assertEqual(self.credit.status, "available")
        self.assertEqual(CreditEntry.objects.filter(action="release").count(), 1)
        self.assertTrue(available_slots(self.credit).filter(pk=self.slot.pk).exists())
        replacement = self.book()
        self.assertNotEqual(replacement.pk, booking.pk)
        self.assertEqual(Booking.objects.filter(status="confirmed").count(), 1)

    def test_exact_24_hour_boundary_is_early_cancellation(self):
        booking = self.book()
        with patch("scheduling.services.timezone.now", return_value=booking.starts_at - timedelta(hours=24)):
            cancel_booking(self.student, booking.pk, "Boundary")
        booking.refresh_from_db()
        self.assertEqual(booking.status, "cancelled_early")

    def test_late_cancel_records_request_and_keeps_reserve(self):
        booking = self.book()
        with patch("scheduling.services.timezone.now", return_value=booking.starts_at - timedelta(hours=23)):
            cancel_booking(self.student, booking.pk, "Unable to attend")
            cancel_booking(self.student, booking.pk, "Repeated")
        booking.refresh_from_db()
        self.credit.refresh_from_db()
        self.assertEqual(booking.status, "confirmed")
        self.assertEqual(self.credit.status, "reserved")
        self.assertIsNotNone(booking.cancellation_requested_at)
        self.assertEqual(BookingEvent.objects.filter(action="cancellation_requested").count(), 1)
        self.assertFalse(CreditEntry.objects.filter(action="release").exists())

    def test_teacher_cancellation_releases_credit_and_withdraws_slot(self):
        booking = self.book()
        cancel_booking(self.teacher, booking.pk, "Teacher unavailable")
        booking.refresh_from_db()
        self.credit.refresh_from_db()
        self.slot.refresh_from_db()
        self.assertEqual(booking.status, "cancelled_by_teacher")
        self.assertEqual(self.credit.status, "available")
        self.assertIsNotNone(self.slot.withdrawn_at)

    def test_started_lesson_cannot_be_cancelled_or_automatically_consumed(self):
        booking = self.book()
        with patch("scheduling.services.timezone.now", return_value=booking.starts_at):
            for actor in (self.student, self.teacher):
                with self.assertRaises(ValidationError):
                    cancel_booking(actor, booking.pk, "Too late")
        self.credit.refresh_from_db()
        self.assertEqual(self.credit.status, "reserved")

    def test_withdraw_own_free_slot_but_not_booked_or_foreign_slot(self):
        with self.assertRaises(PermissionDenied):
            withdraw_slot(self.student, self.slot.pk)
        withdraw_slot(self.teacher, self.slot.pk)
        self.assertFalse(available_slots(self.credit).exists())
        with self.assertRaises(ValidationError):
            self.book()
        slot = publish_slot(self.teacher, self.starts, 50)
        self.book(slot=slot)
        with self.assertRaises(ValidationError):
            withdraw_slot(self.teacher, slot.pk)

    def test_parent_books_only_currently_linked_students(self):
        parent = self.make_user("parent@example.test", "guardian")
        self.assertFalse(managed_credits(parent).exists())
        with self.assertRaises(PermissionDenied):
            self.book(actor=parent)
        link = GuardianLink.objects.create(guardian=parent, student=self.student)
        booking = self.book(actor=parent)
        self.assertTrue(visible_bookings(parent).filter(pk=booking.pk).exists())
        link.delete()
        self.assertFalse(visible_bookings(parent).exists())
        with self.assertRaises(PermissionDenied):
            cancel_booking(parent, booking.pk, "No longer connected")

    def test_foreign_booking_and_credit_are_hidden_even_from_unrelated_reviewer(self):
        booking = self.book()
        self.client.force_login(self.reviewer)
        for name, args in (("booking_detail", [booking.pk]), ("book_lesson", [self.credit.pk])):
            self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 404)
        self.assertEqual(self.client.post(reverse("cancel_booking", args=[booking.pk]), {"reason": "Not mine"}).status_code, 404)
        with self.assertRaises(PermissionDenied):
            self.book(actor=self.reviewer)

    def test_fee_snapshot_survives_contract_change_and_is_private(self):
        booking = self.book()
        Contract.objects.filter(pk=booking.contract_id).update(rate_per_lesson=Decimal("20.000"))
        booking.refresh_from_db()
        self.assertEqual(booking.teacher_fee, Decimal("7.125"))
        self.client.force_login(self.student)
        self.assertNotContains(self.client.get(reverse("booking_detail", args=[booking.pk])), "7.125")
        self.client.force_login(self.teacher)
        self.assertContains(self.client.get(reverse("booking_detail", args=[booking.pk])), "7.125")

    def test_time_zone_conversion_and_dst_invalid_times(self):
        naive = "2026-11-05T17:30"
        with timezone.override("Asia/Muscat"):
            form = AvailabilityForm({"starts_at": naive, "lesson_minutes": 50})
            self.assertTrue(form.is_valid())
            self.assertEqual(form.cleaned_data["starts_at"].astimezone(ZoneInfo("UTC")).hour, 13)
        with timezone.override("America/New_York"):
            for value in ("2026-03-08T02:30", "2026-11-01T01:30"):
                form = AvailabilityForm({"starts_at": value, "lesson_minutes": 50})
                self.assertFalse(form.is_valid())
        self.client.force_login(self.student)
        self.student.timezone = "Asia/Tomsk"
        self.student.save()
        booking = self.book()
        response = self.client.get(reverse("booking_detail", args=[booking.pk]))
        self.assertContains(response, "Asia/Tomsk")
        self.assertContains(response, timezone.localtime(booking.starts_at, ZoneInfo("Asia/Tomsk")).strftime("%H:%M"))

    def test_duration_is_elapsed_time_across_daylight_saving_change(self):
        # This scenario freezes time before the DST boundary; its agreement must
        # start by that frozen date rather than depend on the actual test date.
        Contract.objects.filter(teacher=self.teacher, status="active").update(lesson_minutes=180, starts_on=datetime(2026, 10, 17).date())
        start = datetime(2026, 11, 1, 0, 30, tzinfo=ZoneInfo("America/New_York"))
        with patch("scheduling.services.timezone.now", return_value=datetime(2026, 10, 17, tzinfo=ZoneInfo("UTC"))):
            slot = publish_slot(self.teacher, start, 180)
        slot.refresh_from_db()
        self.assertEqual(slot.ends_at - slot.starts_at, timedelta(minutes=180))
        self.assertEqual(timezone.localtime(slot.ends_at, ZoneInfo("America/New_York")).hour, 2)

    def test_atomic_reservation_and_cancellation_rollback_on_ledger_failure(self):
        with patch("scheduling.services.CreditEntry.objects.create", side_effect=RuntimeError("database failure")):
            with self.assertRaises(RuntimeError):
                self.book()
        self.credit.refresh_from_db()
        self.assertEqual(self.credit.status, "available")
        self.assertFalse(Booking.objects.exists())
        booking = self.book()
        with patch("scheduling.services.CreditEntry.objects.get_or_create", side_effect=RuntimeError("database failure")):
            with self.assertRaises(RuntimeError):
                cancel_booking(self.student, booking.pk, "Rollback")
        self.credit.refresh_from_db()
        booking.refresh_from_db()
        self.assertEqual(self.credit.status, "reserved")
        self.assertEqual(booking.status, "confirmed")

    def test_csrf_and_get_do_not_change_bookings(self):
        self.client.force_login(self.student)
        self.client.get(reverse("book_lesson", args=[self.credit.pk]), {"slot": self.slot.pk})
        self.assertFalse(Booking.objects.exists())
        booking = self.book()
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.student)
        self.assertEqual(client.post(reverse("cancel_booking", args=[booking.pk]), {"reason": "No token"}).status_code, 403)
        self.assertEqual(client.get(reverse("cancel_booking", args=[booking.pk])).status_code, 405)

    def test_production_rejects_demo_credit_booking(self):
        with override_settings(DEBUG=False):
            with self.assertRaises(ValidationError):
                self.book()
        self.assertFalse(Booking.objects.exists())

    def test_both_languages_show_schedule_and_localized_booking(self):
        booking = self.book()
        self.client.force_login(self.student)
        for lang, direction, label in (("en", "ltr", "My schedule"), ("ar", "rtl", "جدولي")):
            self.client.cookies["django_language"] = lang
            response = self.client.get(reverse("schedule"))
            self.assertContains(response, f'dir="{direction}"')
            self.assertContains(response, label)
            self.assertContains(self.client.get(reverse("booking_detail", args=[booking.pk])), "Asia/Muscat")

    def test_database_rejects_teacher_and_student_overlaps_without_service(self):
        first = self.book()
        credit2 = self.paid_credit()
        # Withdrawn slots are retained in history; DB booking constraints are independent.
        slot2 = AvailabilitySlot.objects.create(teacher=self.teacher, starts_at=self.starts + timedelta(minutes=10), ends_at=self.starts + timedelta(minutes=60), lesson_minutes=50, withdrawn_at=timezone.now())
        def raw(**changes):
            fields = {"request_token": uuid.uuid4(), "slot": slot2, "credit": credit2, "teacher": self.teacher, "student": self.student, "booked_by": self.student,
                "starts_at": slot2.starts_at, "ends_at": slot2.ends_at, "lesson_minutes": 50, "contract": first.contract, "teacher_fee": first.teacher_fee, "currency": "OMR", "is_demo": True}
            fields.update(changes)
            return Booking.objects.create(**fields)
        with self.assertRaises(IntegrityError) as raised, transaction.atomic():
            raw()
        self.assertIn(raised.exception.__cause__.diag.constraint_name, {"teacher_bookings_no_overlap", "student_bookings_no_overlap"})
        other = self.make_user("rawteacher@example.test", "teacher")
        with self.assertRaises(IntegrityError) as raised, transaction.atomic():
            raw(teacher=other)
        self.assertEqual(raised.exception.__cause__.diag.constraint_name, "student_bookings_no_overlap")


@override_settings(DEBUG=True, PAYMENTS_MODE="demo")
class BookingConcurrencyTests(ScheduleFixtures, TransactionTestCase):
    serialized_rollback = True

    def setUp(self):
        self.setup_schedule()

    def parallel(self, actions):
        barrier = Barrier(2)
        def run(action):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                try:
                    return str(action().pk)
                except ValidationError:
                    return "conflict"
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(run, actions))

    def test_two_students_contend_for_one_slot(self):
        other = self.make_user("student-two@example.test", "student")
        StudentProfile.objects.create(user=other)
        second_credit = self.paid_credit(actor=other, student=other)
        result = self.parallel([lambda: self.book(), lambda: self.book(actor=other, credit=second_credit)])
        self.assertEqual(result.count("conflict"), 1)
        self.assertEqual(Booking.objects.filter(status="confirmed").count(), 1)
        self.assertEqual(LessonCredit.objects.filter(status="reserved").count(), 1)
        self.assertEqual(CreditEntry.objects.filter(action="reserve").count(), 1)

    def test_one_credit_cannot_be_used_by_two_concurrent_bookings(self):
        second_slot = publish_slot(self.teacher, self.slot.ends_at, 50)
        result = self.parallel([lambda: self.book(), lambda: self.book(slot=second_slot)])
        self.assertEqual(result.count("conflict"), 1)
        self.assertEqual(Booking.objects.count(), 1)

    def test_duplicate_requests_return_same_booking(self):
        token = uuid.uuid4()
        result = self.parallel([lambda: self.book(token=token), lambda: self.book(token=token)])
        self.assertEqual(result[0], result[1])
        self.assertNotIn("conflict", result)
        self.assertEqual(BookingEvent.objects.count(), 1)

    def test_parallel_cancellations_release_credit_once(self):
        booking = self.book()
        result = self.parallel([lambda: cancel_booking(self.student, booking.pk, "Cancel once"), lambda: cancel_booking(self.teacher, booking.pk, "Concurrent cancel")])
        self.assertNotIn("conflict", result)
        self.assertEqual(CreditEntry.objects.filter(action="release").count(), 1)
        self.credit.refresh_from_db()
        self.assertEqual(self.credit.status, "available")

    def test_two_teachers_cannot_concurrently_book_the_same_student(self):
        other = self.second_teacher()
        credit = self.credit_with(other)
        slot = publish_slot(other, self.starts, 50)
        result = self.parallel([lambda: self.book(), lambda: self.book(credit=credit, slot=slot)])
        self.assertEqual(result.count("conflict"), 1)
        self.assertEqual(Booking.objects.filter(status="confirmed").count(), 1)
