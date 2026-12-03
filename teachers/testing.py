import io
import tempfile
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from reportlab.pdfgen import canvas

from accounts.models import TeacherProfile, User
from catalog.models import Program, Subject
from contracts.models import ContractTemplate
from contracts.services import generate_contract
from core.dates import market_today
from core.uploads import check_upload
from teachers.models import ApplicationStatus
from teachers.services import add_document, own_application, review_application, save_draft, submit_application


def sample_pdf():
    stream = io.BytesIO()
    pdf = canvas.Canvas(stream)
    pdf.drawString(50, 780, "Qualification fixture - no real personal data")
    pdf.save()
    return stream.getvalue()


class WorkflowFixtures:
    def setup_workflow(self):
        folder = tempfile.TemporaryDirectory(prefix="dars-workflow-")
        self.addCleanup(folder.cleanup)
        storage = override_settings(STORAGES={**settings.STORAGES, "private": {"BACKEND": "django.core.files.storage.FileSystemStorage", "OPTIONS": {"location": folder.name}}})
        storage.enable()
        self.addCleanup(storage.disable)
        self.reviewer = self.make_user("reviewer@example.test", "administrator")
        self.teacher = self.make_user("teacher@example.test", "teacher_candidate")
        TeacherProfile.objects.create(user=self.teacher)
        self.subject = Subject.objects.get(slug="mathematics")
        self.program = Program.objects.get(slug="math-foundations")
        self.application = own_application(self.teacher)

    def make_user(self, email, role):
        user = User.objects.create_user(email, full_name="Demo أحمد", preferred_language="en")
        user.groups.add(Group.objects.get(name=role))
        return user

    def draft_data(self):
        return {"public_name": "Demo أحمد", "biography": "Patient mathematics teacher.", "education": "Example teaching qualification", "experience_years": 3,
            "teaching_languages": ["ar", "en"], "subjects": [self.subject], "legal_name": "Demo Teacher أحمد", "address": "Example address, Muscat", "country": "OM"}

    def ready_application(self):
        save_draft(self.teacher, self.draft_data())
        self.document = add_document(self.teacher, "qualification", self.checked_pdf())

    def checked_pdf(self):
        return check_upload(SimpleUploadedFile("qualification.pdf", sample_pdf(), content_type="application/pdf"))

    def approve_application(self):
        self.ready_application()
        submit_application(self.teacher)
        review_application(self.reviewer, self.application.pk, ApplicationStatus.UNDER_REVIEW)
        review_application(self.reviewer, self.application.pk, ApplicationStatus.APPROVED)

    def agreement(self, language="en"):
        return generate_contract(self.reviewer, self.teacher.pk, {"template": ContractTemplate.objects.get(code=f"teaching-{language}", version=1), "rate_per_lesson": Decimal("7.125"), "lesson_minutes": 50, "starts_on": market_today(), "ends_on": None})
