import io

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from PIL import Image
from pypdf import PdfWriter

from core.uploads import MAX_BYTES, check_upload
from .models import ApplicationStatus
from .services import add_document, retire_document, review_application, save_draft, submit_application
from .testing import WorkflowFixtures, sample_pdf


class ApplicationTests(WorkflowFixtures, TestCase):
    def setUp(self):
        self.setup_workflow()

    def test_submission_requires_details_subject_language_and_document(self):
        with self.assertRaises(ValidationError):
            submit_application(self.teacher)
        save_draft(self.teacher, self.draft_data())
        with self.assertRaises(ValidationError):
            submit_application(self.teacher)

    def test_submitted_revision_is_frozen_and_changes_are_locked(self):
        self.ready_application()
        submit_application(self.teacher)
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, ApplicationStatus.SUBMITTED)
        snapshot = self.application.revisions.get(number=1).snapshot
        self.assertEqual(snapshot["documents"][0]["sha256"], self.document.sha256)
        with self.assertRaises(ValidationError):
            save_draft(self.teacher, self.draft_data())
        with self.assertRaises(ValidationError):
            add_document(self.teacher, "other", self.checked_pdf())
        with self.assertRaises(ValidationError):
            retire_document(self.teacher, self.document.pk)

    def test_request_changes_requires_reason_and_resubmission_creates_revision(self):
        self.ready_application()
        submit_application(self.teacher)
        review_application(self.reviewer, self.application.pk, ApplicationStatus.UNDER_REVIEW)
        with self.assertRaises(ValidationError):
            review_application(self.reviewer, self.application.pk, ApplicationStatus.CHANGES_REQUESTED)
        review_application(self.reviewer, self.application.pk, ApplicationStatus.CHANGES_REQUESTED, "Explain qualification")
        updated = self.draft_data()
        updated["education"] = "Revised qualification description"
        save_draft(self.teacher, updated)
        submit_application(self.teacher)
        self.assertEqual(self.application.revisions.count(), 2)
        self.assertEqual(self.application.revisions.get(number=1).snapshot["education"], "Example teaching qualification")
        self.assertEqual(self.application.revisions.get(number=2).snapshot["education"], "Revised qualification description")

    def test_approval_requires_review_and_does_not_activate_teacher(self):
        self.ready_application()
        submit_application(self.teacher)
        with self.assertRaises(ValidationError):
            review_application(self.reviewer, self.application.pk, ApplicationStatus.APPROVED)
        review_application(self.reviewer, self.application.pk, ApplicationStatus.UNDER_REVIEW)
        review_application(self.reviewer, self.application.pk, ApplicationStatus.APPROVED)
        self.teacher.refresh_from_db()
        self.assertFalse(self.teacher.teacher_profile.approved)
        self.assertFalse(self.teacher.groups.filter(name="teacher").exists())
        with self.assertRaises(ValidationError):
            review_application(self.reviewer, self.application.pk, ApplicationStatus.APPROVED)

    def test_candidate_support_and_student_cannot_review(self):
        self.ready_application()
        submit_application(self.teacher)
        for actor in (self.teacher, self.make_user("student@example.test", "student"), self.make_user("support@example.test", "support")):
            with self.subTest(actor=actor.email), self.assertRaises(PermissionDenied):
                review_application(actor, self.application.pk, ApplicationStatus.UNDER_REVIEW)

    def test_reviewer_cannot_approve_their_own_application(self):
        self.ready_application()
        submit_application(self.teacher)
        from django.contrib.auth.models import Group
        self.teacher.groups.add(Group.objects.get(name="administrator"))
        with self.assertRaises(PermissionDenied):
            review_application(self.teacher, self.application.pk, ApplicationStatus.UNDER_REVIEW)

    def test_document_download_is_private_and_an_attachment(self):
        self.ready_application()
        outsider = self.make_user("otherteacher@example.test", "teacher_candidate")
        url = reverse("application_document", args=[self.document.pk])
        for actor in (outsider, self.make_user("support@example.test", "support")):
            self.client.force_login(actor)
            self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.teacher)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertTrue(b"".join(response.streaming_content).startswith(b"%PDF-"))
        with self.assertRaises(ValueError):
            _ = self.document.file.url

    def test_document_retirement_preserves_history_and_file(self):
        self.ready_application()
        name = self.document.file.name
        retire_document(self.teacher, self.document.pk)
        self.document.refresh_from_db()
        self.assertFalse(self.document.active)
        self.assertTrue(self.document.file.storage.exists(name))

    def test_application_and_catalog_management_views_require_roles(self):
        self.client.force_login(self.make_user("student@example.test", "student"))
        for name in ("teaching_application", "application_review_queue", "manage_catalog"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403)

    def test_malformed_disguised_and_encrypted_uploads_are_rejected(self):
        uploads = [SimpleUploadedFile("document.pdf", b"not a pdf"), SimpleUploadedFile("document.html", b"<script>alert(1)</script>"), SimpleUploadedFile("empty.pdf", b""), SimpleUploadedFile("large.pdf", b"x" * (MAX_BYTES + 1))]
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.encrypt("secret")
        encrypted = io.BytesIO()
        writer.write(encrypted)
        uploads.append(SimpleUploadedFile("encrypted.pdf", encrypted.getvalue()))
        for upload in uploads:
            with self.subTest(name=upload.name), self.assertRaises(ValidationError):
                check_upload(upload)

    def test_pdf_javascript_is_rejected(self):
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.add_js("app.alert('test')")
        data = io.BytesIO()
        writer.write(data)
        with self.assertRaises(ValidationError):
            check_upload(SimpleUploadedFile("script.pdf", data.getvalue()))

    def test_image_is_checked_and_normalized(self):
        source = io.BytesIO()
        Image.new("RGB", (100, 60), "white").save(source, format="PNG")
        checked = check_upload(SimpleUploadedFile("../certificate.png", source.getvalue()))
        self.assertEqual(checked.content_type, "image/jpeg")
        self.assertEqual(checked.original_name, "certificate.png")
        self.assertTrue(checked.file.read().startswith(b"\xff\xd8"))

    def test_mutations_require_post_and_csrf(self):
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get(reverse("submit_application")).status_code, 405)
        from django.test import Client
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.teacher)
        self.assertEqual(client.post(reverse("submit_application")).status_code, 403)

    def test_complete_workflow_through_http_forms(self):
        from decimal import Decimal
        from catalog.models import TeacherOffering
        from contracts.models import Contract, ContractTemplate
        from core.dates import market_today
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get(reverse("teaching_application")).status_code, 200)
        data = self.draft_data()
        data["subjects"] = [self.subject.pk]
        data["status"] = "approved"
        self.assertRedirects(self.client.post(reverse("teaching_application"), data), reverse("teaching_application"))
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, ApplicationStatus.DRAFT)
        upload = SimpleUploadedFile("qualification.pdf", sample_pdf(), content_type="application/pdf")
        self.assertRedirects(self.client.post(reverse("upload_application_document"), {"kind": "qualification", "file": upload}), reverse("teaching_application"))
        self.assertRedirects(self.client.post(reverse("submit_application")), reverse("teaching_application"))
        self.client.force_login(self.reviewer)
        review_url = reverse("application_review", args=[self.application.pk])
        self.assertRedirects(self.client.post(review_url, {"action": "begin"}), review_url)
        self.assertRedirects(self.client.post(review_url, {"action": "decide", "decision": "approved", "note": "Verified fixture"}), review_url)
        self.assertContains(self.client.get(review_url), "OMR")
        template = ContractTemplate.objects.get(code="teaching-en", version=1)
        response = self.client.post(reverse("generate_agreement", args=[self.application.pk]), {"template": template.pk, "rate_per_lesson": "7.125", "lesson_minutes": 50, "starts_on": market_today().isoformat(), "ends_on": ""})
        self.assertEqual(response.status_code, 302)
        contract = Contract.objects.get(teacher=self.teacher)
        detail = reverse("agreement_detail", args=[contract.pk])
        self.client.force_login(self.teacher)
        self.assertRedirects(self.client.post(reverse("accept_agreement", args=[contract.pk]), {"confirm": "on"}), detail)
        self.client.force_login(self.reviewer)
        signed = SimpleUploadedFile("signed-fixture.pdf", sample_pdf(), content_type="application/pdf")
        self.assertRedirects(self.client.post(reverse("record_signed_agreement", args=[contract.pk]), {"file": signed}), detail)
        self.assertRedirects(self.client.post(reverse("activate_agreement", args=[contract.pk])), detail)
        self.assertRedirects(self.client.post(reverse("manage_catalog"), {"teacher": self.teacher.pk, "program": self.program.pk, "price": "12.345", "published": "on"}), reverse("manage_catalog"))
        self.assertEqual(TeacherOffering.objects.get().price, Decimal("12.345"))
        self.client.logout()
        self.assertContains(self.client.get(reverse("public_teacher", args=[self.teacher.pk])), "12.345")
