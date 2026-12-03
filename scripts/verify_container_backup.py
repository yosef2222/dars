"""Backup/recovery branch of verify_deployment.py --backup (new lab only)."""
import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import secrets
import shutil
import ssl

import aiohttp
from scripts.verify_deployment import csrf


async def check_restored_web(folder, login, fixture):
    site = "https://localhost:8873"
    context = ssl.create_default_context(cafile=str(folder / "restore-root.crt"))
    facts = {"tls_verified": True}
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=context), cookie_jar=aiohttp.CookieJar(),
            timeout=aiohttp.ClientTimeout(total=15), headers={"Accept-Language": "en"}) as client:
        async def get(path, expected=200, **kwargs):
            async with client.get(site + path, allow_redirects=False, **kwargs) as response:
                body = await response.read()
                assert response.status == expected, (path, response.status, expected)
                return body, response.headers
        for attempt in range(30):
            try:
                body, _ = await get("/")
                break
            except aiohttp.ClientConnectorError:
                if attempt == 29:
                    raise
                await asyncio.sleep(.25)
        assert b"Restored test copy" in body
        for language, direction in (("en", "ltr"), ("ar", "rtl")):
            body, _ = await get("/", headers={"Accept-Language": language})
            assert f'dir="{direction}"'.encode() in body
        body, _ = await get("/login/")
        async with client.post(site + "/login/", data={"csrfmiddlewaretoken": csrf(body.decode()), "username": login["email"],
                "password": login["password"]}, headers={"Origin": site}, allow_redirects=False) as response:
            await response.read()
            assert response.status == 302 and response.cookies["dars_restore_session"]["secure"]
        body, _ = await get("/account/")
        assert b"Installation trial learner" in body and b'dir="rtl"' in body
        audio, headers = await get(fixture["audio_url"])
        assert hashlib.sha256(audio).hexdigest() == fixture["audio_sha256"] and len(audio) == fixture["audio_bytes"]
        assert "no-store" in headers["Cache-Control"]
        partial, _ = await get(fixture["audio_url"], expected=206, headers={"Range": "bytes=0-43"})
        assert partial == audio[:44]
        for path in ("/private/unreferenced.txt", "/private/", "/.env", "/data/", "/teaching/review/"):
            await get(path, 403 if path == "/teaching/review/" else 404)
        # Creating a new user also exercises restored database sequences.
        await get("/logout/", expected=405)
        body, _ = await get("/account/")
        async with client.post(site + "/logout/", data={"csrfmiddlewaretoken": csrf(body.decode())}, headers={"Origin": site}, allow_redirects=False) as response:
            await response.read()
            assert response.status == 302
        body, _ = await get("/register/")
        password = secrets.token_urlsafe(24)
        async with client.post(site + "/register/", data={"csrfmiddlewaretoken": csrf(body.decode()), "email": "restored-new-learner@example.test",
                "full_name": "New user in recovery only", "role": "student", "preferred_language": "en", "timezone": "Asia/Muscat",
                "password1": password, "password2": password}, headers={"Origin": site}, allow_redirects=False) as response:
            await response.read()
            assert response.status == 302
        await get("/account/")
        facts.update(restored_copy_notice=True, languages=["en", "ar"], original_password_login=True,
            learner_profile_restored=True, audio_sha256_match=True, audio_range_206=True, private_paths_denied=True,
            reviewer_access_denied=True, new_user_after_restore=True)
    return facts


