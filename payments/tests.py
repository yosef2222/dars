import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import close_old_connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import GuardianLink, StudentProfile
from catalog.models import TeacherOffering
from catalog.services import save_offering
from contracts.services import activate_contract, agree_contract, record_signed_copy
from teachers.testing import WorkflowFixtures
from .models import CreditEntry, DemoSale, LessonCredit, Order, PaymentReceipt
from .providers import demo_notification, signature
from .services import create_order, eligible_students, receive_notification, reconcile_order, simulate_payment


class PurchaseFixtures(WorkflowFixtures):
    def setup_purchase(self):
        self.setup_workflow()
        self.approve_application()
        contract = self.agreement()
        agree_contract(self.teacher, contract.pk)
        record_signed_copy(self.reviewer, contract.pk, self.checked_pdf())
        activate_contract(self.reviewer, contract.pk)
        self.offering = save_offering(self.reviewer, {"teacher": self.teacher, "program": self.program, "price": Decimal("12.345"), "published": True})
        self.student = self.make_user("student@example.test", "student")
        StudentProfile.objects.create(user=self.student)

    def order(self, actor=None, student=None, token=None):
        return create_order(actor or self.student, self.offering.pk, (student or self.student).pk, token or uuid.uuid4())

    def notification(self, order, status="approved", **changes):
        sale = DemoSale.objects.select_related("attempt").get(attempt__order=order)
        sale.status = status
        data = json.loads(demo_notification(sale))
        data.update(changes)
        return json.dumps(data, sort_keys=True).encode()

    def deliver(self, body):
        return receive_notification(body, signature(body))


