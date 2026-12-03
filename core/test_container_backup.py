from pathlib import Path
import tempfile
from unittest.mock import patch, MagicMock

from django.test import SimpleTestCase
from .backup_io import BackupError, digest_file
from .container_backup import check, configuration, restore, signature, write_json


class ContainerBackupTests(SimpleTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="dars-container-backup-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.key = "a-separated-test-signing-key-0123456789-abcdefghijklmnopqrstuvwxyz"
        self.schema = {"file_fields": [["documents", "file"]], "migrations_sha256": "a" * 64}
        self.name = "20261019T100000Z-abcdef12"
        self.folder = self.root / self.name
        (self.folder / "private/documents").mkdir(parents=True)
        (self.folder / "database.dump").write_bytes(b"synthetic dump")
        self.document = self.folder / "private/documents/fixture.pdf"
        self.document.write_bytes(b"synthetic document")
        self.payload = {"format": 2, "id": self.name, "scope": "container-database-and-referenced-private-files",
            "source_database": "dars", "application_schema": self.schema,
            "dump": digest_file(self.folder / "database.dump"), "files": {"documents/fixture.pdf": digest_file(self.document)}, "tables": {}}
        self.sign()

    def sign(self):
        manifest = self.folder / "manifest.json"
        if manifest.exists():
            manifest.unlink()
        write_json(manifest, {"payload": self.payload, "signature": signature(self.payload, self.key)})

    def environment(self, **changes):
        return {"PGHOST": "db", "PGDATABASE": "dars", "PGUSER": "dars_app", "PGPASSWORD": "p" * 40,
            "DARS_BACKUP_KEY": self.key, **changes}

    def test_only_fixed_separate_database_profiles_are_allowed(self):
        configuration(self.environment(), "create")
        configuration(self.environment(PGHOST="restore-db", PGDATABASE="dars_restore", PGUSER="dars_owner"), "restore")
        for action, changes in (("restore", {}), ("create", {"PGHOST": "127.0.0.1"}), ("create", {"PGUSER": "dars_owner"}),
                ("restore", {"PGHOST": "db", "PGDATABASE": "dars_restore"}), ("create", {"PGPORT": "55438"})):
            with self.subTest(action=action, changes=changes), self.assertRaises(BackupError):
                configuration(self.environment(**changes), action)

    def test_separate_strong_signing_key_is_required(self):
        for key in ("", "short", "a" * 64, "replace-with-a-longer-but-not-random-0123456789-secret-value"):
            with self.subTest(key=key), self.assertRaises(BackupError):
                configuration(self.environment(DARS_BACKUP_KEY=key), "create")

    def test_valid_signed_backup_is_accepted(self):
        _, payload = check(self.root, self.name, self.key, self.schema)
        self.assertEqual(payload, self.payload)

    def test_malformed_changed_and_wrong_key_backups_are_rejected(self):
        for damage in ("dump", "file", "manifest", "key", "incomplete"):
            with self.subTest(damage=damage):
                dump = self.folder / "database.dump"
                dump.write_bytes(b"synthetic dump")
                self.document.write_bytes(b"synthetic document")
                marker = self.folder / "INCOMPLETE.txt"
                marker.unlink(missing_ok=True)
                self.sign()
                key = self.key
                if damage == "dump": dump.write_bytes(b"changed dump")
                if damage == "file": self.document.write_bytes(b"changed file")
                if damage == "manifest": (self.folder / "manifest.json").write_text("{}")
                if damage == "key": key = "different key"
                if damage == "incomplete": marker.touch()
                with self.assertRaises(BackupError):
                    check(self.root, self.name, key, self.schema)

    def test_application_schema_must_match(self):
        with self.assertRaises(BackupError):
            check(self.root, self.name, self.key, {**self.schema, "migrations_sha256": "b" * 64})

    def test_signed_traversal_paths_and_bad_ids_are_rejected(self):
        for name in ("../outside", "/absolute", "not-an-id"):
            with self.assertRaises(BackupError): check(self.root, name, self.key, self.schema)
        self.payload["files"] = {"../outside": {"bytes": 1, "sha256": "0" * 64}}
        self.sign()
        with self.assertRaises(BackupError): check(self.root, self.name, self.key, self.schema)

    def test_bad_archive_never_connects_or_copies_to_recovery(self):
        self.document.write_bytes(b"tampered")
        with patch("core.container_backup.psycopg.connect") as connect, patch("core.container_backup.run_pg") as run:
            with self.assertRaises(BackupError):
                restore(self.root, self.name, self.root / "target", {}, self.key, self.schema)
            connect.assert_not_called()
            run.assert_not_called()
            self.assertFalse((self.root / "target").exists())

    def test_restore_cannot_target_source_or_an_existing_database(self):
        with patch("core.container_backup.psycopg.connect") as connect:
            with self.assertRaises(BackupError):
                restore(self.root, self.name, self.root / "target", {"host": "db", "dbname": "dars"}, self.key, self.schema)
            connect.assert_not_called()
        conn = MagicMock()
        conn.execute.return_value.fetchone.return_value = (True,)
        with patch("core.container_backup.psycopg.connect") as connect, patch("core.container_backup.run_pg") as run:
            connect.return_value.__enter__.return_value = conn
            with self.assertRaises(BackupError):
                restore(self.root, self.name, self.root / "target", {"host": "restore-db", "dbname": "dars_restore"}, self.key, self.schema)
            run.assert_not_called()

    def test_existing_recovery_files_are_never_overwritten(self):
        target = self.root / "target"
        target.mkdir()
        document = target / "keep.txt"
        document.write_bytes(b"preserve")
        conn = MagicMock()
        conn.execute.return_value.fetchone.return_value = (False,)
        with patch("core.container_backup.psycopg.connect") as connect, patch("core.container_backup.run_pg") as run:
            connect.return_value.__enter__.return_value = conn
            with self.assertRaises(BackupError):
                restore(self.root, self.name, target, {"host": "restore-db", "dbname": "dars_restore"}, self.key, self.schema)
            run.assert_not_called()
        self.assertEqual(document.read_bytes(), b"preserve")