def exercise_backup(source, folder, project, compose, values, run, login, facts):
    facts.update(passed=False, started_at_utc=datetime.now(timezone.utc).isoformat(), synthetic=True, working_data_used=False)
    backup_root = Path(values["DARS_BACKUP_ROOT"])
    recovery_project = "dars-recovery-" + secrets.token_hex(4)
    recovery_env = {**values, **{name: secrets.token_urlsafe(48) for name in ("DJANGO_SECRET_KEY", "PGPASSWORD", "DB_OWNER_PASSWORD", "REDIS_PASSWORD")}}
    recovery_env["DARS_SITE_URL"] = "https://localhost:8873"
    recovery_file = folder / "recovery.env"
    recovery = ["docker", "compose", "-p", recovery_project, "--env-file", str(recovery_file), "-f", str(source / "deploy/compose.restore.yaml")]
    attempted = False
    def restore_run(args, **kwargs):
        return run(recovery + args, extra_env=recovery_env, **kwargs)
    snapshot_code = "import os,json; import django; django.setup(); from django.db import connection; from core.backup_io import fingerprints; connection.ensure_connection(); print(json.dumps(fingerprints(connection.connection)))"
    try:
        facts["phase"] = "synthetic_fixture"
        fixture = json.loads(run(compose + ["exec", "-T", "-e", "DARS_BACKUP_TRIAL=1", "app", "python", "deploy/check_backup_fixture.py"], capture=True))
        before = json.loads(run(compose + ["exec", "-T", "app", "python", "-c", snapshot_code], capture=True))
        print("Creating a signed snapshot of the synthetic database and four referenced files", flush=True)
        facts["phase"] = "create_signed_backup"
        created = json.loads(run(compose + ["run", "--rm", "-T", "--no-deps", "backup"], capture=True))
        assert created["passed"] and created["files"] == 4
        backup_id = created["backup_id"]
        facts.update(created=created, backup_directory=str(backup_root / backup_id))
        checked = json.loads(run(compose + ["run", "--rm", "-T", "--no-deps", "backup", "check", backup_id], capture=True))
        assert checked["passed"]
        facts["signed_backup_checked"] = True
        container = run(compose + ["ps", "-q", "proxy"], capture=True).decode().strip()
        recovery_env.update(DARS_BACKUP_ID=backup_id, DARS_RESTORE_PROXY_IMAGE=run(["docker", "inspect", "--format", "{{.Config.Image}}", container], capture=True).decode().strip())
        recovery_file.write_text("".join(key + "=" + value + "\n" for key, value in recovery_env.items()), encoding="utf-8")
        config = json.loads(restore_run(["config", "--format", "json"], capture=True))
        assert all(p["host_ip"] == "127.0.0.1" for p in config["services"]["proxy"]["ports"])
        assert config["networks"]["default"]["internal"]
        assert set(config["services"]["proxy"]["networks"]) == {"default", "preview"}
        assert all(set(config["services"][name]["networks"]) == {"default"} for name in ("app", "restore-db", "redis", "restore"))
        assert all(not config["services"][name].get("ports") for name in ("app", "restore-db", "redis", "restore"))
        assert all(not volume.get("external") for volume in config["volumes"].values())
        assert all(volume["name"].startswith(recovery_project + "_") for volume in config["volumes"].values())
        facts["recovery_project"] = recovery_project
        facts["new_volumes_and_internal_network"] = True
        facts["phase"] = "negative_integrity_checks"
        wrong = json.loads(run(compose + ["run", "--rm", "-T", "--no-deps", "backup", "check", backup_id],
            extra_env={"DARS_BACKUP_KEY": secrets.token_urlsafe(48)}, expected_code=1, capture=True))
        assert wrong == {"passed": False, "error_type": "BackupError"}
        facts["wrong_signing_key_rejected"] = True
        damaged_root = backup_root.parent / "damaged-backups"
        damaged_root.mkdir()
        shutil.copytree(backup_root / backup_id, damaged_root / backup_id)
        dump = damaged_root / backup_id / "database.dump"
        original = dump.read_bytes()
        dump.write_bytes(original + b"synthetic damage")
        damaged = json.loads(run(compose + ["run", "--rm", "-T", "--no-deps", "backup", "check", backup_id],
            extra_env={"DARS_BACKUP_ROOT": damaged_root.as_posix()}, expected_code=1, capture=True))
        assert damaged == {"passed": False, "error_type": "BackupError"}
        facts["damaged_dump_rejected"] = True
        dump.write_bytes(original)
        pdf = next((damaged_root / backup_id / "private").rglob("*.pdf"))
        pdf.write_bytes(b"synthetic private file corruption")
        attempted = True
        # A DB container does not exist yet: validation must fail before SQL.
        damaged_restore = json.loads(run(recovery + ["run", "--rm", "-T", "--no-deps", "restore"],
            extra_env={**recovery_env, "DARS_BACKUP_ROOT": damaged_root.as_posix()}, expected_code=1, capture=True))
        assert damaged_restore == {"passed": False, "error_type": "BackupError"}
        facts["damaged_private_file_rejected_before_database_start"] = True
        facts["phase"] = "new_recovery_project"
        print("Restoring into a different empty database and private volume, with new runtime secrets", flush=True)
        restore_run(["up", "-d", "--wait", "--wait-timeout", "180"], timeout=240)
        restored = json.loads(restore_run(["logs", "--no-log-prefix", "restore"], capture=True))
        assert restored["passed"] and restored["tables"] == created["tables"] and restored["files"] == 4
        facts["restored"] = restored
        facts["table_contents_and_private_files_match"] = True
        runtime_code = "import os,json; import django; django.setup(); from django.conf import settings; from pathlib import Path; print(json.dumps({'uid':os.getuid(),'preview':settings.BACKUP_PREVIEW,'debug':settings.DEBUG,'video':settings.CLASSROOM_MODE,'recording':settings.RECORDING_MODE,'payments':settings.PAYMENTS_MODE,'unreferenced_exists':Path('/data/private/unreferenced.txt').exists(),'temporary_pcm_exists':Path('/data/recording-work/unreferenced.wav').exists(),'email_backend':settings.EMAIL_BACKEND}))"
        runtime = json.loads(restore_run(["exec", "-T", "app", "python", "-c", runtime_code], capture=True))
        assert runtime == {"uid": 10001, "preview": True, "debug": False, "video": "disabled", "recording": "disabled", "payments": "disabled",
            "unreferenced_exists": False, "temporary_pcm_exists": False, "email_backend": "django.core.mail.backends.dummy.EmailBackend"}
        facts["recovered_runtime"] = runtime
        correction_probe = "import json; import django; django.setup(); from django.db.models import Sum; from lessons.models import OutcomeCorrection,AccrualAdjustment; from lessons.ledger import booking_balance; item=OutcomeCorrection.objects.first(); print(json.dumps({'corrections':OutcomeCorrection.objects.count(),'adjustments':AccrualAdjustment.objects.count(),'net_adjustment':str(AccrualAdjustment.objects.aggregate(total=Sum('amount'))['total']),'lesson_balance':str(booking_balance(item.outcome.booking_id))}))"
        history = json.loads(restore_run(["exec", "-T", "app", "python", "-c", correction_probe], capture=True))
        assert history == {"corrections": 2, "adjustments": 2, "net_adjustment": "0.000", "lesson_balance": "7.125"}
        facts["correction_history_restored"] = history
        restore_run(["cp", "proxy:/data/caddy/pki/authorities/local/root.crt", str(folder / "restore-root.crt")])
        facts["phase"] = "recovered_https_site"
        print("Checking the recovered HTTPS site, original password, private audio and new registration", flush=True)
        facts["https"] = asyncio.run(check_restored_web(folder, login, fixture))
        target_before = json.loads(restore_run(["exec", "-T", "app", "python", "-c", snapshot_code], capture=True))
        rejected = json.loads(restore_run(["run", "--rm", "-T", "--no-deps", "restore"], expected_code=1, capture=True))
        assert rejected == {"passed": False, "error_type": "BackupError"}
        target_after = json.loads(restore_run(["exec", "-T", "app", "python", "-c", snapshot_code], capture=True))
        assert target_before == target_after
        facts["existing_recovery_database_not_overwritten"] = True
        after = json.loads(run(compose + ["exec", "-T", "app", "python", "-c", snapshot_code], capture=True))
        assert before == after
        facts["source_tables_unchanged"] = True
        facts["phase"] = "complete"
        facts["passed"] = True
    finally:
        if attempted:
            try:
                restore_run(["down", "--timeout", "15"], timeout=60)
                facts["recovery_containers_stopped"] = True
            except Exception:
                facts["recovery_containers_stopped"] = False
                facts["passed"] = False
        facts["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
    assert facts["passed"]
