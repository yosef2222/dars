"""Create/start a project-owned PostgreSQL cluster without touching existing services."""
import hashlib
import os
import secrets
import subprocess
import sys
from pathlib import Path

import psycopg
from dotenv import dotenv_values
from psycopg import sql

ROOT = Path(__file__).resolve().parent.parent
LOCAL = ROOT / ".local"
# Windows PostgreSQL utilities may not handle Cyrillic paths in an ANSI locale.
# Keep the isolated data directory under an ASCII project-specific runtime path.
RUNTIME = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".local"))) / "DarsVkr" / hashlib.sha256(str(ROOT).encode()).hexdigest()[:12]
DATA = RUNTIME / "postgres"


def binaries():
    custom = os.environ.get("POSTGRES_BIN")
    candidates = [Path(custom)] if custom else []
    base = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "PostgreSQL"
    if base.exists():
        candidates.extend(sorted(base.glob("*/bin"), reverse=True))
    for folder in candidates:
        if (folder / "initdb.exe").exists():
            return folder
    raise SystemExit("PostgreSQL binaries not found. Set POSTGRES_BIN or use compose.yaml; see docs/06-running.md.")


def run(command, **kwargs):
    return subprocess.run(command, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0, **kwargs)


def main():
    folder = binaries()
    if "--stop" in sys.argv:
        if (DATA / "PG_VERSION").exists():
            run([str(folder / "pg_ctl.exe"), "stop", "-D", str(DATA), "-m", "fast", "-w"], check=True)
        return
    LOCAL.mkdir(exist_ok=True)
    RUNTIME.mkdir(parents=True, exist_ok=True)
    (LOCAL / "database-location.txt").write_text(str(DATA), encoding="utf-8")
    env_file = ROOT / ".env"
    if not env_file.exists():
        env_file.write_text(
            "DJANGO_SECRET_KEY=" + secrets.token_urlsafe(48) + "\n"
            "DJANGO_DEBUG=1\nDJANGO_ALLOWED_HOSTS=127.0.0.1,localhost\n"
            "PGHOST=127.0.0.1\nPGPORT=55438\nPGDATABASE=dars\nPGUSER=dars_app\n"
            "PGPASSWORD=" + secrets.token_urlsafe(32) + "\n"
            "PLATFORM_MARKET=OM\nPLATFORM_CURRENCY=OMR\nPAYMENT_MERCHANT_COUNTRY=\n",
            encoding="utf-8",
        )
    values = dotenv_values(env_file)
    if values.get("PGHOST") != "127.0.0.1":
        raise SystemExit("Local cluster helper requires PGHOST=127.0.0.1; it does not administer remote databases.")
    if not (DATA / "PG_VERSION").exists():
        password_file = RUNTIME / "init-password"
        password_file.write_text(values["PGPASSWORD"], encoding="utf-8")
        try:
            run([str(folder / "initdb.exe"), "-D", str(DATA), "--username=" + values["PGUSER"], "--pwfile=" + str(password_file), "--auth=scram-sha-256", "--encoding=UTF8", "--locale=C"], check=True, stdout=subprocess.DEVNULL)
        finally:
            password_file.unlink(missing_ok=True)
    status = run([str(folder / "pg_ctl.exe"), "status", "-D", str(DATA)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if status.returncode != 0:
        run([str(folder / "pg_ctl.exe"), "start", "-D", str(DATA), "-l", str(RUNTIME / "postgres.log"), "-o", "-h 127.0.0.1 -p " + str(int(values["PGPORT"])), "-w"], check=True, stdout=subprocess.DEVNULL)
    connection = dict(host=values["PGHOST"], port=values["PGPORT"], user=values["PGUSER"], password=values["PGPASSWORD"], dbname="postgres")
    with psycopg.connect(**connection, autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname=%s", (values["PGDATABASE"],)).fetchone()
        if not exists:
            conn.execute(sql.SQL("CREATE DATABASE {} ENCODING 'UTF8'").format(sql.Identifier(values["PGDATABASE"])))
    print("Project PostgreSQL is ready on 127.0.0.1:" + values["PGPORT"] + ". Existing services were not changed.")


if __name__ == "__main__":
    main()

