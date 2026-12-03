"""Build and exercise a fresh, loopback-only Linux installation using Docker."""
import asyncio
import argparse
import contextlib
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import traceback
import uuid

import aiohttp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.release import build_release, extract_release


class TokenParser(HTMLParser):
    token = None
    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "input" and values.get("name") == "csrfmiddlewaretoken":
            self.token = values.get("value")


def csrf(body):
    parser = TokenParser()
    parser.feed(body)
    if not parser.token:
        raise ValueError("Expected a CSRF form token")
    return parser.token


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def web_checks(folder, report):
    site = "https://localhost:8871"
    context = ssl.create_default_context(cafile=str(folder / "root.crt"))
    records = []
    report["http"] = {"requests": records}
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=context), timeout=aiohttp.ClientTimeout(total=15),
            cookie_jar=aiohttp.CookieJar(), headers={"Accept-Language": "en"}) as client:
        async def get(path, expected=200, **kwargs):
            async with client.get(site + path, allow_redirects=False, **kwargs) as response:
                body = await response.text()
                records.append({"method": "GET", "path": path, "status": response.status})
                assert response.status == expected, (path, response.status, expected)
                return body, response.headers

        for language, direction in (("ar", "rtl"), ("en", "ltr")):
            body, _ = await get("/", headers={"Accept-Language": language})
            assert f'lang="{language}"' in body and f'dir="{direction}"' in body
        await get("/catalog/")
        for path in ("/.env", "/.local/private/probe.txt", "/private/probe.txt", "/data/emails/", "/health/", "/not-a-real-page/"):
            body, _ = await get(path, 404)
            assert "Traceback" not in body
        for path, minimum in (("/static/app.css", 1000), ("/static/vendor/livekit.js", 100000), ("/static/admin/css/base.css", 1000)):
            body, _ = await get(path)
            assert len(body) >= minimum
        _, headers = await get("/login/", headers={"X-Forwarded-Proto": "http"})
        assert "max-age=3600" in headers.get("Strict-Transport-Security", "")
        assert headers.get("X-Content-Type-Options") == "nosniff" and headers.get("X-Frame-Options") == "DENY"

        async def post(path, data, expected=302):
            async with client.post(site + path, data=data, allow_redirects=False, headers={"Origin": site, "Referer": site + path}) as response:
                await response.read()
                records.append({"method": "POST", "path": path, "status": response.status})
                assert response.status == expected, (path, response.status, expected)
                return response.headers, response.cookies

        password = secrets.token_urlsafe(24)
        email = "installation-learner@example.test"
        body, _ = await get("/register/")
        await post("/register/", {"email": email}, expected=403)
        _, cookies = await post("/register/", {"csrfmiddlewaretoken": csrf(body), "full_name": "Installation trial learner", "email": email,
            "role": "student", "preferred_language": "en", "timezone": "Asia/Muscat", "password1": password, "password2": password})
        session = cookies["dars_deploy_session"]
        assert session["secure"] and session["httponly"] and session["samesite"] == "Lax"
        body, _ = await get("/account/")
        assert "Installation trial learner" in body
        await get("/teaching/review/", 403)
        body, _ = await get("/account/profile/")
        await post("/account/profile/", {"csrfmiddlewaretoken": csrf(body), "full_name": "Installation trial learner", "preferred_language": "ar", "timezone": "Asia/Muscat", "learning_goals": "Synthetic installation check"})
        body, _ = await get("/account/")
        assert 'lang="ar"' in body and 'dir="rtl"' in body
        await post("/logout/", {"csrfmiddlewaretoken": csrf(body)})
        await get("/account/", 302)
        body, _ = await get("/login/")
        await post("/login/", {"csrfmiddlewaretoken": csrf(body), "username": email, "password": password})
        body, _ = await get("/account/")
        assert 'lang="ar"' in body
        await post("/logout/", {"csrfmiddlewaretoken": csrf(body)})
        body, _ = await get("/password-reset/")
        await post("/password-reset/", {"csrfmiddlewaretoken": csrf(body), "email": email})
        try:
            await client.ws_connect(site + "/ws/classroom/" + str(uuid.uuid4()) + "/board/", origin=site)
        except aiohttp.WSServerHandshakeError as exc:
            assert exc.status == 403, ("anonymous websocket", exc.status)
        else:
            raise AssertionError("Anonymous WebSocket unexpectedly accepted")
        async with client.get("http://localhost:8870/login/", allow_redirects=False) as response:
            assert response.status == 308 and response.headers["Location"] == site + "/login/", ("HTTPS redirect", response.status, response.headers.get("Location"))
        report["http"] = {"tls_certificate_verified": True, "languages": ["ar", "en"], "csrf_enforced": True, "secure_session_cookie": True,
            "registration_login_profile_logout": True, "student_reviewer_access_denied": True, "anonymous_websocket_denied": True,
            "http_redirects_to_https": True, "private_paths_denied": True, "static_files_served": True, "requests": records}
        return {"email": email, "password": password}  # Trial memory only, never report/log/archive.


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", action="store_true", help="Also exercise TLS/API/WebRTC with an isolated LiveKit server")
    parser.add_argument("--recording", action="store_true", help="Also exercise the separate TLS audio recording worker with synthetic sources")
    parser.add_argument("--backup", action="store_true", help="Also back up synthetic data and recover into a separate fresh container project")
    parser.add_argument("--board-cluster", action="store_true", help="Exercise the board through two Daphne processes, Redis and real WSS")
    parser.add_argument("--smtp", action="store_true", help="Exercise authenticated STARTTLS delivery and password reset in an isolated mail sink")
    options = parser.parse_args()
    options.video = options.video or options.recording
    if options.backup and options.video:
        parser.error("Run the backup trial separately from video/recording to keep fixture scopes explicit")
    if options.board_cluster and (options.backup or options.video):
        parser.error("Run the two-process board trial separately to keep fixture scopes explicit")
    if options.smtp and (options.backup or options.video or options.board_cluster):
        parser.error("Run the SMTP trial separately to keep fixture scopes explicit")
    if not shutil.which("docker"):
        raise SystemExit("Install and start Docker Desktop (Linux containers) first")
    endpoint = json.loads(subprocess.check_output(["docker", "context", "inspect"], text=True))[0]["Endpoints"]["docker"]["Host"]
    if not endpoint.startswith(("npipe://", "unix://")):
        raise SystemExit("The installation trial requires a local Docker engine")
    for port in ((8870, 8871, 8872, 8873) if options.backup else (8870, 8871)):
        with socket.socket() as probe:
            if os.name == "nt":
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind(("127.0.0.1", port))
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(4)
    folder = ROOT / ".local/deployment-trial" / run_id
    folder.mkdir(parents=True, exist_ok=False)
    project = "dars-trial-" + secrets.token_hex(4)
    values = {name: secrets.token_urlsafe(48) for name in ("DJANGO_SECRET_KEY", "PGPASSWORD", "DB_OWNER_PASSWORD", "REDIS_PASSWORD", "DARS_BACKUP_KEY")}
    values.update(DARS_SITE_URL="https://localhost:8871", DARS_DOMAIN="localhost", DARS_IMAGE_TAG=project,
        DARS_EMAIL_MODE="file", DARS_HTTP_BIND="127.0.0.1:8870", DARS_HTTPS_BIND="127.0.0.1:8871")
    if options.video:
        values.update(CLASSROOM_MODE="remote", LIVEKIT_URL="wss://livekit.test", LIVEKIT_API_URL="https://livekit.test",
            LIVEKIT_API_KEY="trial" + secrets.token_hex(8), LIVEKIT_API_SECRET=secrets.token_urlsafe(48), LIVEKIT_AUTO_CREATE_DISABLED="1")
    if options.recording:
        values["RECORDING_MODE"] = "remote-sdk"
    if options.smtp:
        values.update(DARS_EMAIL_MODE="smtp", EMAIL_HOST="mailpit", EMAIL_PORT="1025", EMAIL_HOST_USER="trial",
            EMAIL_HOST_PASSWORD=secrets.token_urlsafe(48), DEFAULT_FROM_EMAIL="noreply@dars.example.test")
    env_file = folder / ".env"
    env_file.write_text("".join(name + "=" + value + "\n" for name, value in values.items()), encoding="utf-8")
    archive = folder / "dars-source.zip"
    manifest = build_release(ROOT, archive)
    runtime = Path(os.environ["LOCALAPPDATA"]) / "DarsVkr/deployment" / run_id if os.name == "nt" else folder / "extracted"
    source = extract_release(archive, runtime)
    compose = ["docker", "compose", "-p", project, "--env-file", str(env_file), "-f", str(source / "deploy/compose.yaml"), "-f", str(source / "deploy/compose.local-test.yaml")]
    if options.video:
        fixture = runtime / "fixtures"
        fixture.mkdir()
        config = fixture / "livekit.yaml"
        config.write_text("port: 7880\nbind_addresses: ['0.0.0.0']\nrtc:\n  use_external_ip: false\n  tcp_port: 7881\n  port_range_start: 50000\n  port_range_end: 50100\nroom:\n  auto_create: false\nlogging:\n  level: warn\nkeys:\n  " + values["LIVEKIT_API_KEY"] + ": " + values["LIVEKIT_API_SECRET"] + "\n", encoding="utf-8")
        values["LIVEKIT_TEST_CONFIG"] = config.as_posix()
        with env_file.open("a", encoding="utf-8") as output:
            output.write("LIVEKIT_TEST_CONFIG=" + config.as_posix() + "\n")
        compose += ["-f", str(source / "deploy/compose.video-test.yaml"), "--profile", "video"]
    if options.recording:
        # The worker starts after the disposable probe has copied the lab CA.
        compose += ["-f", str(source / "deploy/compose.recording-test.yaml")]
    if options.backup:
        backup_root = runtime / "backups"
        backup_root.mkdir()
        values["DARS_BACKUP_ROOT"] = backup_root.as_posix()
        with env_file.open("a", encoding="utf-8") as output:
            output.write("DARS_BACKUP_ROOT=" + backup_root.as_posix() + "\n")
        compose += ["-f", str(source / "deploy/compose.backup.yaml")]
    if options.board_cluster:
        compose += ["-f", str(source / "deploy/compose.board-test.yaml")]
    if options.smtp:
        from scripts.prepare_smtp_trial import prepare_smtp_trial
        values["DARS_SMTP_FIXTURES"] = prepare_smtp_trial(runtime / "smtp-fixtures")
        values["DARS_SMTP_UID"] = str(os.getuid()) if os.name != "nt" else "10001"
        values["DARS_SMTP_GID"] = str(os.getgid()) if os.name != "nt" else "10001"
        with env_file.open("a", encoding="utf-8") as output:
            for name in ("DARS_SMTP_FIXTURES", "DARS_SMTP_UID", "DARS_SMTP_GID"):
                output.write(name + "=" + values[name] + "\n")
        compose += ["-f", str(source / "deploy/compose.smtp-test.yaml")]
    report = {"started_at_utc": datetime.now(timezone.utc).isoformat(), "run_id": run_id, "project": project, "passed": False,
        "scope": "Fresh local Linux containers with HTTPS, PostgreSQL, Redis, compiled assets and disabled external adapters",
        "source_archive_sha256": digest(archive), "source_files": len(manifest["files"]), "working_data_included": False}
    print("Installation trial: " + run_id, flush=True)
    if options.video:
        report["scope"] = "Local TLS video laboratory plus installation checks; synthetic media, no external accounts or Oman devices"
    if options.recording:
        report["scope"] = "Local TLS video and separate audio worker laboratory; synthetic fixture, no real payment/contract or physical devices"
    if options.backup:
        report["scope"] = "Local container backup and separate recovery project; synthetic documents/audio, no working user data"
    if options.board_cluster:
        report["scope"] = "Two local Daphne containers, shared PostgreSQL/Redis and TLS WSS; synthetic board, no working data or media provider"
    if options.smtp:
        report["scope"] = "Local STARTTLS mail capture and HTTPS password reset; no internet recipients or working data"
    with (folder / "trial.log").open("wb") as log:
        def run(arguments, timeout=300, capture=False, extra_env=None, expected_code=0):
            result = subprocess.run(arguments, cwd=source, env={**os.environ, **values, **(extra_env or {})}, stdout=subprocess.PIPE if capture else log, stderr=log, timeout=timeout)
            if result.returncode != expected_code:
                diagnostic = ""
                if capture:
                    try:
                        failure = json.loads(result.stdout)
                        error_type = failure.get("error_type", "") if isinstance(failure, dict) else ""
                        if failure.get("passed") is False and error_type.isidentifier() and len(error_type) <= 64:
                            diagnostic = "; sanitized error type: " + error_type
                    except (ValueError, TypeError, AttributeError):
                        pass
                raise RuntimeError("Installation command failed: " + arguments[0] + diagnostic + " (see trial.log)")
            return result.stdout
        attempted = False
        try:
            config = json.loads(run(compose + ["config", "--format", "json"], capture=True))
            assert all(port["host_ip"] == "127.0.0.1" for port in config["services"]["proxy"]["ports"])
            assert all(not config["services"][name].get("ports") for name in ("db", "redis", "app"))
            if options.video:
                assert not config["services"]["livekit"].get("ports")
            if options.board_cluster:
                peer = config["services"]["app-peer"]
                assert not peer.get("ports") and peer["read_only"] and peer["cap_drop"] == ["ALL"]
                assert peer["image"] == config["services"]["app"]["image"]
                assert peer["environment"] == config["services"]["app"]["environment"]
            if options.smtp:
                assert config["networks"]["smtp_lab"]["internal"]
                for name in ("mailpit", "mailpit-plain"):
                    assert not config["services"][name].get("ports")
                    assert set(config["services"][name]["networks"]) == {"smtp_lab"}
                    assert config["services"][name]["read_only"]
            assert "DB_OWNER_PASSWORD" not in config["services"]["app"]["environment"]
            print("Building application and proxy from source; dependencies are installed anew", flush=True)
            run(compose + ["build", "app", "proxy"] + (["backup"] if options.backup else []), timeout=1200)
            report["build_completed"] = True
            attempted = True
            print("Starting a new empty database and applying migrations", flush=True)
            run(compose + ["up", "-d", "--no-build", "--wait", "--wait-timeout", "180"], timeout=240)
            probe = ["exec", "-T", "-e", "DARS_INSTALLATION_TRIAL=1", "app", "python", "deploy/check_installation.py"]
            initial = json.loads(run(compose + probe, capture=True))
            assert initial["users"] == 0 and initial["local_email_files"] == 0
            report["initial_database"] = {"users": initial["users"], "tables": initial["tables"], "pending_migrations": initial["pending_migrations"]}
            run(compose + ["cp", "proxy:/data/caddy/pki/authorities/local/root.crt", str(folder / "root.crt")])
            print("Checking HTTPS, registration, sessions, Arabic/English and private files", flush=True)
            trial_login = asyncio.run(web_checks(folder, report))
            result = run(compose + probe, capture=True)
            report["installation"] = json.loads(result)
            assert report["installation"]["users"] == 1 and report["installation"]["local_email_files"] == (0 if options.smtp else 1)
            run(compose + ["exec", "-T", "app", "python", "manage.py", "check", "--deploy"], capture=True)
            report["deployment_checks"] = {"exit_code": 0, "warning_ids": report["installation"]["deployment_check_ids"]}
            if options.smtp:
                from scripts.verify_smtp_delivery import exercise_smtp
                print("Testing authenticated STARTTLS, certificate rejection, EN/AR password reset and one-time links", flush=True)
                report["smtp"] = {}
                asyncio.run(exercise_smtp(folder, compose, run, report["smtp"], trial_login))
            if options.board_cluster:
                from scripts.verify_board_cluster import exercise_board
                print("Testing cross-process WSS, abrupt peer restart, lost notification, Redis restart and access revocation", flush=True)
                report["board_cluster"] = {}
                asyncio.run(exercise_board(folder, compose, run, report["board_cluster"], trial_login))
            if options.backup:
                from scripts.verify_container_backup import exercise_backup
                report["backup"] = {}
                exercise_backup(source, folder, project, compose, values, run, trial_login, report["backup"])
            if options.video:
                print("Testing HTTPS API, two WSS clients, synthetic WebRTC and cached-token rejection", flush=True)
                output = run(compose + ["run", "--rm", "-T", "--no-deps", "media-probe"], capture=True, timeout=180)
                report["video"] = json.loads(output)
                assert report["video"]["passed"], "TLS video probe did not pass; inspect the sanitized video section"
            if options.recording:
                print("Preparing private trial trust and starting the non-root, read-only audio worker", flush=True)
                # Override only the disposable probe command; no host certificate store is changed.
                prep_command = "cp /certs/caddy/pki/authorities/local/root.crt /usr/local/share/ca-certificates/dars-trial.crt; update-ca-certificates >/dev/null 2>&1; exec python deploy/check_remote_recording.py --prepare-trust"
                output = run(compose + ["run", "--rm", "-T", "--no-deps", "recording-probe", "sh", "-ec", prep_command], capture=True)
                assert json.loads(output)["trial_trust_prepared"]
                worker_compose = compose + ["--profile", "recording"]
                run(worker_compose + ["up", "-d", "--no-build", "recording-worker"])
                config = json.loads(run(worker_compose + ["config", "--format", "json"], capture=True))
                worker = config["services"]["recording-worker"]
                assert worker["read_only"] and worker["cap_drop"] == ["ALL"] and not worker.get("ports")
                worker_probe = "import os,json; from pathlib import Path; import django; django.setup(); from django.conf import settings; print(json.dumps({'uid':os.getuid(),'work_root':str(settings.RECORDING_WORK_ROOT),'source_writable':os.access('/app',os.W_OK),'work_writable':os.access(settings.RECORDING_WORK_ROOT,os.W_OK)}))"
                report["recording_worker"] = json.loads(run(worker_compose + ["exec", "-T", "recording-worker", "python", "-c", worker_probe], capture=True))
                assert report["recording_worker"] == {"uid": 10001, "work_root": "/data/recording-work", "source_writable": False, "work_writable": True}
                print("Checking two HTTPS consents, two generated tones, withdrawal, private download and automatic expiry", flush=True)
                output = run(compose + ["run", "--rm", "-T", "--no-deps", "recording-probe"], capture=True, timeout=180)
                report["recording"] = json.loads(output)
                assert report["recording"]["passed"], "TLS recording probe did not pass; inspect the sanitized recording section"
                run(worker_compose + ["stop", "--timeout", "30", "recording-worker"], timeout=45)
                worker_state = json.loads(run(worker_compose + ["ps", "-a", "--format", "json", "recording-worker"], capture=True))
                if isinstance(worker_state, list):
                    worker_state = worker_state[0]
                report["recording_worker"]["shutdown_exit_code"] = worker_state["ExitCode"]
                assert worker_state["ExitCode"] == 0
            report["source_fingerprints"] = {name: digest(source / name) for name in ("Dockerfile", "requirements.txt", "package-lock.json", "deploy/compose.yaml", "config/deployment.py",
                "core/livekit_config.py", "classroom/provider.py", "recordings/services.py", "deploy/check_remote_video.py")}
            if options.recording:
                report["source_fingerprints"].update({name: digest(source / name) for name in ("core/recording_config.py", "core/deployment.py", "config/settings.py",
                    "recordings/capture.py", "recordings/management/commands/run_recording_worker.py", "deploy/compose.recording-test.yaml", "deploy/compose.video-test.yaml",
                    "deploy/Caddyfile.video-test", "deploy/check_remote_recording.py", "scripts/verify_deployment.py")})
                report["source_fingerprints"].update({name: digest(source / name) for name in ("classroom/security.py", "classroom/views.py", "classroom/test_remote.py")})
            if options.backup:
                report["source_fingerprints"].update({name: digest(source / name) for name in ("core/backup_io.py", "core/backup.py", "core/container_backup.py",
                    "deploy/backup_schema.py", "deploy/check_backup_fixture.py", "deploy/compose.backup.yaml", "deploy/compose.restore.yaml",
                    "deploy/Caddyfile.local", "config/restore_deployment.py", "scripts/verify_container_backup.py", "scripts/verify_deployment.py")})
            if options.board_cluster:
                report["source_fingerprints"].update({name: digest(source / name) for name in ("whiteboard/services.py", "whiteboard/consumers.py",
                    "whiteboard/models.py", "whiteboard/routing.py", "classroom/services.py", "config/asgi.py", "config/settings.py", "static/whiteboard.js",
                    "deploy/compose.board-test.yaml", "deploy/Caddyfile.board-test", "deploy/check_board_fixture.py", "scripts/verify_board_cluster.py",
                    "scripts/verify_deployment.py", "core/release.py")})
            if options.smtp:
                report["source_fingerprints"].update({name: digest(source / name) for name in ("core/deployment.py", "core/test_deployment.py", "config/settings.py",
                    "deploy/compose.smtp-test.yaml", "deploy/check_smtp.py", "scripts/prepare_smtp_trial.py", "scripts/verify_smtp_delivery.py", "scripts/verify_deployment.py",
                    "accounts/urls.py", "templates/emails/password_reset.txt", "templates/emails/password_reset_subject.txt")})
            image_json = run(compose + ["images", "--format", "json"], capture=True).decode()
            report["images"] = json.loads(image_json) if image_json.lstrip().startswith("[") else [json.loads(line) for line in image_json.splitlines() if line.strip()]
            report["passed"] = True
        except Exception as exc:
            if options.smtp:
                log.write(traceback.format_exc().encode("utf-8"))
            report["failure"] = {"type": type(exc).__name__, "detail": "SMTP trial failed; see private trial.log" if options.smtp else str(exc)}
            if attempted:
                with contextlib.suppress(Exception):
                    run(compose + ["logs", "--no-color", "--tail", "80"], timeout=30)
        finally:
            if attempted:
                try:
                    run(compose + (["--profile", "recording"] if options.recording else []) + ["down", "--timeout", "30"], timeout=60)
                    report["trial_containers_stopped"] = True
                except Exception:
                    report["trial_containers_stopped"] = False
                    report["passed"] = False
            report["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
            (folder / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Saved: " + str(folder / "report.json"), flush=True)
    print("Installation passed: " + str(report["passed"]), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
