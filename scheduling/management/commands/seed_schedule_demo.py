from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.models import User
from scheduling.models import AvailabilitySlot
from scheduling.services import publish_slot


class Command(BaseCommand):
    help = "Publish a few upcoming slots for the marked demo teacher; never creates bookings."

    def handle(self, *args, **options):
        if not settings.DEBUG or settings.PAYMENTS_MODE != "demo" or settings.DATABASES["default"]["HOST"] != "127.0.0.1":
            raise CommandError("Requires DEBUG, demo payments and the localhost database.")
        teacher = User.objects.filter(email="teacher-demo@example.test", teaching_application__public_name__icontains="Demo").first()
        if teacher is None:
            raise CommandError("Run seed_teacher_demo --publish-demo first.")
        zone = ZoneInfo("Asia/Muscat")
        today = timezone.now().astimezone(zone).date()
        count = 0
        for days, hour in ((3, 17), (3, 18), (4, 17), (5, 19)):
            starts = datetime.combine(today + timedelta(days=days), time(hour), tzinfo=zone)
            if AvailabilitySlot.objects.filter(teacher=teacher, starts_at=starts, withdrawn_at__isnull=True).exists():
                continue
            try:
                publish_slot(teacher, starts, 50)
            except ValidationError as exc:
                self.stdout.write("Slot skipped: " + "; ".join(exc.messages))
            else:
                count += 1
        self.stdout.write(f"Created {count} demo availability slots in Asia/Muscat. No bookings or payments were created.")
