"""Local data backups. Restoration checks always create a new isolated database."""
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import uuid
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg import sql
from django.apps import apps
from django.conf import settings
from django.core.files.storage import storages
from django.db import models
from .backup_io import BackupError, canonical, copy_file, digest_file, fingerprints, inside


def roots():
    base = Path(settings.BASE_DIR).resolve()
    for relative in (".local", ".local/backups", ".local/restore-check"):
        candidate = base / relative
        if candidate.exists() and (candidate.is_symlink() or not candidate.resolve().is_relative_to(base)):
            raise BackupError("Local data directories must stay inside the project")
    return base / ".local/backups", base / ".local/restore-check"


def local_config():
    db = settings.DATABASES["default"]
    if getattr(settings, "BACKUP_PREVIEW", False) or not settings.DEBUG or db["ENGINE"] != "django.db.backends.postgresql" or db["HOST"] != "127.0.0.1":
        raise BackupError("This command supports only the localhost development database")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", db["NAME"]):
        raise BackupError("Use a plain local database name, not a connection string")
    if not hasattr(storages["private"], "path"):
        raise BackupError("This command requires local private file storage")
    return {"host": db["HOST"], "port": db["PORT"], "user": db["USER"], "password": db["PASSWORD"], "dbname": db["NAME"]}


def binary(name):
    # Reuse the existing Windows PostgreSQL installation; no software is downloaded.
    if os.name == "nt":
        from scripts.local_database import binaries
        return str(binaries() / (name + ".exe"))
    value = shutil.which(name)
    if not value:
        raise BackupError(f"{name} is not installed")
    return value


def pg_environment(config):
    # Do not inherit a service/DSN/options override that could redirect restoration.
    env = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
    env.update(PGHOST=str(config["host"]), PGPORT=str(config["port"]), PGUSER=str(config["user"]),
        PGPASSWORD=str(config["password"]), PGDATABASE=str(config["dbname"]), PGCONNECT_TIMEOUT="5")
    return env


