import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
if os.environ.get("DJANGO_READ_ENV_FILE", "1") == "1":
    load_dotenv(BASE_DIR / ".env")
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY or SECRET_KEY == "replace-with-a-random-local-secret":
    raise ImproperlyConfigured("Set DJANGO_SECRET_KEY in .env; see docs/06-running.md.")
DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")
INSTALLED_APPS = [
    "daphne",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "accounts.apps.AccountsConfig",
    "catalog.apps.CatalogConfig",
    "teachers.apps.TeachersConfig",
    "contracts.apps.ContractsConfig",
    "payments.apps.PaymentsConfig",
    "scheduling.apps.SchedulingConfig",
    "classroom.apps.ClassroomConfig",
    "whiteboard.apps.WhiteboardConfig",
    "recordings.apps.RecordingsConfig",
    "lessons.apps.LessonsConfig",
    "reviews.apps.ReviewsConfig",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "accounts.middleware.AccountPreferencesMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
        "accounts.context_processors.workspace",
    ]},
}]
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"
DATABASES = {"default": {
    "ENGINE": "django.db.backends.postgresql",
    "NAME": os.environ.get("PGDATABASE", "dars"),
    "USER": os.environ.get("PGUSER", "dars_app"),
    "PASSWORD": os.environ.get("PGPASSWORD", ""),
    "HOST": os.environ.get("PGHOST", "127.0.0.1"),
    "PORT": os.environ.get("PGPORT", "55438"),
    "CONN_MAX_AGE": 0,
}}
AUTH_USER_MODEL = "accounts.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator", "OPTIONS": {"user_attributes": ("email", "full_name")}},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LANGUAGE_CODE = "ar"
LANGUAGES = [("ar", "العربية"), ("en", "English")]
USE_I18N = True
LOCALE_PATHS = [BASE_DIR / "locale"]
TIME_ZONE = "UTC"
USE_TZ = True
STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "home"
EMAIL_BACKEND = "django.core.mail.backends.filebased.EmailBackend"
EMAIL_FILE_PATH = BASE_DIR / ".local" / "emails"
DEFAULT_FROM_EMAIL = "Dars <noreply@example.test>"
PASSWORD_RESET_TIMEOUT = 60 * 60
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_SSL_REDIRECT = not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "same-origin"
PLATFORM_MARKET = os.environ.get("PLATFORM_MARKET", "OM")
PLATFORM_CURRENCY = os.environ.get("PLATFORM_CURRENCY", "OMR")
PAYMENT_MERCHANT_COUNTRY = os.environ.get("PAYMENT_MERCHANT_COUNTRY", "")
# The simulator is always disabled when DEBUG=False, including direct service calls.
PAYMENTS_MODE = os.environ.get("PAYMENTS_MODE", "demo" if DEBUG else "disabled")
BOOKING_MIN_NOTICE_HOURS = 1
BOOKING_HORIZON_DAYS = 90
BOOKING_EARLY_CANCEL_HOURS = 24
CLASSROOM_MODE = os.environ.get("CLASSROOM_MODE", "disabled")
LIVEKIT_URL = os.environ.get("LIVEKIT_URL", "")
LIVEKIT_API_URL = os.environ.get("LIVEKIT_API_URL", "")
LIVEKIT_API_KEY = os.environ.get("LIVEKIT_API_KEY", "")
LIVEKIT_API_SECRET = os.environ.get("LIVEKIT_API_SECRET", "")
LIVEKIT_AUTO_CREATE_DISABLED = os.environ.get("LIVEKIT_AUTO_CREATE_DISABLED", "0") == "1"
CLASSROOM_EARLY_MINUTES = 10
CLASSROOM_LATE_MINUTES = 15
CLASSROOM_TOKEN_SECONDS = 120
RECORDING_MODE = os.environ.get("RECORDING_MODE", "disabled")
RECORDING_MAX_SECONDS = 7200
RECORDING_WORK_ROOT = BASE_DIR / ".local" / "recording-work"
RECORDING_STOP_FILE = BASE_DIR / ".local" / "recording-worker.stop"
# Local development runs one ASGI process. Multiple processes require Redis.
BOARD_REDIS_URL = os.environ.get("BOARD_REDIS_URL", "")
if BOARD_REDIS_URL:
    # channels_redis blocks in BZPOPMIN for 5s. redis-py 8 defaults its socket
    # timeout to the same 5s, which can close a healthy idle WebSocket. Leave
    # headroom for the blocking command while retaining bounded network waits.
    CHANNEL_LAYERS = {"default": {"BACKEND": "channels_redis.core.RedisChannelLayer", "CONFIG": {
        "hosts": [{"address": BOARD_REDIS_URL, "socket_timeout": 10, "socket_connect_timeout": 5}], "capacity": 100, "expiry": 30}}}
elif DEBUG:
    CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer", "CONFIG": {"capacity": 100, "expiry": 30}}}
else:
    raise ImproperlyConfigured("Set BOARD_REDIS_URL for a production ASGI deployment.")
BOARD_ALLOWED_ORIGINS = os.environ.get("BOARD_ALLOWED_ORIGINS", "http://127.0.0.1:8765,http://localhost:8765").split(",")
BOARD_HEARTBEAT_SECONDS = 5
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    "private": {"BACKEND": "django.core.files.storage.FileSystemStorage", "OPTIONS": {"location": BASE_DIR / ".local" / "private"}},
}
FILE_UPLOAD_MAX_MEMORY_SIZE = 2 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 2 * 1024 * 1024
DATA_UPLOAD_MAX_NUMBER_FILES = 4