@override_settings(DEBUG=True, PAYMENTS_MODE="demo")
class PurchaseTests(PurchaseFixtures, TestCase):
    def setUp(self):
        self.setup_purchase()

    def test_complete_http_purchase_and_credit(self):
        self.client.force_login(self.student)
        url = reverse("purchase_checkout", args=[self.offering.pk])
        response = self.client.get(url)
        token = response.context["form"].initial["checkout_token"]
        self.assertContains(response, "TEST MODE")
        self.assertNotContains(response, '<label for="id_checkout_token">')
        response = self.client.post(url, {"student": self.student.pk, "checkout_token": token, "amount": "0.001", "currency": "AED", "status": "paid"})
        order = Order.objects.get()
        self.assertRedirects(response, reverse("purchase_detail", args=[order.pk]))
        self.assertEqual(order.amount, Decimal("12.345"))
        self.assertEqual(order.currency, "OMR")
        self.assertFalse(LessonCredit.objects.exists())
        response = self.client.post(reverse("purchase_simulate", args=[order.pk]), {"outcome": "approved"}, follow=True)
        self.assertContains(response, "One lesson is ready for you")
        self.assertEqual(LessonCredit.objects.get().order, order)
        self.assertEqual(CreditEntry.objects.count(), 1)
        self.assertContains(self.client.get(reverse("purchases")), "Math")

    def test_repeat_checkout_and_notification_grant_once(self):
        token = uuid.uuid4()
        first = self.order(token=token)
        self.assertEqual(self.order(token=token).pk, first.pk)
        body = self.notification(first)
        self.assertTrue(self.deliver(body))
        self.assertTrue(self.deliver(body))
        self.assertTrue(self.deliver(self.notification(first, event_id=str(uuid.uuid4()))))
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(LessonCredit.objects.count(), 1)
        self.assertEqual(CreditEntry.objects.count(), 1)

    def test_failure_rolls_back_payment_credit_and_journal_together(self):
        order = self.order()
        with patch("payments.services.CreditEntry.objects.get_or_create", side_effect=RuntimeError("simulated database failure")):
            with self.assertRaises(RuntimeError):
                self.deliver(self.notification(order))
        order.refresh_from_db()
        self.assertEqual(order.status, "pending")
        self.assertFalse(LessonCredit.objects.exists())
        self.assertFalse(PaymentReceipt.objects.exists())
        self.assertTrue(self.deliver(self.notification(order)))
        self.assertEqual(LessonCredit.objects.count(), 1)

    def test_price_title_duration_and_teacher_name_are_snapshots(self):
        order = self.order()
        TeacherOffering.objects.filter(pk=self.offering.pk).update(price=Decimal("99.999"))
        self.program.name_en = "Renamed"
        self.program.duration_minutes = 25
        self.program.save()
        self.deliver(self.notification(order))
        order.refresh_from_db()
        self.assertEqual(order.amount, Decimal("12.345"))
        self.assertEqual(order.lesson_minutes, 50)
        self.assertNotEqual(order.description_en, "Renamed")

    def test_unsigned_or_malformed_notifications_are_rejected(self):
        order = self.order()
        body = self.notification(order)
        for header in ("", "0" * 64, "é" * 64):
            with self.assertRaises(ValidationError):
                receive_notification(body, header)
        for body in (b"[]", b"{}", b"null", b"not JSON", b"x" * 8193):
            with self.assertRaises(ValidationError):
                self.deliver(body)
        self.assertFalse(PaymentReceipt.objects.exists())
        self.assertFalse(LessonCredit.objects.exists())

    def test_wrong_amount_currency_order_profile_reference_or_provider(self):
        order = self.order()
        for changes in ({"amount": "1.000"}, {"currency": "AED"}, {"order_id": str(uuid.uuid4())}, {"account": "other-account"}, {"reference": "other-payment"}):
            with self.subTest(changes=changes):
                self.assertFalse(self.deliver(self.notification(order, event_id=str(uuid.uuid4()), **changes)))
        for changes in ({"amount": "NaN"}, {"amount": "Infinity"}, {"amount": "12.3451"}, {"provider": "real-bank"}, {"amount": True}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                self.deliver(self.notification(order, **changes))
        self.assertFalse(LessonCredit.objects.exists())
        order.refresh_from_db()
        self.assertEqual(order.status, "pending")

    def test_reused_event_id_with_different_body_does_not_change_result(self):
        order = self.order()
        self.assertTrue(self.deliver(self.notification(order, "declined")))
        self.assertFalse(self.deliver(self.notification(order, "approved")))
        self.assertFalse(LessonCredit.objects.exists())
        self.assertEqual(PaymentReceipt.objects.count(), 1)

    def test_declined_cancelled_and_terminal_conflicts(self):
        for outcome in ("declined", "cancelled"):
            order = self.order()
            simulate_payment(self.student, order.pk, outcome)
            order.refresh_from_db()
            self.assertEqual(order.status, "failed")
            self.assertFalse(self.deliver(self.notification(order, "approved", event_id=str(uuid.uuid4()))))
        self.assertFalse(LessonCredit.objects.exists())

    def test_success_page_query_parameters_do_not_grant_credit(self):
        order = self.order()
        self.client.force_login(self.student)
        response = self.client.get(reverse("purchase_detail", args=[order.pk]), {"status": "paid", "success": 1})
        self.assertContains(response, "Waiting for payment confirmation")
        self.assertFalse(LessonCredit.objects.exists())
        self.assertFalse(reconcile_order(self.student, order.pk))

    def test_reconciliation_recovers_lost_notification(self):
        order = self.order()
        DemoSale.objects.filter(attempt__order=order).update(status="approved", completed_at=timezone.now())
        self.assertFalse(LessonCredit.objects.exists())
        self.assertTrue(reconcile_order(self.student, order.pk))
        self.assertTrue(reconcile_order(self.student, order.pk))
        self.assertEqual(LessonCredit.objects.count(), 1)
        self.assertEqual(PaymentReceipt.objects.get().source, "query")

    def test_guardian_only_purchases_for_confirmed_active_student(self):
        parent = self.make_user("parent@example.test", "guardian")
        with self.assertRaises(PermissionDenied):
            self.order(actor=parent)
        link = GuardianLink.objects.create(guardian=parent, student=self.student)
        order = self.order(actor=parent)
        self.assertEqual(order.purchaser, parent)
        self.assertEqual(order.student, self.student)
        self.client.force_login(self.student)
        url = reverse("purchase_simulate", args=[order.pk])
        self.assertEqual(self.client.post(url, {"outcome": "approved"}).status_code, 404)
        self.assertEqual(self.client.get(reverse("purchase_detail", args=[order.pk])).status_code, 200)
        link.delete()
        with self.assertRaises(PermissionDenied):
            self.order(actor=parent)
        # Historic receipts remain available to their payer even after unlinking.
        self.client.force_login(parent)
        self.assertEqual(self.client.get(reverse("purchase_detail", args=[order.pk])).status_code, 200)

    def test_privileged_role_does_not_bypass_learner_relationship(self):
        self.reviewer.is_superuser = True
        self.reviewer.save()
        self.assertFalse(eligible_students(self.reviewer).exists())
        with self.assertRaises(PermissionDenied):
            self.order(actor=self.reviewer)
        self.student.is_active = False
        self.student.save()
        self.assertFalse(eligible_students(self.student).exists())

    def test_ownership_and_foreign_checkout_token(self):
        order = self.order()
        other = self.make_user("other@example.test", "student")
        StudentProfile.objects.create(user=other)
        with self.assertRaises(PermissionDenied):
            self.order(actor=other, student=other, token=order.checkout_token)
        self.client.force_login(other)
        for name in ("purchase_detail", "purchase_simulate", "purchase_reconcile"):
            url = reverse(name, args=[order.pk])
            response = self.client.get(url) if name == "purchase_detail" else self.client.post(url, {"outcome": "approved"})
            self.assertEqual(response.status_code, 404)
        self.assertFalse(self.client.get(reverse("purchases")).context["orders"].exists())

    def test_unpublished_offering_cannot_be_bought(self):
        TeacherOffering.objects.filter(pk=self.offering.pk).update(published=False)
        with self.assertRaises(ValidationError):
            self.order()
        self.assertFalse(Order.objects.exists())

    def test_expired_demo_payment_cannot_be_completed(self):
        order = self.order()
        type(order.payment).objects.filter(order=order).update(expires_at=timezone.now() - timedelta(seconds=1))
        simulate_payment(self.student, order.pk, "approved")
        order.refresh_from_db()
        self.assertEqual(order.status, "failed")
        self.assertFalse(LessonCredit.objects.exists())

    def test_duplicate_simulator_submission_keeps_first_outcome(self):
        order = self.order()
        simulate_payment(self.student, order.pk, "approved")
        simulate_payment(self.student, order.pk, "cancelled")
        self.assertEqual(LessonCredit.objects.count(), 1)
        self.assertEqual(DemoSale.objects.get().status, "approved")

    def test_csrf_protects_browser_actions_but_signature_authenticates_callback(self):
        order = self.order()
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.student)
        self.assertEqual(client.post(reverse("purchase_simulate", args=[order.pk]), {"outcome": "approved"}).status_code, 403)
        body = self.notification(order)
        url = reverse("demo_payment_callback")
        self.assertEqual(client.post(url, data=body, content_type="application/json").status_code, 400)
        self.assertEqual(client.post(url, data=body, content_type="application/json", HTTP_SIGNATURE=signature(body)).status_code, 200)
        self.assertEqual(LessonCredit.objects.count(), 1)

    def test_production_always_disables_simulator(self):
        order = self.order()
        body = self.notification(order)
        with override_settings(DEBUG=False, PAYMENTS_MODE="demo", SECURE_SSL_REDIRECT=False):
            for action in (lambda: self.order(), lambda: self.deliver(body), lambda: simulate_payment(self.student, order.pk, "approved"), lambda: reconcile_order(self.student, order.pk)):
                with self.assertRaises(ValidationError):
                    action()
            self.assertEqual(self.client.post(reverse("demo_payment_callback"), data=body, content_type="application/json", HTTP_SIGNATURE=signature(body)).status_code, 404)
        self.assertFalse(LessonCredit.objects.exists())

    def test_arabic_and_english_pages_and_hidden_token(self):
        self.client.force_login(self.student)
        for language, direction, label in (("en", "ltr", "Create test order"), ("ar", "rtl", "إنشاء طلب تجريبي")):
            self.client.cookies["django_language"] = language
            response = self.client.get(reverse("purchase_checkout", args=[self.offering.pk]))
            self.assertContains(response, f'dir="{direction}"')
            self.assertContains(response, label)
            self.assertContains(response, 'type="hidden" name="checkout_token"')


@override_settings(DEBUG=True, PAYMENTS_MODE="demo")
class PaymentConcurrencyTests(PurchaseFixtures, TransactionTestCase):
    serialized_rollback = True

    def setUp(self):
        self.setup_purchase()

    def test_simultaneous_notifications_create_one_credit_and_ledger_entry(self):
        order = self.order()
        body = self.notification(order)
        barrier = Barrier(2)

        def deliver():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return self.deliver(body)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: deliver(), range(2)))
        self.assertEqual(results, [True, True])
        self.assertEqual(LessonCredit.objects.count(), 1)
        self.assertEqual(CreditEntry.objects.count(), 1)
        self.assertEqual(PaymentReceipt.objects.count(), 1)

    def test_simultaneous_checkout_form_submissions_create_one_order(self):
        token = uuid.uuid4()
        barrier = Barrier(2)

        def buy():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return self.order(token=token).pk
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: buy(), range(2)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(DemoSale.objects.count(), 1)
