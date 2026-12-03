"""Local measurements in a verified restoration; never the working database."""
from .backup_preview import *

PERFORMANCE_TEST = True
PAYMENTS_MODE = "demo"
BOARD_ALLOWED_ORIGINS = ["http://127.0.0.1:8767"]
CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer", "CONFIG": {"capacity": 100, "expiry": 30}}}
