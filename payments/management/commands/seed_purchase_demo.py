"""Local demonstration buyers; does not create paid orders or transfer money."""
import json
import secrets
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError

from accounts.models import StudentProfile, User


class Command(BaseCommand):
    help = "Create marked local demo buyers with random passwords stored outside source control."

    def handle(self, *args, **options):
        if not settings.DEBUG or settings.PAYMENTS_MODE != "demo" or settings.DATABASES["default"]["HOST"] != "127.0.0.1":
            raise CommandError("Requires DEBUG, demo payments and the localhost database.")
        folder = Path(settings.BASE_DIR) / ".local"
        folder.mkdir(exist_ok=True)
        path = folder / "stage-three-demo.json"
        credentials = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        for key, role, email, name in (
            ("student", "student", "learner-demo@example.test", "ليان · Demo / تجريبي"),
            ("guardian", "guardian", "parent-demo@example.test", "ولي الأمر · Demo / تجريبي"),
        ):
            user = User.objects.filter(email=email).first()
            if user and key not in credentials:
                raise CommandError("Reserved demo email exists without its credentials; no account was changed.")
            if user is None:
                password = secrets.token_urlsafe(18)
                user = User.objects.create_user(email, password, full_name=name, preferred_language="en", timezone="Asia/Muscat")
                user.groups.add(Group.objects.get(name=role))
                credentials[key] = {"email": email, "password": password}
                path.write_text(json.dumps(credentials, indent=2), encoding="utf-8")
            if role == "student":
                StudentProfile.objects.get_or_create(user=user)
        self.stdout.write("Demo buyers are ready. Credentials: .local/stage-three-demo.json (do not publish).")
        self.stdout.write("No guardian link or payment was fabricated. Confirm the invitation through the normal flow.")
