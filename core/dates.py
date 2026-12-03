from zoneinfo import ZoneInfo

from django.utils import timezone


def market_today():
    return timezone.now().astimezone(ZoneInfo("Asia/Muscat")).date()
