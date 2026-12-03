import os
import subprocess
import sys

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from core.backup import BackupError, local_config
from core.restore_profile import preview_profile


class Command(BaseCommand):
    help = "Inspect a successfully restored copy on localhost:8766 with separate cookies, files and disabled media/payments."

    def add_arguments(self, parser):
        parser.add_argument("restore_run_id")

    def handle(self, *args, **options):
        try:
            local_config()
            profile = preview_profile(settings.BASE_DIR, settings.DATABASES["default"]["NAME"], options["restore_run_id"])
        except (BackupError, ValueError, OSError) as exc:
            raise CommandError(str(exc)) from None
        env = {**os.environ, "DJANGO_SETTINGS_MODULE": "config.backup_preview", "DARS_RESTORE_RUN": options["restore_run_id"]}
        self.stdout.write("Restored test copy: http://127.0.0.1:8766/ ; database: " + profile["database"])
        subprocess.run([sys.executable, str(settings.BASE_DIR / "manage.py"), "runserver", "127.0.0.1:8766", "--noreload"], env=env,
            check=True, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
