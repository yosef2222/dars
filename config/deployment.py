"""HTTPS deployment candidate, with optional validated remote LiveKit."""
from .settings import *
from core.deployment import deployment_profile

try:
    _deployment = deployment_profile(os.environ)
except ValueError as exc:
    raise ImproperlyConfigured(str(exc)) from None

ALLOWED_HOSTS = [_deployment["hostname"]]
CSRF_TRUSTED_ORIGINS = [_deployment["origin"]]
BOARD_ALLOWED_ORIGINS = [_deployment["origin"]]
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_NAME = "dars_deploy_session"
CSRF_COOKIE_NAME = "dars_deploy_csrf"
LANGUAGE_COOKIE_NAME = "dars_deploy_language"
SECURE_HSTS_SECONDS = 3600
# Domain-wide and preload commitments require a separate deliberate decision.
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False
STATIC_URL = "/static/"
STORAGES = {**STORAGES, "private": {"BACKEND": "django.core.files.storage.FileSystemStorage", "OPTIONS": {
    "location": _deployment["data"] / "private", "file_permissions_mode": 0o600, "directory_permissions_mode": 0o700}}}
EMAIL_FILE_PATH = _deployment["data"] / "emails"
RECORDING_WORK_ROOT = _deployment["data"] / "recording-work"
RECORDING_STOP_FILE = _deployment["data"] / "recording-worker.stop"
if _deployment["email_mode"] == "smtp":
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_HOST = os.environ["EMAIL_HOST"]
    EMAIL_HOST_USER = os.environ["EMAIL_HOST_USER"]
    EMAIL_HOST_PASSWORD = os.environ["EMAIL_HOST_PASSWORD"]
    EMAIL_PORT = _deployment["smtp_port"]
    EMAIL_USE_TLS = True
    EMAIL_TIMEOUT = 10
    DEFAULT_FROM_EMAIL = os.environ["DEFAULT_FROM_EMAIL"]
