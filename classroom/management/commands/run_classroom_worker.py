import time

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

from classroom.provider import require_configuration
from classroom.services import reconcile_classrooms


class Command(BaseCommand):
    help = "Close cancelled and expired LiveKit rooms, retrying failures without client involvement."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")
        parser.add_argument("--interval", type=int, default=5)

    def handle(self, *args, **options):
        require_configuration()
        if not 1 <= options["interval"] <= 60:
            raise CommandError("Interval must be between 1 and 60 seconds.")
        try:
            while True:
                try:
                    result = reconcile_classrooms()
                    if result["closed"] or result["failed"] or options["once"]:
                        self.stdout.write(str(result))
                except Exception as exc:
                    # Provider URLs, credentials and access tokens must not enter logs.
                    self.stderr.write("Classroom cleanup retry required: " + type(exc).__name__)
                    if options["once"]:
                        raise CommandError("Classroom reconciliation failed.") from None
                finally:
                    close_old_connections()
                if options["once"]:
                    break
                time.sleep(options["interval"])
        except KeyboardInterrupt:
            self.stdout.write("Classroom worker stopped.")
