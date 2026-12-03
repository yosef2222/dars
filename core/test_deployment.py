import json
import os
from pathlib import Path
import runpy
import tempfile
from unittest.mock import patch
import zipfile

from django.test import SimpleTestCase, TestCase, override_settings

from .deployment import deployment_profile
from .release import build_release, extract_release


class DeploymentProfileTests(SimpleTestCase):
    def test_redis_network_timeout_exceeds_channels_blocking_wait(self):
        from channels_redis.core import RedisChannelLayer
        from channels_redis.utils import create_pool
        with patch.dict(os.environ, {"DJANGO_READ_ENV_FILE": "0", "DJANGO_DEBUG": "1", "BOARD_REDIS_URL": "redis://redis:6379/0"}):
            configuration = runpy.run_path(str(Path(__file__).resolve().parents[1] / "config/settings.py"))
        layer = RedisChannelLayer(**configuration["CHANNEL_LAYERS"]["default"]["CONFIG"])
        pool = create_pool(layer.hosts[0])
        self.assertGreater(pool.connection_kwargs["socket_timeout"], layer.brpop_timeout)
        self.assertGreater(pool.connection_kwargs["socket_connect_timeout"], 0)

    def environment(self):
        return {"DJANGO_READ_ENV_FILE": "0", "DJANGO_DEBUG": "0", "DJANGO_SECRET_KEY": "abcdefghij1234567890" * 4,
            "DARS_SITE_URL": "https://lessons.example.com", "BOARD_REDIS_URL": "redis://:" + "r" * 40 + "@redis:6379/0",
            "PGHOST": "db", "PGPASSWORD": "p" * 40, "DARS_DATA_ROOT": str(Path(tempfile.gettempdir()).resolve() / "dars-private")}

    def test_https_profile_has_one_exact_origin(self):
        value = deployment_profile(self.environment())
        self.assertEqual(value["hostname"], "lessons.example.com")
        self.assertEqual(value["origin"], "https://lessons.example.com")

    def test_debug_and_local_env_loading_are_refused(self):
        for key in ("DJANGO_DEBUG", "DJANGO_READ_ENV_FILE"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                deployment_profile({**self.environment(), key: "1"})

    def test_http_wildcard_credentials_and_extra_paths_are_refused(self):
        for site in ("http://lessons.example.com", "https://*.example.com", "https://user:password@example.com", "https://example.com/path", "https://example.com?next=evil", "https://example.com:99999", "https://example..com"):
            with self.subTest(site=site), self.assertRaises(ValueError):
                deployment_profile({**self.environment(), "DARS_SITE_URL": site})

    def test_weak_secrets_or_anonymous_redis_are_refused(self):
        for key, value in (("DJANGO_SECRET_KEY", "a" * 80), ("PGPASSWORD", "short"), ("BOARD_REDIS_URL", "redis://redis:6379/0")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                deployment_profile({**self.environment(), key: value})

    def test_unverified_external_adapters_are_refused(self):
        for name, mode in (("PAYMENTS_MODE", "demo"), ("CLASSROOM_MODE", "local"), ("RECORDING_MODE", "local-sdk")):
            with self.subTest(name=name), self.assertRaises(ValueError):
                deployment_profile({**self.environment(), name: mode})

    def test_relative_private_folder_and_incomplete_smtp_are_refused(self):
        for values in ({"DARS_DATA_ROOT": "relative"}, {"DARS_EMAIL_MODE": "smtp"}, {"DARS_EMAIL_MODE": "unknown"}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                deployment_profile({**self.environment(), **values})

    def smtp_environment(self):
        return {**self.environment(), "DARS_EMAIL_MODE": "smtp", "EMAIL_HOST": "smtp.example.test",
            "EMAIL_HOST_USER": "trial", "EMAIL_HOST_PASSWORD": "private-smtp-value", "DEFAULT_FROM_EMAIL": "Dars <noreply@example.test>"}

    def test_smtp_default_and_explicit_port_are_validated(self):
        self.assertEqual(deployment_profile(self.smtp_environment())["smtp_port"], 587)
        self.assertEqual(deployment_profile({**self.smtp_environment(), "EMAIL_PORT": "1025"})["smtp_port"], 1025)

    def test_smtp_invalid_ports_fail_before_a_password_reset_request(self):
        for value in ("", "not-a-port", "0", "-1", "65536"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "SMTP port"):
                deployment_profile({**self.smtp_environment(), "EMAIL_PORT": value})

    def test_smtp_url_and_header_newlines_are_refused_without_disclosing_credentials(self):
        for name, value in (("EMAIL_HOST", "https://smtp.example.test"), ("EMAIL_HOST", " smtp.example.test"),
                ("EMAIL_HOST", "smtp.example.test\n"), ("EMAIL_HOST_USER", "trial\r\n"),
                ("DEFAULT_FROM_EMAIL", "noreply@example.test\nBcc: other@example.test")):
            with self.subTest(name=name), self.assertRaises(ValueError) as error:
                deployment_profile({**self.smtp_environment(), name: value})
            self.assertNotIn("private-smtp-value", str(error.exception))

    def test_recording_requires_validated_remote_video(self):
        from classroom.test_remote import REMOTE
        remote = {name: str(value) for name, value in REMOTE.items() if name.startswith("LIVEKIT_")}
        remote["LIVEKIT_AUTO_CREATE_DISABLED"] = "1"
        values = {**self.environment(), **remote, "CLASSROOM_MODE": "remote", "RECORDING_MODE": "remote-sdk"}
        deployment_profile(values)
        for change in ({"CLASSROOM_MODE": "disabled"}, {"LIVEKIT_URL": "ws://video.example.com"},
                {"LIVEKIT_AUTO_CREATE_DISABLED": "0"}, {"RECORDING_MODE": "local-sdk"}, {"RECORDING_MODE": "unknown"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                deployment_profile({**values, **change})


class SourceReleaseTests(SimpleTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="dars-release-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def test_archive_excludes_data_secrets_environments_and_compiled_files(self):
        for name in (".env", ".local/private/document.pdf", ".venv/credentials.txt", "node_modules/package.json", "accounts/__pycache__/model.pyc", "accounts/.env", "locale/ar/django.mo"):
            self.write(name, "MUST NOT SHIP")
        self.write("manage.py", "# source")
        self.write(".gitignore", ".local/\n.env\n")
        self.write("accounts/models.py", "# source")
        self.write("deploy/.env.example", "# public template")
        self.write("deploy/Caddyfile.video-test", "# public TLS fixture")
        self.write("deploy/Caddyfile.board-test", "# isolated two-process trial")
        archive = self.root / "source.zip"
        manifest = build_release(self.root, archive)
        self.assertEqual(set(manifest["files"]), {".gitignore", "manage.py", "accounts/models.py", "deploy/.env.example", "deploy/Caddyfile.video-test", "deploy/Caddyfile.board-test"})
        destination = extract_release(archive, self.root / "new")
        self.assertEqual((destination / "accounts/models.py").read_text(), "# source")
        self.assertFalse((destination / ".env").exists())

    def test_changed_archive_content_fails_verification(self):
        self.write("manage.py", "# source")
        archive = self.root / "source.zip"
        manifest = build_release(self.root, archive)
        changed = self.root / "changed.zip"
        with zipfile.ZipFile(changed, "w") as output:
            output.writestr("dars/manage.py", "changed source")
            output.writestr("dars/SOURCE-MANIFEST.json", json.dumps(manifest))
        with self.assertRaises(ValueError):
            extract_release(changed, self.root / "new")

    def test_parent_traversal_in_archive_never_writes_outside_destination(self):
        archive = self.root / "source.zip"
        with zipfile.ZipFile(archive, "w") as output:
            output.writestr("dars/../outside.txt", "bad")
        with self.assertRaises(ValueError):
            extract_release(archive, self.root / "new")
        self.assertFalse((self.root / "outside.txt").exists())


@override_settings(CHANNEL_LAYERS={"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}})
class ReadinessTests(TestCase):
    def test_database_and_channel_layer_are_ready(self):
        response = self.client.get("/health/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_unavailable_layer_returns_no_connection_details(self):
        with patch("core.health.get_channel_layer", side_effect=RuntimeError("do-not-expose-this-secret")):
            response = self.client.get("/health/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unavailable"})
        self.assertNotContains(response, "do-not-expose", status_code=503)

    def test_probe_is_read_only(self):
        self.assertEqual(self.client.post("/health/").status_code, 405)
