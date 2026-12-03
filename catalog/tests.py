from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from contracts.models import Contract
from contracts.services import activate_contract, agree_contract, end_contract, record_signed_copy
from core.dates import market_today
from teachers.testing import WorkflowFixtures
from .models import Program, Subject, TeacherOffering
from .services import public_offerings, save_offering


class CatalogTests(WorkflowFixtures, TestCase):
    def setUp(self):
        self.setup_workflow()

    def activate_teacher(self):
        self.approve_application()
        self.contract = self.agreement()
        agree_contract(self.teacher, self.contract.pk)
        record_signed_copy(self.reviewer, self.contract.pk, self.checked_pdf())
        activate_contract(self.reviewer, self.contract.pk)

    def offering(self, **overrides):
        data = {"teacher": self.teacher, "program": self.program, "price": Decimal("12.345"), "published": True}
        data.update(overrides)
        return save_offering(self.reviewer, data)

    def test_no_offering_without_active_matching_agreement(self):
        self.approve_application()
        with self.assertRaises(ValidationError):
            self.offering()
        # A manually inserted publication flag cannot bypass the public query.
        TeacherOffering.objects.create(teacher=self.teacher, program=self.program, price=Decimal("12.345"), published=True)
        self.assertFalse(public_offerings().exists())

    def test_complete_pipeline_publishes_teacher_without_private_fields(self):
        self.activate_teacher()
        offering = self.offering()
        self.assertEqual(list(public_offerings().values_list("pk", flat=True)), [offering.pk])
        response = self.client.get(reverse("public_teacher", args=[self.teacher.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "12.345")
        self.assertNotContains(response, "Example address, Muscat")
        self.assertNotContains(response, self.teacher.email)
        self.assertNotContains(response, "7.125")

    def test_end_or_expiration_hides_teacher(self):
        self.activate_teacher()
        self.offering()
        end_contract(self.reviewer, self.contract.pk, "End of cooperation")
        self.assertFalse(public_offerings().exists())
        self.assertEqual(self.client.get(reverse("public_teacher", args=[self.teacher.pk])).status_code, 404)

    def test_expired_and_future_contracts_do_not_publish(self):
        self.activate_teacher()
        self.offering()
        Contract.objects.filter(pk=self.contract.pk).update(starts_on=market_today() - timedelta(days=10), ends_on=market_today() - timedelta(days=1))
        self.assertFalse(public_offerings().exists())
        Contract.objects.filter(pk=self.contract.pk).update(starts_on=market_today() + timedelta(days=1), ends_on=None)
        self.assertFalse(public_offerings().exists())

    def test_other_subject_or_duration_is_rejected(self):
        self.activate_teacher()
        other = Program.objects.get(slug="english-conversation")
        with self.assertRaises(ValidationError):
            self.offering(program=other)
        self.program.duration_minutes = 25
        self.program.save()
        with self.assertRaises(ValidationError):
            self.offering()

    def test_price_precision_and_publication_flag(self):
        self.activate_teacher()
        with self.assertRaises(ValidationError):
            self.offering(price=Decimal("1.0001"))
        self.offering(published=False)
        self.assertFalse(public_offerings().exists())

    def test_filters_and_second_program_do_not_break_teacher_card(self):
        self.activate_teacher()
        self.offering()
        second = Program.objects.create(subject=self.subject, slug="math-practice", name_en="Math practice", name_ar="تدريب رياضيات", description_en="Practice", description_ar="تدريب", duration_minutes=50)
        self.offering(program=second)
        self.assertEqual(self.client.get(reverse("public_teacher", args=[self.teacher.pk])).status_code, 200)
        response = self.client.get(reverse("catalog"), {"subject": self.subject.pk, "language": "ar"})
        self.assertEqual(len(response.context["offerings"]), 2)
        response = self.client.get(reverse("catalog"), {"program": second.pk})
        self.assertEqual(len(response.context["offerings"]), 1)
        response = self.client.get(reverse("catalog"), {"subject": "not-a-number"})
        self.assertEqual(len(response.context["offerings"]), 0)

    def test_blocked_user_or_hidden_subject_is_not_public(self):
        self.activate_teacher()
        self.offering()
        self.teacher.is_active = False
        self.teacher.save()
        self.assertFalse(public_offerings().exists())
        self.teacher.is_active = True
        self.teacher.save()
        self.subject.published = False
        self.subject.save()
        self.assertFalse(public_offerings().exists())
