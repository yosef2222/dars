import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from .backup import BackupError, checked_backup, copy_file, digest_file, inside, local_config, pg_environment, signature, verify_backup, write_json
from .restore_profile import preview_profile


class BackupValidationTests(SimpleTestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dars-backup-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        override = override_settings(BASE_DIR=self.root, SECRET_KEY="isolated-backup-test-key")
        override.enable()
        self.addCleanup(override.disable)
        self.name = "20261018T120000Z-abcdef12"
        self.folder = self.root / ".local/backups" / self.name
        self.folder.mkdir(parents=True)
        (self.folder / "database.dump").write_bytes(b"isolated dump fixture")
        document = self.folder / "private/contracts/example.pdf"
        document.parent.mkdir(parents=True)
        document.write_bytes(b"%PDF-synthetic-backup-test")
        self.payload = {"format": 1, "id": self.name, "tables": {"example": {"rows": 1, "sha256": "example"}},
            "dump": digest_file(self.folder / "database.dump"), "files": {"contracts/example.pdf": digest_file(document)}}
        self.sign()

    def sign(self):
        write_json(self.folder / "manifest.json", {"payload": self.payload, "signature": signature(self.payload)})

    def test_valid_manifest_and_file_contents(self):
        folder, payload = checked_backup(self.name)
        self.assertEqual(folder, self.folder)
        self.assertEqual(payload["files"], self.payload["files"])

    def test_changed_manifest_is_rejected(self):
        path = self.folder / "manifest.json"
        value = json.loads(path.read_text(encoding="utf-8"))
        value["payload"]["tables"]["example"]["rows"] = 2
        path.write_text(json.dumps(value), encoding="utf-8")
        with self.assertRaises(BackupError):
            checked_backup(self.name)

    def test_changed_dump_or_private_file_is_rejected(self):
        path = self.folder / "database.dump"
        original = path.read_bytes()
        path.write_bytes(b"damaged")
        with self.assertRaises(BackupError):
            checked_backup(self.name)
        path.write_bytes(original)
        (self.folder / "private/contracts/example.pdf").write_bytes(b"changed")
        with self.assertRaises(BackupError):
            checked_backup(self.name)

    def test_incomplete_or_wrong_secret_manifest_is_rejected(self):
        marker = self.folder / "INCOMPLETE.txt"
        marker.write_text("failed", encoding="utf-8")
        with self.assertRaises(BackupError):
            checked_backup(self.name)
        marker.unlink()
        with override_settings(SECRET_KEY="different-test-key"), self.assertRaises(BackupError):
            checked_backup(self.name)

    def test_traversal_and_absolute_names_are_rejected(self):
        for name in ("../secret", "/absolute", "C:/secret", "a/../b", "a\\b", "a//b", ""):
            with self.subTest(name=name), self.assertRaises(BackupError):
                inside(self.root, name)
        with self.assertRaises(BackupError):
            checked_backup("../outside")
        self.payload["files"] = {"../outside": {"bytes": 0, "sha256": "x"}}
        self.sign()
        with self.assertRaises(BackupError):
            checked_backup(self.name)

    def test_bad_backup_never_opens_a_database_connection(self):
        (self.folder / "database.dump").write_bytes(b"changed")
        with patch("core.backup.local_config", return_value={}), patch("core.backup.psycopg.connect") as connect:
            with self.assertRaises(BackupError):
                verify_backup(self.name)
            connect.assert_not_called()

    def test_copy_hashes_bytes_and_detects_concurrent_change(self):
        source = self.folder / "private/contracts/example.pdf"
        target = self.root / "copied/document.pdf"
        self.assertEqual(copy_file(source, target), digest_file(source))
        before = source.stat()
        changed = SimpleNamespace(st_size=before.st_size + 1, st_mtime_ns=before.st_mtime_ns + 1)
        original_stat = Path.stat
        calls = []
        def changing_stat(path, *args, **kwargs):
            if path == source:
                calls.append(1)
                return before if len(calls) == 1 else changed
            return original_stat(path, *args, **kwargs)
        with patch.object(Path, "stat", changing_stat):
            with self.assertRaises((BackupError, OSError)):
                copy_file(source, self.root / "changed.pdf")

    def test_pg_environment_discards_service_and_options_overrides(self):
        config = {"host": "127.0.0.1", "port": 55438, "user": "demo", "password": "isolated-not-a-real-password", "dbname": "isolated_restore"}
        with patch.dict("os.environ", {"PGSERVICE": "unexpected", "PGOPTIONS": "unexpected", "PGDATABASE": "wrong"}):
            env = pg_environment(config)
        self.assertNotIn("PGSERVICE", env)
        self.assertNotIn("PGOPTIONS", env)
        self.assertEqual(env["PGDATABASE"], "isolated_restore")

    def test_remote_and_production_profiles_are_rejected(self):
        with override_settings(DEBUG=False), self.assertRaises(BackupError):
            local_config()

    def prepare_preview(self):
        run_id = "a" * 32
        folder = self.root / ".local/restore-check" / run_id
        (folder / "private").mkdir(parents=True)
        report = folder / "result.json"
        write_json(report, {"status": "passed", "database": "dars_restorecheck_" + run_id[:16]})
        return run_id, folder, report

    def test_preview_accepts_only_the_generated_isolated_database(self):
        run_id, folder, report = self.prepare_preview()
        profile = preview_profile(self.root, "dars", run_id)
        self.assertEqual(profile["private"], folder / "private")
        self.assertEqual(profile["database"], "dars_restorecheck_" + run_id[:16])
        write_json(report, {"status": "passed", "database": "dars"})
        with self.assertRaises(ValueError):
            preview_profile(self.root, "dars", run_id)
        with self.assertRaises(ValueError):
            preview_profile(self.root, "dars", "../outside")

    def test_preview_rejects_failed_and_malformed_reports(self):
        run_id, _, report = self.prepare_preview()
        write_json(report, {"status": "failed", "database": "dars_restorecheck_" + run_id[:16]})
        with self.assertRaises(ValueError):
            preview_profile(self.root, "dars", run_id)
        write_json(report, [])
        with self.assertRaises(ValueError):
            preview_profile(self.root, "dars", run_id)

    def test_restored_copy_notice_is_separate_from_the_working_site(self):
        with override_settings(BACKUP_PREVIEW=True):
            response = self.client.get("/", HTTP_ACCEPT_LANGUAGE="en")
            self.assertContains(response, "Restored test copy")
            self.assertContains(response, "Video, recording and payments are disabled here.")
        with override_settings(BACKUP_PREVIEW=False):
            self.assertNotContains(self.client.get("/", HTTP_ACCEPT_LANGUAGE="en"), "Restored test copy")
