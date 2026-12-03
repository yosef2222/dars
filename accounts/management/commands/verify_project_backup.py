from django.core.management.base import BaseCommand, CommandError
from core.backup import BackupError, verify_backup
import psycopg
import subprocess


class Command(BaseCommand):
    help = "Restore a verified project backup into a newly generated test database, never over the working database."

    def add_arguments(self, parser):
        parser.add_argument("backup_id")

    def handle(self, *args, **options):
        try:
            folder, result = verify_backup(options["backup_id"])
        except (BackupError, OSError, TimeoutError) as exc:
            raise CommandError(str(exc)) from None
        except (psycopg.Error, subprocess.TimeoutExpired) as exc:
            raise CommandError("Restoration check failed (" + type(exc).__name__ + "). Working data was not used as a restore target.") from None
        self.stdout.write(f"Restoration passed: {result['tables']} tables, {result['rows']} rows, {result['files']} private files.")
        self.stdout.write("Isolated database: " + result["database"])
        self.stdout.write("Report: " + str(folder / "result.json"))
