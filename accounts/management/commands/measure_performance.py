import os
import subprocess
import sys

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.backup import BackupError, verify_backup


class Command(BaseCommand):
    help = "Restore a new isolated copy and measure local HTTP and board performance."

    def add_arguments(self, parser):
        parser.add_argument("backup_id")

    def handle(self, *args, **options):
        try:
            folder, _ = verify_backup(options["backup_id"])
        except (BackupError, OSError, ValueError) as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write("New isolated restoration: " + folder.name)
        env = {**os.environ, "DJANGO_SETTINGS_MODULE": "config.performance_test", "DARS_RESTORE_RUN": folder.name, "PYTHONUTF8": "1"}
        result = subprocess.run([sys.executable, "-u", str(settings.BASE_DIR / "scripts/measure_performance.py"), folder.name], cwd=settings.BASE_DIR, env=env)
        if result.returncode:
            raise CommandError("Measurements failed or exceeded the targets. Inspect the saved report and server log.")
