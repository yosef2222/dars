import json
import asyncio
import tempfile
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase, override_settings

from .performance import distribution, meets_target, prepare_pairs, require_performance_copy, rtt_within_budget


class PerformanceMeasurementTests(SimpleTestCase):
    def test_percentile_uses_nearest_rank_including_small_samples(self):
        self.assertEqual(distribution(list(range(100, 0, -1))), {"count": 100, "p50_ms": 50, "p95_ms": 95, "max_ms": 100})
        self.assertEqual(distribution([42])["p95_ms"], 42)
        self.assertEqual(distribution([])["p95_ms"], None)

    def test_target_rejects_missing_responses_and_errors(self):
        summary = distribution([100] * 20)
        self.assertTrue(meets_target(summary, 20, 500, []))
        self.assertFalse(meets_target(summary, 21, 500, []))
        self.assertFalse(meets_target(summary, 20, 500, ["HTTP 302"]))
        self.assertFalse(meets_target(distribution([]), 0, 500, []))
        self.assertFalse(meets_target(distribution([501] * 20), 20, 500, []))

    def test_rtt_condition_rejects_even_one_outlier_or_missing_probes(self):
        self.assertTrue(rtt_within_budget([50, 70, 100]))
        self.assertFalse(rtt_within_budget([60] * 100 + [101]))
        self.assertFalse(rtt_within_budget([]))
        self.assertFalse(rtt_within_budget([float("nan")]))

    def test_source_profile_refused_before_any_fixture_changes(self):
        with override_settings(PERFORMANCE_TEST=False), self.assertRaises(ValueError):
            prepare_pairs()

    def isolated_settings(self):
        temporary = tempfile.TemporaryDirectory(prefix="dars-performance-test-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        run_id = "b" * 32
        database = "dars_restorecheck_" + run_id[:16]
        folder = root / ".local/restore-check" / run_id
        (folder / "private").mkdir(parents=True)
        (folder / "result.json").write_text(json.dumps({"status": "passed", "database": database}), encoding="utf-8")
        override = override_settings(BASE_DIR=root, PERFORMANCE_TEST=True, BACKUP_PREVIEW=True, DEBUG=True,
            STORAGES={"private": {"OPTIONS": {"location": folder / "private"}}},
            CLASSROOM_MODE="disabled", RECORDING_MODE="disabled", PAYMENTS_MODE="demo")
        override.enable()
        self.addCleanup(override.disable)
        databases = patch.object(settings, "DATABASES", {"default": {"NAME": database, "HOST": "127.0.0.1"}})
        databases.start()
        self.addCleanup(databases.stop)
        environment = patch.dict("os.environ", {"DARS_RESTORE_RUN": run_id})
        environment.start()
        self.addCleanup(environment.stop)
        return folder

    def test_verified_isolated_profile_is_accepted(self):
        folder = self.isolated_settings()
        self.assertEqual(require_performance_copy()["folder"], folder)

    def test_wrong_database_is_refused(self):
        self.isolated_settings()
        with patch.object(settings, "DATABASES", {"default": {"NAME": "dars", "HOST": "127.0.0.1"}}), self.assertRaises(ValueError):
            require_performance_copy()

    def test_shared_private_storage_is_refused(self):
        self.isolated_settings()
        with override_settings(STORAGES={"private": {"OPTIONS": {"location": "shared"}}}), self.assertRaises(ValueError):
            require_performance_copy()

    def test_external_media_profile_is_refused(self):
        self.isolated_settings()
        with override_settings(CLASSROOM_MODE="livekit"), self.assertRaises(ValueError):
            require_performance_copy()

    def test_existing_load_fixture_history_is_never_reset(self):
        folder = self.isolated_settings()
        marker = folder / "LOAD-TEST.txt"
        marker.write_text("existing measurement", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            prepare_pairs()
        self.assertEqual(marker.read_text(encoding="utf-8"), "existing measurement")

    def test_load_copy_notice_matches_enabled_demo_payments(self):
        with override_settings(PERFORMANCE_TEST=True, BACKUP_PREVIEW=True):
            response = self.client.get("/", HTTP_ACCEPT_LANGUAGE="en")
            self.assertContains(response, "Load test copy")
            self.assertNotContains(response, "Video, recording and payments are disabled here.")


class BoardDatabaseSchedulingTests(SimpleTestCase):
    async def test_independent_jobs_can_progress_together(self):
        from whiteboard.consumers import BoardConsumer
        barrier = Barrier(2)
        def work():
            barrier.wait(timeout=3)
            return "finished"
        self.assertEqual(await asyncio.gather(BoardConsumer.database_job(work), BoardConsumer.database_job(work)), ["finished", "finished"])

    async def test_disconnect_waits_for_a_running_database_job(self):
        from whiteboard.consumers import BoardConsumer
        started, finish, cleaned = Event(), Event(), Event()
        def work():
            started.set()
            finish.wait(timeout=3)
            cleaned.set()
        task = asyncio.create_task(BoardConsumer.database_job(work))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            task.cancel()
            await asyncio.sleep(0)
            self.assertFalse(task.done())
        finally:
            finish.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(cleaned.is_set())
