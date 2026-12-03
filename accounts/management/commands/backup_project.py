from django.core.management.base import BaseCommand, CommandError
from core.backup import BackupError, create_backup
import psycopg
import subprocess


class Command(BaseCommand):
    help = "Back up the localhost development database and its referenced private files."

    def handle(self, *args, **options):
        try:
            folder, payload = create_backup()
        except (BackupError, OSError, TimeoutError) as exc:
            raise CommandError(str(exc)) from None
        except (psycopg.Error, subprocess.TimeoutExpired) as exc:
            raise CommandError("Backup failed (" + type(exc).__name__ + "). No complete copy was published.") from None
        self.stdout.write("Backup ID: " + payload["id"])
        self.stdout.write(f"Tables: {len(payload['tables'])}; private files: {len(payload['files'])}")
        self.stdout.write("Saved: " + str(folder))
