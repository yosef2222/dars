"""Explicit, localhost-only demonstration records. Never use for production data."""
import io
import json
import secrets
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError
from reportlab.pdfgen import canvas

from accounts.models import TeacherProfile, User
from catalog.models import Program
from catalog.services import save_offering
from contracts.models import ContractTemplate
from contracts.services import activate_contract, agree_contract, generate_contract, record_signed_copy
from core.dates import market_today
from core.uploads import check_upload
from teachers.models import ApplicationStatus
from teachers.services import add_document, own_application, review_application, save_draft, submit_application


class Command(BaseCommand):
    help = "Create marked local demo accounts and sample PDFs; optionally simulate signed-copy recording and catalog publication."

    def add_arguments(self, parser):
        parser.add_argument("--publish-demo", action="store_true", help="Simulate acceptance and a signed-copy upload for the marked educational demo agreement; not a real signature.")

    def handle(self, *args, **options):
        if not settings.DEBUG or settings.DATABASES["default"]["HOST"] != "127.0.0.1":
            raise CommandError("Demo records are restricted to DEBUG with a localhost database.")
        folder = Path(settings.BASE_DIR) / ".local"
        folder.mkdir(exist_ok=True)
        credentials_file = folder / "stage-two-demo.json"
        credentials = json.loads(credentials_file.read_text(encoding="utf-8")) if credentials_file.exists() else {}

        def account(key, email, name, role):
            existing = User.objects.filter(email=email).first()
            if existing and key not in credentials:
                raise CommandError("A reserved demo email exists without this demo's credentials; no account was changed.")
            if not existing:
                password = secrets.token_urlsafe(18)
                existing = User.objects.create_user(email, password, full_name=name, preferred_language="en", timezone="Asia/Muscat")
                existing.groups.add(Group.objects.get(name=role))
                credentials[key] = {"email": email, "password": password}
                credentials_file.write_text(json.dumps(credentials, indent=2), encoding="utf-8")
            return existing

        reviewer = account("reviewer", "reviewer-demo@example.test", "Demo reviewer / مراجع تجريبي", "administrator")
        teacher = account("teacher", "teacher-demo@example.test", "أحمد السالمي · Demo / تجريبي", "teacher_candidate")
        TeacherProfile.objects.get_or_create(user=teacher)
        applicant = account("applicant", "applicant-demo@example.test", "Demo applicant / متقدم تجريبي", "teacher_candidate")
        TeacherProfile.objects.get_or_create(user=applicant)
        own_application(applicant)
        application = own_application(teacher)
        program = Program.objects.get(slug="math-foundations")
        if application.status == ApplicationStatus.DRAFT and application.revision == 0:
            save_draft(teacher, {"public_name": teacher.full_name, "biography": "Demonstration teacher profile for the graduation project. ملف معلم تجريبي لعرض مشروع التخرج.",
                "education": "Example qualification - demonstration only. مؤهل توضيحي للعرض فقط.", "experience_years": 3, "teaching_languages": ["ar", "en"], "subjects": [program.subject],
                "legal_name": "Demo Teacher أحمد السالمي", "address": "Example training address, Muscat", "country": "OM"})
            sample = io.BytesIO()
            pdf = canvas.Canvas(sample)
            pdf.drawString(50, 780, "DEMONSTRATION QUALIFICATION - NOT A REAL CERTIFICATE")
            pdf.drawString(50, 750, "Dars graduation project / local software test")
            pdf.save()
            add_document(teacher, "qualification", check_upload(SimpleUploadedFile("demo-qualification.pdf", sample.getvalue())))
            submit_application(teacher)
            review_application(reviewer, application.pk, ApplicationStatus.UNDER_REVIEW)
            review_application(reviewer, application.pk, ApplicationStatus.APPROVED, "Local demonstration, not a real teacher approval.")
        application.refresh_from_db()
        if application.status != ApplicationStatus.APPROVED:
            raise CommandError("The demo application was changed. It is preserved; review it manually before generating more agreements.")
        samples = folder / "contract-samples"
        samples.mkdir(exist_ok=True)
        agreements = {}
        for language in ("en", "ar"):
            template = ContractTemplate.objects.get(code=f"teaching-{language}", version=1)
            contract = teacher.teaching_contracts.filter(template=template).first()
            if contract is None:
                contract = generate_contract(reviewer, teacher.pk, {"template": template, "rate_per_lesson": Decimal("7.125"), "lesson_minutes": 50, "starts_on": market_today(), "ends_on": None})
            with contract.document.open("rb") as file:
                (samples / f"agreement-{language}.pdf").write_bytes(file.read())
            agreements[language] = contract
        if options["publish_demo"]:
            contract = agreements["en"]
            if contract.status == "generated":
                agree_contract(teacher, contract.pk)
                contract.refresh_from_db()
            if contract.status == "teacher_accepted":
                sample_signed = io.BytesIO()
                pdf = canvas.Canvas(sample_signed)
                pdf.drawString(50, 780, "SIMULATED SIGNED COPY - SOFTWARE TEST ONLY")
                pdf.drawString(50, 750, "Agreement reference: " + str(contract.pk))
                pdf.drawString(50, 720, "No real signature or binding acceptance is represented.")
                pdf.save()
                record_signed_copy(reviewer, contract.pk, check_upload(SimpleUploadedFile("demo-signed.pdf", sample_signed.getvalue()), pdf_only=True))
                contract.refresh_from_db()
            if contract.status == "signed":
                activate_contract(reviewer, contract.pk)
            save_offering(reviewer, {"teacher": teacher, "program": program, "price": Decimal("12.345"), "published": True})
            second, _created = Program.objects.get_or_create(slug="algebra-practice-demo", defaults={"subject": program.subject, "name_en": "Algebra practice", "name_ar": "تدريب الجبر", "description_en": "A demonstration program for practising equations and building mathematical confidence.", "description_ar": "برنامج تجريبي للتدرب على المعادلات وتعزيز الثقة في الرياضيات.", "duration_minutes": 50})
            save_offering(reviewer, {"teacher": teacher, "program": second, "price": Decimal("13.500"), "published": True})
        self.stdout.write("Marked local demo records prepared. Credentials: .local/stage-two-demo.json. Sample PDFs: .local/contract-samples/.")
        self.stdout.write("The optional signed copy is a software-test simulation, not a real signature.")
