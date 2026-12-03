"""Storage and SQL snapshot helpers shared by local and container backups."""
import hashlib
import json
import os
from pathlib import Path
from psycopg import sql


class BackupError(Exception):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def digest_file(path):
    digest = hashlib.sha256()
    size = 0
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
            size += len(block)
    return {"sha256": digest.hexdigest(), "bytes": size}


def inside(root, relative):
    root = Path(root).resolve()
    # File names come from the database/manifest, never allow absolute/traversal paths.
    if not isinstance(relative, str) or not relative or "\\" in relative or ":" in relative:
        raise BackupError("Invalid relative path")
    parts = relative.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise BackupError("Invalid relative path")
    candidate = root.joinpath(*parts)
    if not candidate.resolve().is_relative_to(root) or candidate.is_symlink():
        raise BackupError("Path escaped the data directory")
    return candidate


def fingerprints(conn):
    """Hash complete canonical row values, not merely table sizes."""
    result = {}
    names = [row[0] for row in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")]
    for name in names:
        digest, count = hashlib.sha256(), 0
        query = sql.SQL("SELECT to_jsonb(t)::text FROM {} AS t ORDER BY to_jsonb(t)::text").format(sql.Identifier("public", name))
        with conn.cursor() as cursor:
            cursor.execute(query)
            while rows := cursor.fetchmany(200):
                for row in rows:
                    value = row[0].encode("utf-8")
                    digest.update(len(value).to_bytes(8, "big"))
                    digest.update(value)
                    count += 1
        result[name] = {"rows": count, "sha256": digest.hexdigest()}
    return result


def copy_file(source, target):
    before = source.stat()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".copying")
    digest, size = hashlib.sha256(), 0
    with source.open("rb") as input_file, os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as output_file:
        for block in iter(lambda: input_file.read(1024 * 1024), b""):
            output_file.write(block)
            digest.update(block)
            size += len(block)
    after = source.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or size != before.st_size:
        raise BackupError("A private file changed while copying; retry the backup")
    temporary.replace(target)
    return {"sha256": digest.hexdigest(), "bytes": size}

