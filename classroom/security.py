"""Narrow browser connection policy for the configured classroom endpoints."""
from urllib.parse import urlsplit, urlunsplit

from django.conf import settings
from django.core.exceptions import ValidationError

from .provider import require_configuration


def classroom_policy(request):
    # Explicitly allow our board socket: 'self' does not imply WebSocket in
    # every browser. get_host validates Host against Django's ALLOWED_HOSTS.
    board_scheme = "wss" if request.is_secure() else "ws"
    connections = ["'self'", board_scheme + "://" + request.get_host()]
    try:
        require_configuration()
    except ValidationError:
        # Disabled/invalid media must not broaden the connection policy.
        pass
    else:
        # The existing validator rejects credentials, queries, fragments and
        # unexpected paths. Serialize parsed origins rather than raw settings.
        for address in (settings.LIVEKIT_URL, settings.LIVEKIT_API_URL):
            parsed = urlsplit(address)
            origin = urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))
            if origin not in connections:
                connections.append(origin)
    return ("default-src 'self'; script-src 'self'; style-src 'self'; connect-src " + " ".join(connections)
        + "; media-src 'self' blob:; img-src 'self' data:; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
