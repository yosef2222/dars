"""Docker maintenance entry point. No Django, web credentials or public API."""
import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import hmac
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import uuid

import psycopg
from psycopg import sql
from core.backup_io import BackupError, canonical, copy_file, digest_file, fingerprints, inside

ID_PATTERN = r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{8}"


def configuration(env, action):
    expected = ("db", "dars", "dars_app") if action == "create" else ("restore-db", "dars_restore", "dars_owner")
    if tuple(env.get(k) for k in ("PGHOST", "PGDATABASE", "PGUSER")) != expected or env.get("PGPORT", "5432") != "5432":
        raise BackupError("Maintenance database does not match its fixed source/restore profile")
    key = env.get("DARS_BACKUP_KEY", "")
    if len(key) < 50 or len(set(key)) < 10 or "replace" in key.lower():
        raise BackupError("A separate random backup signing key is required")
    if len(env.get("PGPASSWORD", "")) < 32:
        raise BackupError("A maintenance database password is required")
    return {"host": expected[0], "dbname": expected[1], "user": expected[2], "port": "5432", "password": env["PGPASSWORD"]}, key


def signature(payload, key):
    return hmac.new(key.encode(), b"dars-container-backup-v1\0" + canonical(payload), hashlib.sha256).hexdigest()


def write_json(path, value):
    # New names only: incomplete attempts and previous backups are retained.
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as output:
        json.dump(value, output, ensure_ascii=False, indent=2)


def file_references(conn, schema):
    names = set()
    for table, column in schema["file_fields"]:
        query = sql.SQL("SELECT {} FROM {} WHERE {} IS NOT NULL AND {} <> ''").format(
            sql.Identifier(column), sql.Identifier("public", table), sql.Identifier(column), sql.Identifier(column))
        names.update(row[0] for row in conn.execute(query))
    return sorted(names)


