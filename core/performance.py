"""Preparation and statistics for the explicitly isolated local benchmark."""
import math
import os
import uuid
from datetime import timedelta
from decimal import Decimal

from django.conf import settings

from core.restore_profile import preview_profile


def require_performance_copy():
    if not getattr(settings, "PERFORMANCE_TEST", False) or not getattr(settings, "BACKUP_PREVIEW", False) or not settings.DEBUG:
        raise ValueError("Performance fixtures require the isolated performance settings")
    # Resolve against the normal settings again; do not trust an arbitrary NAME.
    from config import settings as source
    profile = preview_profile(settings.BASE_DIR, source.DATABASES["default"]["NAME"], os.environ.get("DARS_RESTORE_RUN", ""))
    if settings.DATABASES["default"]["NAME"] != profile["database"] or settings.DATABASES["default"]["HOST"] != "127.0.0.1":
        raise ValueError("Performance fixtures cannot use the working database")
    if str(settings.STORAGES["private"]["OPTIONS"]["location"]) != str(profile["private"]):
        raise ValueError("Performance private storage must be isolated")
    if settings.CLASSROOM_MODE != "disabled" or settings.RECORDING_MODE != "disabled" or settings.PAYMENTS_MODE != "demo":
        raise ValueError("Disable external media and use demo payments for measurements")
    return profile


def distribution(values):
    """Nearest-rank percentiles; input and output use the caller's units."""
    values = sorted(values)
    if not values:
        return {"count": 0, "p50_ms": None, "p95_ms": None, "max_ms": None}
    return {"count": len(values), "p50_ms": round(values[math.ceil(.50 * len(values)) - 1], 3),
            "p95_ms": round(values[math.ceil(.95 * len(values)) - 1], 3), "max_ms": round(values[-1], 3)}


def meets_target(summary, expected, maximum_ms, errors):
    return summary["count"] == expected and not errors and summary["p95_ms"] is not None and summary["p95_ms"] <= maximum_ms


def rtt_within_budget(samples):
    # The network condition uses every probe, not just its 95th percentile.
    return bool(samples) and all(math.isfinite(value) and 0 <= value <= 100 for value in samples)


def prepare_pairs(count=10):
    profile = require_performance_copy()
    # Refuse to accidentally reset a completed measurement or its board history.
    with (profile["folder"] / "LOAD-TEST.txt").open("x", encoding="utf-8") as marker:
        marker.write("Synthetic load fixtures. Media disabled. Do not use this copy as a backup.\n")
    from django.contrib.auth.models import Group
    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.test import Client
    from django.utils import timezone
    from accounts.models import StudentProfile, TeacherProfile, User
    from catalog.models import Program
    from catalog.services import save_offering
    from classroom.management.commands.seed_manual_demo import sample_pdf
    from classroom.models import Classroom
    from contracts.models import ContractTemplate
    from contracts.services import activate_contract, agree_contract, generate_contract, record_signed_copy
    from core.audit import record
    from core.dates import market_today
    from core.uploads import check_upload
    from payments.models import LessonCredit
    from payments.services import create_order, simulate_payment
    from scheduling.models import AvailabilitySlot, Booking
    from scheduling.services import book_slot, publish_slot
    from teachers.models import ApplicationStatus
    from teachers.services import add_document, own_application, review_application, save_draft, submit_application

    admin = User.objects.get(email="admin-manual@example.test", is_superuser=True, is_active=True)
    program = Program.objects.get(slug="math-foundations")
    template = ContractTemplate.objects.get(code="teaching-en", version=1)
    pdf = sample_pdf("SYNTHETIC LOAD TEST DOCUMENT - NOT A REAL CERTIFICATE OR SIGNATURE")
    pairs = []
    for index in range(count):
        language = "en" if index % 2 == 0 else "ar"
        teacher = User.objects.create_user(f"load-teacher-{index + 1:02}@example.test", full_name=f"Load test teacher {index + 1:02}", preferred_language=language, timezone="Asia/Muscat")
        student = User.objects.create_user(f"load-student-{index + 1:02}@example.test", full_name=f"Load test student {index + 1:02}", preferred_language=language, timezone="Asia/Muscat")
        teacher.groups.add(Group.objects.get(name="teacher_candidate"))
        student.groups.add(Group.objects.get(name="student"))
        TeacherProfile.objects.create(user=teacher, introduction="Synthetic performance test account.")
        StudentProfile.objects.create(user=student, learning_goals="Synthetic performance test.")
        application = own_application(teacher)
        save_draft(teacher, {"public_name": teacher.full_name, "biography": "Synthetic account for local load measurements only.", "education": "Synthetic test qualification.", "experience_years": 3,
            "teaching_languages": ["ar", "en"], "subjects": [program.subject], "legal_name": teacher.full_name, "address": "Example training address, Muscat", "country": "OM"})
        add_document(teacher, "qualification", check_upload(SimpleUploadedFile("load-qualification.pdf", pdf)))
        submit_application(teacher)
        review_application(admin, application.pk, ApplicationStatus.UNDER_REVIEW)
        review_application(admin, application.pk, ApplicationStatus.APPROVED, "Synthetic performance test approval.")
        contract = generate_contract(admin, teacher.pk, {"template": template, "rate_per_lesson": Decimal("7.125"), "lesson_minutes": 50, "starts_on": market_today(), "ends_on": None})
        agree_contract(teacher, contract.pk)
        record_signed_copy(admin, contract.pk, check_upload(SimpleUploadedFile("load-signature.pdf", pdf), pdf_only=True))
        activate_contract(admin, contract.pk)
        offering = save_offering(admin, {"teacher": teacher, "program": program, "price": Decimal("12.345"), "published": True})
        order = create_order(student, offering.pk, student.pk, uuid.uuid4())
        simulate_payment(student, order.pk, "approved")
        slot = publish_slot(teacher, timezone.now() + timedelta(hours=2), 50)
        booking = book_slot(student, LessonCredit.objects.get(order=order).pk, slot.pk, uuid.uuid4())
        # Only the newly created, synthetic pair enters the current board window.
        start = timezone.now() - timedelta(minutes=5)
        AvailabilitySlot.objects.filter(pk=slot.pk).update(starts_at=start, ends_at=start + timedelta(minutes=50))
        Booking.objects.filter(pk=booking.pk).update(starts_at=start, ends_at=start + timedelta(minutes=50))
        Classroom.objects.create(booking=booking, room_name="load-" + booking.pk.hex, provider_sid="synthetic-no-media", status="ready")
        record(admin, "load_fixture_prepared", booking, synthetic_fixture=True, external_media=False)
        actors = []
        for actor, role in ((teacher, "teacher"), (student, "student")):
            client = Client()
            client.force_login(actor)
            actors.append({"role": role, "language": language, "cookie": client.cookies[settings.SESSION_COOKIE_NAME].value,
                "routes": ["/catalog/", f"/catalog/teachers/{teacher.pk}/", "/account/", "/schedule/",
                    "/lessons/earnings/" if role == "teacher" else "/purchases/", "/reviews/received/" if role == "teacher" else "/reviews/"]})
        pairs.append({"booking": str(booking.pk), "actors": actors})
    return pairs
