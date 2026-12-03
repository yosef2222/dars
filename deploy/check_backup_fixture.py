"""Synthetic documents/audio for a fresh container backup trial only."""
from datetime import timedelta
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import uuid
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import django
django.setup()
from django.conf import settings
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.urls import reverse
from django.utils import timezone
import numpy as np
from reportlab.pdfgen import canvas

from accounts.models import TeacherProfile, User
from catalog.models import Program, TeacherOffering
from contracts.models import Contract, ContractTemplate
from payments.models import CreditEntry, LessonCredit, Order
from recordings.models import AudioRecording, RecordingConsent
from reviews.models import Review
from scheduling.models import AvailabilitySlot, Booking
from teachers.models import ApplicationDocument, ApplicationRevision, TeacherApplication
from whiteboard.models import Board
from lessons.corrections import correct
from lessons.services import act


def prepare():
    if (os.environ.get("DARS_BACKUP_TRIAL") != "1" or not Path("/.dockerenv").exists() or settings.DEBUG
            or settings.DATABASES["default"]["HOST"] != "db" or settings.DATABASES["default"]["NAME"] != "dars"
            or any(mode != "disabled" for mode in (settings.PAYMENTS_MODE, settings.CLASSROOM_MODE, settings.RECORDING_MODE))
            or set(User.objects.values_list("email", flat=True)) != {"installation-learner@example.test"}
            or Booking.objects.exists() or Contract.objects.exists()):
        raise RuntimeError("Backup fixture requires the fresh isolated installation trial")
    student = User.objects.get(email="installation-learner@example.test")
    teacher = User.objects.create_user("backup-teacher@example.test", full_name="Synthetic backup teacher", preferred_language="en")
    teacher.groups.add(Group.objects.get(name="teacher"))
    TeacherProfile.objects.create(user=teacher, approved=True)
    admin = User.objects.create_user("backup-admin@example.test", full_name="Synthetic backup administrator", preferred_language="en")
    admin.groups.add(Group.objects.get(name="administrator"))
    pdf = io.BytesIO()
    page = canvas.Canvas(pdf)
    page.drawString(50, 780, "SYNTHETIC BACKUP FIXTURE - NO REAL DOCUMENT OR SIGNATURE")
    page.showPage(); page.save()
    document = pdf.getvalue()
    digest = hashlib.sha256(document).hexdigest()
    application = TeacherApplication.objects.create(teacher=teacher, status="approved", revision=1,
        public_name=teacher.full_name, biography="Synthetic recovery trial", legal_name=teacher.full_name)
    revision = ApplicationRevision.objects.create(application=application, number=1, snapshot={"synthetic": True})
    attachment = ApplicationDocument(application=application, kind="qualification", original_name="synthetic.pdf",
        content_type="application/pdf", size=len(document), sha256=digest)
    attachment.file.save("synthetic.pdf", ContentFile(document))
    now = timezone.now()
    contract = Contract(teacher=teacher, application_revision=revision, template=ContractTemplate.objects.get(code="teaching-en", version=1),
        template_snapshot={"synthetic": True}, teacher_snapshot={"synthetic": True}, rate_per_lesson="7.125", currency="OMR",
        lesson_minutes=50, starts_on=now.date() - timedelta(days=1), status="active", created_by=admin,
        document_sha256=digest, signed_sha256=digest, activated_at=now)
    contract.document.save("synthetic-contract.pdf", ContentFile(document), save=False)
    contract.signed_copy.save("synthetic-signature.pdf", ContentFile(document), save=False)
    contract.save()
    program = Program.objects.get(slug="math-foundations")
    offering = TeacherOffering.objects.create(teacher=teacher, program=program, price="12.345", published=True)
    order = Order.objects.create(checkout_token=uuid.uuid4(), purchaser=student, student=student, offering=offering,
        teacher=teacher, program=program, description_en="Synthetic backup, no bank transaction", description_ar="اختبار النسخ الاحتياطي",
        teacher_name=teacher.full_name, lesson_minutes=50, amount="12.345", currency="OMR", status="paid", paid_at=now)
    credit = LessonCredit.objects.create(order=order, status="reserved")
    starts, ends = now - timedelta(hours=2), now - timedelta(hours=1, minutes=10)
    slot = AvailabilitySlot.objects.create(teacher=teacher, starts_at=starts, ends_at=ends, lesson_minutes=50)
    booking = Booking.objects.create(request_token=uuid.uuid4(), slot=slot, credit=credit, student=student, teacher=teacher,
        booked_by=student, starts_at=starts, ends_at=ends, lesson_minutes=50, teacher_fee="7.125", currency="OMR", contract=contract)
    CreditEntry.objects.create(credit=credit, operation_key="synthetic-purchase", action="purchase")
    act(admin, booking.pk, "resolve", 0, "completed", "Synthetic backup: initial settlement")
    correct(admin, booking.pk, 1, "technical_cancelled", "Synthetic backup: reverse a decision", uuid.uuid4())
    correct(admin, booking.pk, 2, "completed", "Synthetic backup: restore a decision", uuid.uuid4())
    Board.objects.create(booking=booking, revision=1, items=[{"synthetic": True, "text": "Recovery fixture"}])
    Review.objects.create(booking=booking, student=student, teacher=teacher, rating=5, text="Synthetic recovery review", status="published")
    buffer = io.BytesIO()
    values = np.column_stack([np.sin(2*np.pi*f*np.arange(16000)/16000)*5000 for f in (440, 660)]).astype("<i2")
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(2); audio.setsampwidth(2); audio.setframerate(16000); audio.writeframes(values.tobytes())
    data = buffer.getvalue()
    item = AudioRecording(booking=booking, status="ready", is_synthetic=True, started_at=starts, ended_at=ends,
        expires_at=now+timedelta(days=7), sha256=hashlib.sha256(data).hexdigest(), size=len(data), samples=16000, student_samples=16000, teacher_samples=16000)
    item.file.save("synthetic.wav", ContentFile(data))
    for person in (student, teacher):
        RecordingConsent.objects.create(recording=item, participant=person, agreed=True, agreed_at=now, language="en",
            text_snapshot="Synthetic fixture, no human consent or speech", is_synthetic=True)
    # Unreferenced data must not enter a backup or the recovered private volume.
    data_root = Path(settings.STORAGES["private"]["OPTIONS"]["location"]).parent
    (data_root / "private/unreferenced.txt").write_text("Not a referenced document", encoding="utf-8")
    (data_root / "recording-work/unreferenced.wav").write_bytes(b"unfinished synthetic PCM")
    return {"synthetic": True, "real_contract": False, "real_payment": False, "physical_microphones": False,
        "audio_url": reverse("recording_audio", args=[booking.pk, item.pk]), "audio_sha256": item.sha256, "audio_bytes": len(data),
        "referenced_files": 4, "booking_id": str(booking.pk), "corrections": 2}


if __name__ == "__main__":
    print(json.dumps(prepare()))
