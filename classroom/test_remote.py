import jwt
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from core.deployment import deployment_profile
from core.livekit_config import validate_livekit
from recordings.services import require_recorder
from scheduling.models import Booking
from payments.models import Order
from .provider import require_configuration
from .tests import ClassroomFixtures, LOCAL

REMOTE = {"DEBUG": False, "PAYMENTS_MODE": "disabled", "CLASSROOM_MODE": "remote", "RECORDING_MODE": "disabled",
    "LIVEKIT_URL": "wss://video.example.com", "LIVEKIT_API_URL": "https://video.example.com",
    "LIVEKIT_API_KEY": "test-remote-key", "LIVEKIT_API_SECRET": "test-remote-secret-with-more-than-32-characters", "LIVEKIT_AUTO_CREATE_DISABLED": True}


class RemoteConfigurationTests(SimpleTestCase):
    @override_settings(**REMOTE)
    def test_tls_remote_configuration_is_valid_with_debug_off(self):
        require_configuration()

    @override_settings(**REMOTE)
    def test_mixed_content_wrong_authority_and_bad_urls_are_refused(self):
        for changes in ({"LIVEKIT_URL": "ws://video.example.com"}, {"LIVEKIT_API_URL": "http://video.example.com"},
                {"LIVEKIT_API_URL": "https://different.example.com"}, {"LIVEKIT_API_URL": "https://video.example.com:8443"},
                {"LIVEKIT_URL": "wss://user:secret@video.example.com"}, {"LIVEKIT_API_URL": "https://video.example.com?secret=hidden"},
                {"LIVEKIT_URL": "wss://video.example.com/path"}, {"LIVEKIT_URL": "wss://video.example.com:99999"}):
            with self.subTest(changes=changes), override_settings(**changes), self.assertRaises(ValidationError) as raised:
                require_configuration()
            self.assertNotIn("hidden", str(raised.exception))

    def test_ip_literals_localhost_and_numeric_shortcuts_are_refused(self):
        for hostname in ("127.0.0.1", "10.0.0.1", "8.8.8.8", "127.1", "0177.0.0.1", "0x7f.1", "localhost", "video.localhost", "video.local", "video.internal"):
            with self.subTest(hostname=hostname), self.assertRaises(ValueError):
                validate_livekit("remote", False, "wss://" + hostname, "https://" + hostname, REMOTE["LIVEKIT_API_KEY"], REMOTE["LIVEKIT_API_SECRET"], True)

    @override_settings(**REMOTE)
    def test_debug_weak_credentials_and_missing_room_policy_are_refused(self):
        for changes in ({"DEBUG": True}, {"LIVEKIT_API_KEY": ""}, {"LIVEKIT_API_SECRET": "short"}, {"LIVEKIT_AUTO_CREATE_DISABLED": False}, {"CLASSROOM_MODE": "unknown"}):
            with self.subTest(changes=changes), override_settings(**changes), self.assertRaises(ValidationError):
                require_configuration()

    def test_default_tls_port_and_explicit_443_are_equivalent(self):
        validate_livekit("remote", False, "wss://video.example.com:443", "https://video.example.com", REMOTE["LIVEKIT_API_KEY"], REMOTE["LIVEKIT_API_SECRET"], True)

    @override_settings(**LOCAL)
    def test_local_mode_still_requires_debug_and_loopback(self):
        require_configuration()
        with override_settings(DEBUG=False), self.assertRaises(ValidationError):
            require_configuration()

    @override_settings(**REMOTE)
    def test_remote_video_does_not_enable_local_recording(self):
        for mode in ("disabled", "local-sdk"):
            with override_settings(RECORDING_MODE=mode), self.assertRaises(ValidationError):
                require_recorder()

    def test_deployment_accepts_complete_remote_video_configuration(self):
        from pathlib import Path
        import tempfile
        values = {"DJANGO_READ_ENV_FILE": "0", "DJANGO_DEBUG": "0", "DJANGO_SECRET_KEY": "abcdefghij1234567890" * 4,
            "DARS_SITE_URL": "https://lessons.example.com", "BOARD_REDIS_URL": "redis://:" + "r" * 40 + "@redis:6379/0",
            "PGHOST": "db", "PGPASSWORD": "p" * 40, "DARS_DATA_ROOT": str(Path(tempfile.gettempdir()).resolve()),
            **{name: value for name, value in REMOTE.items() if name.startswith("LIVEKIT_") or name == "CLASSROOM_MODE"}, "LIVEKIT_AUTO_CREATE_DISABLED": "1"}
        self.assertEqual(deployment_profile(values)["hostname"], "lessons.example.com")
        with self.assertRaises(ValueError):
            deployment_profile({**values, "LIVEKIT_API_SECRET": ""})


