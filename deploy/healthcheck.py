"""Internal container probe. Never exposes the ASGI port to the host."""
import json
import os
import sys
import urllib.request
from urllib.parse import urlsplit

try:
    host = urlsplit(os.environ["DARS_SITE_URL"]).netloc
    request = urllib.request.Request("http://127.0.0.1:8000/health/", headers={"Host": host, "X-Forwarded-Proto": "https"})
    with urllib.request.urlopen(request, timeout=4) as response:
        passed = response.status == 200 and json.load(response) == {"status": "ok"}
except Exception:
    passed = False
sys.exit(0 if passed else 1)