def run_pg(name, args, config, *, input_file=None, output_file=None):
    # Python opens Unicode paths; native Windows tools receive inherited handles.
    # No binary dump is ever sent to the terminal.
    with ExitStack() as stack:
        incoming = stack.enter_context(Path(input_file).open("rb")) if input_file else subprocess.DEVNULL
        outgoing = stack.enter_context(Path(output_file).open("xb")) if output_file else subprocess.DEVNULL
        result = subprocess.run([binary(name), *args], env=pg_environment(config), stdin=incoming, stdout=outgoing,
            stderr=subprocess.PIPE, timeout=120, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    if result.returncode:
        # Neither credential strings nor SQL rows are printed on failure.
        raise BackupError(f"{name} failed with exit code {result.returncode}")


def referenced_files(conn):
    names = set()
    for model in apps.get_models():
        for field in model._meta.local_fields:
            if isinstance(field, models.FileField):
                query = sql.SQL("SELECT {} FROM {} WHERE {} IS NOT NULL AND {} <> ''").format(
                    sql.Identifier(field.column), sql.Identifier(model._meta.db_table), sql.Identifier(field.column), sql.Identifier(field.column))
                names.update(row[0] for row in conn.execute(query))
    return sorted(names)


def signature(payload):
    return hmac.new(settings.SECRET_KEY.encode(), b"dars-backup-v1\0" + canonical(payload), hashlib.sha256).hexdigest()


def write_json(path, value):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def create_backup():
    config = local_config()
    backup_root, _ = roots()
    backup_root.mkdir(parents=True, exist_ok=True)
    name = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    folder = backup_root / name
    folder.mkdir(mode=0o700)
    try:
        with psycopg.connect(**config) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            conn.execute("SET LOCAL TIME ZONE 'UTC'")
            snapshot = conn.execute("SELECT pg_export_snapshot()").fetchone()[0]
            tables = fingerprints(conn)
            files = {}
            private_root = Path(storages["private"].location).resolve()
            for file_name in referenced_files(conn):
                source = inside(private_root, file_name)
                target = inside(folder / "private", file_name)
                files[file_name] = copy_file(source, target)
            # Keep the exporting transaction open until pg_dump has finished.
            run_pg("pg_dump", ["--format=custom", "--no-password", "--snapshot=" + snapshot], config, output_file=folder / "database.dump")
        payload = {"format": 1, "id": name, "created_at": datetime.now(timezone.utc).isoformat(), "source_database": config["dbname"],
            "tables": tables, "files": files, "dump": digest_file(folder / "database.dump"),
            "scope": "database-and-referenced-private-files", "secrets_included": False}
        write_json(folder / "manifest.json", {"payload": payload, "signature": signature(payload)})
        return folder, payload
    except Exception:
        (folder / "INCOMPLETE.txt").write_text("Backup did not complete. No valid manifest was published. Retry without reusing this directory.\n", encoding="utf-8")
        raise


def checked_backup(name):
    if not isinstance(name, str) or not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{8}", name):
        raise BackupError("Choose a backup ID produced by backup_project")
    backup_root, _ = roots()
    folder = inside(backup_root, name)
    manifest = folder / "manifest.json"
    if not manifest.is_file() or manifest.stat().st_size > 10 * 1024 * 1024:
        raise BackupError("The backup has no valid manifest")
    try:
        envelope = json.loads(manifest.read_text(encoding="utf-8"))
        payload = envelope["payload"]
        if not hmac.compare_digest(envelope["signature"], signature(payload)) or payload["format"] != 1 or payload["id"] != name:
            raise BackupError("Backup manifest signature mismatch")
        if (folder / "INCOMPLETE.txt").exists() or digest_file(folder / "database.dump") != payload["dump"]:
            raise BackupError("The database dump is incomplete or damaged")
        for file_name, expected in payload["files"].items():
            if digest_file(inside(folder / "private", file_name)) != expected:
                raise BackupError("A private file is missing or damaged")
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise BackupError("The backup cannot be validated") from exc
    return folder, payload


def verify_backup(name):
    config = local_config()
    folder, payload = checked_backup(name)
    _, restore_root = roots()
    restore_root.mkdir(parents=True, exist_ok=True)
    run_id = uuid.uuid4().hex
    target = restore_root / run_id
    target.mkdir(mode=0o700)
    database = "dars_restorecheck_" + run_id[:16]
    if database == config["dbname"] or database.startswith("test_"):
        raise BackupError("Unsafe verification database")
    result = {"backup_id": name, "database": database, "status": "failed", "private_root": str(target / "private")}
    try:
        admin = {**config, "dbname": "postgres"}
        with psycopg.connect(**admin, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0 ENCODING 'UTF8'").format(sql.Identifier(database)))
        restored = {**config, "dbname": database}
        run_pg("pg_restore", ["--exit-on-error", "--single-transaction", "--no-owner", "--no-acl", "--no-password", "--dbname=" + database], restored, input_file=folder / "database.dump")
        with psycopg.connect(**restored) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            conn.execute("SET LOCAL TIME ZONE 'UTC'")
            actual = fingerprints(conn)
            if actual != payload["tables"]:
                raise BackupError("Restored table contents do not match the backup snapshot")
            restored_references = referenced_files(conn)
            if restored_references != sorted(payload["files"]):
                raise BackupError("Restored file references do not match the manifest")
        for file_name, expected in payload["files"].items():
            destination = inside(target / "private", file_name)
            if copy_file(inside(folder / "private", file_name), destination) != expected or digest_file(destination) != expected:
                raise BackupError("Restored private file checksum mismatch")
        result.update(status="passed", tables=len(actual), rows=sum(table["rows"] for table in actual.values()),
            files=len(payload["files"]), file_bytes=sum(file["bytes"] for file in payload["files"].values()),
            table_contents_match=True, private_files_match=True, source_database_not_restored_over=True)
    finally:
        write_json(target / "result.json", result)
    return target, result