@override_settings(**LOCAL)
class RemoteClassroomTests(ClassroomFixtures, TestCase):
    def setUp(self):
        self.setup_classroom()

    def non_demo_fixture(self):
        # Test database only: represents an already verified provider payment.
        # This is not a public/demo command and performs no bank transaction.
        Order.objects.filter(pk=self.credit.order_id).update(is_demo=False)
        Booking.objects.filter(pk=self.booking.pk).update(is_demo=False)

    @override_settings(**REMOTE)
    def remote_access(self, actor=None):
        return self.access(actor)

    def test_demo_booking_cannot_enter_remote_room(self):
        with self.assertRaises(ValidationError):
            self.remote_access()

    def test_remote_tokens_keep_booking_scope_and_limited_grants(self):
        self.non_demo_fixture()
        access = self.remote_access()
        token = jwt.decode(access["token"], REMOTE["LIVEKIT_API_SECRET"], algorithms=["HS256"], issuer=REMOTE["LIVEKIT_API_KEY"])
        self.assertEqual(access["url"], REMOTE["LIVEKIT_URL"])
        self.assertEqual(token["video"]["room"], access["room"])
        self.assertFalse(token["video"]["roomCreate"])
        self.assertFalse(token["video"]["roomAdmin"])
        self.assertFalse(token["video"]["roomRecord"])
        self.assertEqual(token["video"]["canPublishSources"], ["camera", "microphone"])
        self.assertLessEqual(token["exp"] - token["nbf"], 120)

    def test_remote_mode_does_not_bypass_participant_or_account_checks(self):
        self.non_demo_fixture()
        with self.assertRaises(PermissionDenied):
            self.remote_access(self.reviewer)
        self.teacher.is_active = False
        self.teacher.save(update_fields=["is_active"])
        with self.assertRaises(ValidationError):
            self.remote_access()

    def policy_sources(self, response):
        self.assertEqual(response.status_code, 200)
        policy = response["Content-Security-Policy"]
        return next(part.split()[1:] for part in policy.split(";") if part.strip().startswith("connect-src "))

    @override_settings(**REMOTE)
    def test_remote_page_allows_exact_tls_media_and_board_origins(self):
        self.non_demo_fixture()
        self.client.force_login(self.student)
        response = self.client.get(reverse("classroom", args=[self.booking.pk]), secure=True)
        sources = self.policy_sources(response)
        self.assertEqual(set(sources), {"'self'", "wss://testserver", "wss://video.example.com", "https://video.example.com"})
        self.assertNotIn(REMOTE["LIVEKIT_API_SECRET"], response["Content-Security-Policy"])

    def test_local_page_keeps_exact_loopback_media_and_board_origins(self):
        self.client.force_login(self.student)
        sources = self.policy_sources(self.client.get(reverse("classroom", args=[self.booking.pk])))
        self.assertEqual(set(sources), {"'self'", "ws://testserver", "ws://127.0.0.1:7880", "http://127.0.0.1:7880"})

    @override_settings(**{**REMOTE, "LIVEKIT_URL": "wss://video.example.com:8443/", "LIVEKIT_API_URL": "https://video.example.com:8443/"})
    def test_remote_policy_preserves_configured_port_and_removes_root_path(self):
        self.non_demo_fixture()
        self.client.force_login(self.student)
        sources = self.policy_sources(self.client.get(reverse("classroom", args=[self.booking.pk]), secure=True, HTTP_HOST="testserver:9443"))
        self.assertEqual(set(sources), {"'self'", "wss://testserver:9443", "wss://video.example.com:8443", "https://video.example.com:8443"})

    @override_settings(**{**REMOTE, "LIVEKIT_URL": "wss://video.example.com; connect-src *"})
    def test_invalid_media_configuration_never_enters_policy(self):
        self.non_demo_fixture()
        self.client.force_login(self.student)
        sources = self.policy_sources(self.client.get(reverse("classroom", args=[self.booking.pk]), secure=True))
        self.assertEqual(set(sources), {"'self'", "wss://testserver"})

    @override_settings(CLASSROOM_MODE="disabled", LIVEKIT_URL="wss://obsolete.example.com")
    def test_disabled_media_does_not_authorize_a_stored_endpoint(self):
        self.client.force_login(self.student)
        sources = self.policy_sources(self.client.get(reverse("classroom", args=[self.booking.pk])))
        self.assertEqual(set(sources), {"'self'", "ws://testserver"})

    @override_settings(ALLOWED_HOSTS=["testserver"])
    def test_untrusted_request_host_cannot_add_a_board_origin(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse("classroom", args=[self.booking.pk]), HTTP_HOST="untrusted.example.com")
        self.assertEqual(response.status_code, 400)
