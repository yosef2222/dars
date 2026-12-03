from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.utils import timezone, translation


class AccountPreferencesMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        language = translation.get_language()
        zone = "UTC"
        if request.user.is_authenticated:
            # An explicit language cookie wins; otherwise use the saved profile.
            if settings.LANGUAGE_COOKIE_NAME not in request.COOKIES:
                language = request.user.preferred_language
            zone = request.user.timezone
        try:
            zone = ZoneInfo(zone)
        except ZoneInfoNotFoundError:
            zone = ZoneInfo("UTC")
        request.LANGUAGE_CODE = language
        with translation.override(language), timezone.override(zone):
            return self.get_response(request)

