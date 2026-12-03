"""Validate operator-controlled endpoints without DNS or network side effects."""
import ipaddress
import re
from urllib.parse import urlsplit


def validate_livekit(mode, debug, signal_url, api_url, key, secret, auto_create_disabled=False):
    if mode not in {"local", "remote"} or not key or len(secret) < 32:
        raise ValueError("LiveKit is not configured")
    try:
        signal, api = urlsplit(signal_url), urlsplit(api_url)
        for endpoint in (signal, api):
            if (not endpoint.hostname or endpoint.username or endpoint.password or endpoint.path not in {"", "/"}
                    or endpoint.query or endpoint.fragment or endpoint.port == 0):
                raise ValueError("Invalid LiveKit endpoint")
            _ = endpoint.port
    except ValueError:
        raise ValueError("Invalid LiveKit endpoint") from None
    if mode == "local":
        if not debug or signal.scheme != "ws" or api.scheme != "http" or any(endpoint.hostname != "127.0.0.1" for endpoint in (signal, api)):
            raise ValueError("Local LiveKit requires DEBUG and loopback endpoints")
        return
    if debug or signal.scheme != "wss" or api.scheme != "https" or auto_create_disabled is not True:
        raise ValueError("Remote LiveKit requires DEBUG=False, TLS and disabled room auto-creation")
    host = signal.hostname
    if api.hostname != host or (signal.port or 443) != (api.port or 443):
        raise ValueError("LiveKit API and signalling must use the same authority")
    if ("." not in host or host.split(".")[-1].isdigit() or host.endswith((".localhost", ".local", ".internal"))
            or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label) for label in host.split("."))):
        raise ValueError("Remote LiveKit requires a DNS hostname")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("Remote LiveKit requires a DNS hostname")
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", key):
        raise ValueError("Invalid LiveKit API key")
