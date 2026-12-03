import hashlib
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from pypdf import PdfReader

from core.dates import market_today
from teachers.models import ApplicationStatus
from teachers.testing import WorkflowFixtures
from .models import Contract, ContractStatus, ContractTemplate
from .services import activate_contract, agree_contract, end_contract, record_signed_copy


class ContractTests(WorkflowFixtures, TestCase):
    def setUp(self):
        self.setup_workflow()

    def test_cannot_generate_before_approval(self):
        with self.assertRaises(ValidationError):
            self.agreement()

    def test_mixed_arabic_identifiers_keep_ltr_order(self):
        from .rendering import visual
        reference = "21359307-65b5-403b-8c87-cfaf9bcd8712"
        self.assertIn(reference, visual("المرجع: " + reference))
        self.assertIn("2026-10-17", visual("تاريخ الإصدار: 2026-10-17"))

    def test_both_pdf_languages_have_embedded_fonts_and_fee(self):
        self.approve_application()
        for language in ("en", "ar"):
            contract = self.agreement(language)
            with contract.document.open("rb") as file:
                payload = file.read()
            self.assertEqual(hashlib.sha256(payload).hexdigest(), contract.document_sha256)
            reader = PdfReader(io.BytesIO(payload))
            self.assertGreaterEqual(len(reader.pages), 1)
            text = "\n".join(page.extract_text() for page in reader.pages)
            self.assertIn("7.125", text)
            self.assertIn("OMR", text)
            self.assertEqual(contract.template_snapshot["language"], language)

    def test_profile_and_unused_new_template_version_do_not_change_pdf(self):
        self.approve_application()
        contract = self.agreement()
        name, digest = contract.document.name, contract.document_sha256
        self.teacher.full_name = "Changed name"
        self.teacher.save()
        source = contract.template
        ContractTemplate.objects.create(code=source.code, version=2, language="en", title="New sample", body="New proposed fee: ${rate}")
        contract.refresh_from_db()
        self.assertEqual(contract.teacher_snapshot["legal_name"], "Demo Teacher أحمد")
        self.assertEqual(contract.document.name, name)
        with contract.document.open("rb") as file:
            self.assertEqual(hashlib.sha256(file.read()).hexdigest(), digest)

    def test_used_template_cannot_be_overwritten(self):
        self.approve_application()
        contract = self.agreement()
        template = contract.template
        template.body += "Modified"
        with self.assertRaises(ValidationError):
            template.save()

    def test_unknown_template_placeholder_is_rejected(self):
        with self.assertRaises(ValidationError):
            ContractTemplate.objects.create(code="invalid", language="en", title="Invalid", body="${request.secret}")

    def test_activation_requires_teacher_agreement_and_signed_copy(self):
        self.approve_application()
        contract = self.agreement()
        with self.assertRaises(ValidationError):
            activate_contract(self.reviewer, contract.pk)
        with self.assertRaises(ValidationError):
            record_signed_copy(self.reviewer, contract.pk, self.checked_pdf())
        agree_contract(self.teacher, contract.pk)
        with self.assertRaises(ValidationError):
            activate_contract(self.reviewer, contract.pk)
        record_signed_copy(self.reviewer, contract.pk, self.checked_pdf())
        activate_contract(self.reviewer, contract.pk)
        contract.refresh_from_db()
        self.assertEqual(contract.status, ContractStatus.ACTIVE)
        self.assertTrue(self.teacher.groups.filter(name="teacher").exists())
        self.assertFalse(self.teacher.groups.filter(name="teacher_candidate").exists())
        with self.assertRaises(ValidationError):
            activate_contract(self.reviewer, contract.pk)

    def test_only_owner_can_agree_and_only_reviewer_can_activate(self):
        self.approve_application()
        contract = self.agreement()
        for actor in (self.reviewer, self.make_user("otherteacher@example.test", "teacher_candidate")):
            with self.assertRaises(PermissionDenied):
                agree_contract(actor, contract.pk)
        with self.assertRaises(PermissionDenied):
            activate_contract(self.teacher, contract.pk)

    def test_contract_download_is_private(self):
        self.approve_application()
        contract = self.agreement()
        self.client.force_login(self.make_user("student@example.test", "student"))
        self.assertEqual(self.client.get(reverse("agreement_detail", args=[contract.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("download_agreement", args=[contract.pk, "generated"])).status_code, 403)

    def test_only_one_active_contract_and_termination_requires_reason(self):
        self.approve_application()
        first, second = self.agreement(), self.agreement()
        for contract in (first, second):
            agree_contract(self.teacher, contract.pk)
            record_signed_copy(self.reviewer, contract.pk, self.checked_pdf())
        activate_contract(self.reviewer, first.pk)
        with self.assertRaises(ValidationError):
            activate_contract(self.reviewer, second.pk)
        with self.assertRaises(ValidationError):
            end_contract(self.reviewer, first.pk, "")
        end_contract(self.reviewer, first.pk, "Replace version")
        activate_contract(self.reviewer, second.pk)
        self.assertEqual(Contract.objects.filter(status=ContractStatus.ACTIVE).count(), 1)


class ContractConcurrencyTests(WorkflowFixtures, TransactionTestCase):
    serialized_rollback = True

    def setUp(self):
        self.setup_workflow()

    def test_two_simultaneous_activations_produce_one_active_contract(self):
        self.approve_application()
        first, second = self.agreement(), self.agreement()
        for contract in (first, second):
            agree_contract(self.teacher, contract.pk)
            record_signed_copy(self.reviewer, contract.pk, self.checked_pdf())
        barrier = Barrier(2)

        def activate(pk):
            connections.close_all()
            try:
                barrier.wait(timeout=10)
                try:
                    activate_contract(self.reviewer, pk)
                    return "active"
                except ValidationError:
                    return "conflict"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(activate, (first.pk, second.pk)))
        self.assertCountEqual(results, ["active", "conflict"])
        self.assertEqual(Contract.objects.filter(status=ContractStatus.ACTIVE).count(), 1)
