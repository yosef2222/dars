import json
import uuid
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from catalog.models import TeacherOffering
from classroom.provider import require_configuration
from core.audit import record
from payments.services import create_order, simulate_payment
from scheduling.models import AvailabilitySlot, Booking
from scheduling.services import book_slot, publish_slot


class Command(BaseCommand):
    help = "Prepare a clearly marked local demo lesson inside the entry window, without changing existing bookings."

    def handle(self, *args, **options):
        require_configuration()
        if settings.DATABASES["default"]["HOST"] != "127.0.0.1" or settings.PAYMENTS_MODE != "demo":
            raise CommandError("Requires a localhost demo database.")
        path = Path(settings.BASE_DIR) / ".local" / "stage-five-demo.json"
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            existing = Booking.objects.filter(pk=data["booking_id"], is_demo=True, status="confirmed", ends_at__gt=timezone.now()).first()
            if existing:
                self.stdout.write(f"Demo classroom: http://127.0.0.1:8765/classroom/{existing.pk}/")
                return
        teacher = User.objects.filter(email="teacher-demo@example.test", teaching_application__public_name__icontains="Demo").first()
        student = User.objects.filter(email="learner-demo@example.test", full_name__icontains="Demo").first()
        if not teacher or not student:
            raise CommandError("Prepare the marked teacher and buyer demo accounts first.")
        offering = TeacherOffering.objects.get(teacher=teacher, program__slug="math-foundations")
        with transaction.atomic():
            order = create_order(student, offering.pk, student.pk, uuid.uuid4())
            simulate_payment(student, order.pk, "approved")
            future = (timezone.now() + timedelta(hours=2)).replace(second=0, microsecond=0)
            slot = publish_slot(teacher, future, order.lesson_minutes)
            booking = book_slot(student, order.credit.pk, slot.pk, uuid.uuid4())
            # This fixture alone moves its newly created test lesson into the entry
            # window. Public routes have no time override, query flag or bypass.
            starts = timezone.now().replace(second=0, microsecond=0) + timedelta(minutes=2)
            ends = starts + timedelta(minutes=order.lesson_minutes)
            AvailabilitySlot.objects.filter(pk=slot.pk).update(starts_at=starts, ends_at=ends)
            Booking.objects.filter(pk=booking.pk).update(starts_at=starts, ends_at=ends)
            record(student, "demo_classroom_prepared", booking, synthetic_fixture=True)
        path.write_text(json.dumps({"booking_id": str(booking.pk), "student_email": student.email, "teacher_email": teacher.email, "is_demo": True}, indent=2), encoding="utf-8")
        self.stdout.write(f"Demo classroom: http://127.0.0.1:8765/classroom/{booking.pk}/")
        self.stdout.write("Only the new marked fixture was moved into the entry window. No real payment or device capture occurred.")
