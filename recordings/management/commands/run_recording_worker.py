import asyncio
import logging
import signal
from pathlib import Path

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from recordings.capture import capture_recording
from recordings.services import claim_next, prune_workfiles, require_recorder, sweep


class Command(BaseCommand):
    help = "Run the consent-controlled audio recorder queue; never captures host devices."

    def add_arguments(self, parser):
        parser.add_argument("--concurrency", type=int, default=2)
        parser.add_argument("--cleanup-only", action="store_true", help="Expire files and clean orphan PCM without connecting to LiveKit or claiming jobs")

    def handle(self, *args, **options):
        if not options["cleanup_only"]:
            require_recorder()
        if not 1 <= options["concurrency"] <= 4:
            raise CommandError("Choose 1 to 4 recorder jobs.")
        # Provider errors can contain transport URLs; only our sanitized state
        # codes are persisted. SDK diagnostics are not part of lesson metadata.
        logging.getLogger("livekit").setLevel(logging.CRITICAL)
        try:
            asyncio.run(self.run(options["concurrency"], options["cleanup_only"]))
        except KeyboardInterrupt:
            pass

    async def run(self, concurrency, cleanup_only=False):
        flag = Path(settings.RECORDING_STOP_FILE)
        shutdown, tasks = asyncio.Event(), set()
        loop = asyncio.get_running_loop()
        registered = []
        for signum in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(signum, shutdown.set)
                registered.append(signum)
            except NotImplementedError:  # Windows uses the local stop file.
                pass
        self.stdout.write("Audio cleanup worker ready." if cleanup_only else "Audio worker ready; waiting for two participant consents.")
        try:
            while not shutdown.is_set() and not flag.exists():
                for task in list(tasks):
                    if task.done():
                        tasks.remove(task)
                        try:
                            task.result()
                        except Exception as error:
                            self.stderr.write("Audio job ended unexpectedly: " + type(error).__name__)
                try:
                    await sync_to_async(sweep)()
                    await sync_to_async(prune_workfiles)()
                    while not cleanup_only and len(tasks) < concurrency:
                        job = await sync_to_async(claim_next)()
                        if not job:
                            break
                        tasks.add(asyncio.create_task(capture_recording(*job, shutdown=shutdown)))
                except Exception as error:
                    self.stderr.write("Audio worker retry required: " + type(error).__name__)
                await asyncio.sleep(1)
        finally:
            shutdown.set()
            await asyncio.gather(*tasks, return_exceptions=True)
            for signum in registered:
                loop.remove_signal_handler(signum)
