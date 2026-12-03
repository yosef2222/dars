"""Validate deployment inputs without importing Django or reading local secrets."""
import re
from pathlib import Path
from urllib.parse import urlsplit
from .livekit_config import validate_livekit
from .recording_config import validate_recording


def deployment_profile(env):
    if env.get("DJANGO_READ_ENV_FILE") != "0" or env.get("DJANGO_DEBUG") != "0":
        raise ValueError("Deployment requires DJANGO_READ_ENV_FILE=0 and DJANGO_DEBUG=0")
    key = env.get("DJANGO_SECRET_KEY", "")
    if len(key) < 50 or len(set(key)) < 10 or "replace" in key.lower():
        raise ValueError("Generate a new random deployment secret of at least 50 characters")
    site = env.get("DARS_SITE_URL", "")
    try:
        parsed = urlsplit(site)
        hostname, port = parsed.hostname, parsed.port
    except ValueError:
        raise ValueError("DARS_SITE_URL must be an HTTPS origin") from None
    if (parsed.scheme != "https" or not hostname or parsed.username or parsed.password or parsed.path not in ("", "/")
            or parsed.query or parsed.fragment or not re.fullmatch(r"[a-z0-9]+(?:[a-z0-9.-]*[a-z0-9])?", hostname)
            or ".." in hostname or (port is not None and not 1 <= port <= 65535)):
        raise ValueError("DARS_SITE_URL must be one HTTPS origin without a path or credentials")
    redis = urlsplit(env.get("BOARD_REDIS_URL", ""))
    if redis.scheme not in ("redis", "rediss") or not redis.hostname or not redis.password or len(redis.password) < 32:
        raise ValueError("Deployment requires a password-protected Redis URL")
    if len(env.get("PGPASSWORD", "")) < 32 or not env.get("PGHOST"):
        raise ValueError("Set the deployment database host and a new random database password")
    if env.get("PAYMENTS_MODE", "disabled") != "disabled":
        raise ValueError("This deployment profile keeps payments disabled until regional integration")
    video_mode = env.get("CLASSROOM_MODE", "disabled")
    if video_mode != "disabled":
        if video_mode != "remote":
            raise ValueError("Deployment supports only disabled or remote video")
        validate_livekit(video_mode, False, env.get("LIVEKIT_URL", ""), env.get("LIVEKIT_API_URL", ""),
            env.get("LIVEKIT_API_KEY", ""), env.get("LIVEKIT_API_SECRET", ""), env.get("LIVEKIT_AUTO_CREATE_DISABLED") == "1")
    recording_mode = env.get("RECORDING_MODE", "disabled")
    if recording_mode != "disabled":
        validate_recording(recording_mode, video_mode, False)
    data = Path(env.get("DARS_DATA_ROOT", ""))
    if not data.is_absolute():
        raise ValueError("DARS_DATA_ROOT must be an absolute private data directory")
    email_mode = env.get("DARS_EMAIL_MODE", "file")
    if email_mode not in ("file", "smtp"):
        raise ValueError("DARS_EMAIL_MODE must be file or smtp")
    if email_mode == "smtp" and not all(env.get(name) for name in ("EMAIL_HOST", "EMAIL_HOST_USER", "EMAIL_HOST_PASSWORD", "DEFAULT_FROM_EMAIL")):
        raise ValueError("SMTP requires host, credentials and DEFAULT_FROM_EMAIL")
    smtp_port = None
    if email_mode == "smtp":
        try:
            smtp_port = int(env.get("EMAIL_PORT", "587"))
        except (ValueError, TypeError):
            raise ValueError("SMTP port must be an integer from 1 to 65535") from None
        if not 1 <= smtp_port <= 65535:
            raise ValueError("SMTP port must be an integer from 1 to 65535")
        for name in ("EMAIL_HOST", "EMAIL_HOST_USER", "DEFAULT_FROM_EMAIL"):
            if any(char in env[name] for char in "\r\n"):
                raise ValueError("SMTP host, username and sender cannot contain newlines")
        host = env["EMAIL_HOST"]
        if host != host.strip() or "://" in host or "/" in host:
            raise ValueError("SMTP host must be a hostname, not a URL")
    origin = "https://" + hostname + (":" + str(port) if port is not None else "")
    return {"origin": origin, "hostname": hostname, "data": data, "email_mode": email_mode, "smtp_port": smtp_port}