def run_pg(name, args, config, *, source=None, target=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
    env.update(PGHOST=config["host"], PGPORT="5432", PGDATABASE=config["dbname"], PGUSER=config["user"],
        PGPASSWORD=config["password"], PGCONNECT_TIMEOUT="5")
    with ExitStack() as stack:
        incoming = stack.enter_context(source.open("rb")) if source else subprocess.DEVNULL
        outgoing = stack.enter_context(os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")) if target else subprocess.DEVNULL
        result = subprocess.run([name, *args], stdin=incoming, stdout=outgoing, stderr=subprocess.PIPE, env=env, timeout=300)
    if result.returncode:
        raise BackupError(name + " failed; no database content or credential is printed")


def create(root, private_root, config, key, schema):
    name = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    folder = inside(root, name)
    folder.mkdir(mode=0o700)
    try:
        with psycopg.connect(**config, connect_timeout=5) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            conn.execute("SET LOCAL TIME ZONE 'UTC'")
            snapshot = conn.execute("SELECT pg_export_snapshot()").fetchone()[0]
            tables = fingerprints(conn)
            files = {name: copy_file(inside(private_root, name), inside(folder / "private", name)) for name in file_references(conn, schema)}
            run_pg("pg_dump", ["--format=custom", "--no-password", "--snapshot=" + snapshot], config, target=folder / "database.dump")
        payload = {"format": 2, "id": name, "created_at_utc": datetime.now(timezone.utc).isoformat(), "source_database": "dars",
            "scope": "container-database-and-referenced-private-files", "tables": tables, "files": files,
            "application_schema": schema, "dump": digest_file(folder / "database.dump"), "configuration_secrets_included": False}
        write_json(folder / "manifest.json", {"payload": payload, "signature": signature(payload, key)})
        return name, payload
    except Exception:
        (folder / "INCOMPLETE.txt").write_text("Incomplete backup. Retry with a new ID.\n", encoding="utf-8")
        raise


def check(root, name, key, schema):
    if not isinstance(name, str) or not re.fullmatch(ID_PATTERN, name):
        raise BackupError("Invalid container backup ID")
    folder = inside(root, name)
    manifest = folder / "manifest.json"
    try:
        if not manifest.is_file() or manifest.stat().st_size > 10 * 1024 * 1024 or (folder / "INCOMPLETE.txt").exists():
            raise BackupError("No completed container backup manifest")
        envelope = json.loads(manifest.read_text(encoding="utf-8"))
        payload = envelope["payload"]
        if (not hmac.compare_digest(envelope["signature"], signature(payload, key)) or payload["format"] != 2
                or payload["id"] != name or payload["scope"] != "container-database-and-referenced-private-files"
                or payload["source_database"] != "dars" or payload["application_schema"] != schema):
            raise BackupError("Container backup signature or application schema mismatch")
        if digest_file(inside(folder, "database.dump")) != payload["dump"]:
            raise BackupError("Container database dump was changed")
        for filename, expected in payload["files"].items():
            if digest_file(inside(folder / "private", filename)) != expected:
                raise BackupError("Container private file was changed")
    except (KeyError, TypeError, ValueError, OSError) as error:
        raise BackupError("Container backup validation failed") from error
    return folder, payload


def restore(root, name, target_private, config, key, schema):
    # Validate before any connection/SQL or file writes to the recovery target.
    folder, payload = check(root, name, key, schema)
    if config["host"] != "restore-db" or config["dbname"] != "dars_restore":
        raise BackupError("Restore is restricted to the separate recovery database")
    with psycopg.connect(**config, connect_timeout=5) as conn:
        if conn.execute("SELECT EXISTS(SELECT 1 FROM pg_tables WHERE schemaname='public')").fetchone()[0]:
            raise BackupError("Recovery database is not empty; no overwrite is supported")
    if target_private.exists() and any(target_private.iterdir()):
        raise BackupError("Recovery private directory is not empty; no overwrite is supported")
    target_private.mkdir(parents=True, exist_ok=True, mode=0o700)
    run_pg("pg_restore", ["--exit-on-error", "--single-transaction", "--no-owner", "--no-acl", "--no-password", "--dbname=dars_restore"], config, source=folder / "database.dump")
    with psycopg.connect(**config, connect_timeout=5) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL TIME ZONE 'UTC'")
        actual = fingerprints(conn)
        if actual != payload["tables"] or file_references(conn, schema) != sorted(payload["files"]):
            raise BackupError("Restored database contents or file references differ from the signed snapshot")
    for filename, expected in payload["files"].items():
        target = inside(target_private, filename)
        if copy_file(inside(folder / "private", filename), target) != expected or digest_file(target) != expected:
            raise BackupError("Restored private file checksum mismatch")
        target.chmod(0o600)
        for parent in target.parents:
            if parent == target_private.parent:
                break
            parent.chmod(0o700)
    return payload


def summary(payload):
    return {"backup_id": payload["id"], "tables": len(payload["tables"]), "rows": sum(t["rows"] for t in payload["tables"].values()),
        "files": len(payload["files"]), "file_bytes": sum(f["bytes"] for f in payload["files"].values()), "dump_bytes": payload["dump"]["bytes"]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["create", "check", "restore"])
    parser.add_argument("backup_id", nargs="?")
    options = parser.parse_args()
    os.umask(0o077)
    try:
        if not Path("/.dockerenv").exists():
            raise BackupError("Use the dedicated Docker maintenance image")
        config, key = configuration(os.environ, "create" if options.action in {"create", "check"} else "restore")
        schema = json.loads(Path("/tools/backup-fields.json").read_text(encoding="utf-8"))
        if options.action == "create":
            _, payload = create(Path("/backups"), Path("/source-data/private"), config, key, schema)
        elif options.action == "check":
            _, payload = check(Path("/backups"), options.backup_id, key, schema)
        else:
            payload = restore(Path("/backups"), options.backup_id, Path("/data/private"), config, key, schema)
        print(json.dumps({"passed": True, "action": options.action, **summary(payload)}))
        return 0
    except Exception as error:
        # SQL errors can contain user data. Never print their messages/tracebacks.
        print(json.dumps({"passed": False, "error_type": type(error).__name__}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
