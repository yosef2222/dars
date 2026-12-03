"""Separate local settings for inspecting a restored copy, never the source."""
from .settings import *
from core.restore_profile import preview_profile

try:
    _run_id = os.environ.get("DARS_RESTORE_RUN", "")
    _profile = preview_profile(BASE_DIR, DATABASES["default"]["NAME"], _run_id)
except (ValueError, OSError) as exc:
    raise ImproperlyConfigured(str(exc)) from None

BACKUP_PREVIEW = True
DATABASES = {"default": {**DATABASES["default"], "NAME": _profile["database"]}}
STORAGES = {**STORAGES, "private": {"BACKEND": "django.core.files.storage.FileSystemStorage", "OPTIONS": {"location": _profile["private"]}}}
EMAIL_FILE_PATH = _profile["folder"] / "emails"
SESSION_COOKIE_NAME = "dars_restore_session_" + _run_id[:8]
CSRF_COOKIE_NAME = "dars_restore_csrf_" + _run_id[:8]
LANGUAGE_COOKIE_NAME = "dars_restore_language_" + _run_id[:8]
CLASSROOM_MODE = "disabled"
RECORDING_MODE = "disabled"
PAYMENTS_MODE = "disabled"
