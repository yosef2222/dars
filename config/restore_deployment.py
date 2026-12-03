"""Isolated, loopback-only recovery preview; media and email delivery disabled."""
from .deployment import *

if (DATABASES["default"]["HOST"] != "restore-db" or DATABASES["default"]["NAME"] != "dars_restore"
        or CSRF_TRUSTED_ORIGINS != ["https://localhost:8873"]
        or any(mode != "disabled" for mode in (PAYMENTS_MODE, CLASSROOM_MODE, RECORDING_MODE))):
    raise ImproperlyConfigured("Recovery preview requires its separate database and disabled external adapters")
BACKUP_PREVIEW = True
SESSION_COOKIE_NAME = "dars_restore_session"
CSRF_COOKIE_NAME = "dars_restore_csrf"
LANGUAGE_COOKIE_NAME = "dars_restore_language"
EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
