"""Install a pinned official LiveKit binary with a loopback signalling endpoint.

Media candidates use local network interfaces; filtering them to loopback breaks
native WebRTC clients on Windows. This helper does not modify the firewall.
"""
import hashlib
import json
import os
import secrets
import urllib.request
import zipfile
from pathlib import Path

from dotenv import dotenv_values, set_key


ROOT = Path(__file__).resolve().parent.parent
VERSION = "1.13.10"
ASSET = f"livekit_{VERSION}_windows_amd64.zip"
BASE = f"https://github.com/livekit/livekit/releases/download/v{VERSION}"


def download(url):
    request = urllib.request.Request(url, headers={"User-Agent": "Dars-VKR-local-setup"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def main():
    if os.name != "nt":
        raise SystemExit("This helper installs the Windows x64 release; see the self-hosting documentation for other systems.")
    config = dotenv_values(ROOT / ".env")
    if config.get("DJANGO_DEBUG") != "1" or config.get("PGHOST") != "127.0.0.1":
        raise SystemExit("Local setup requires DEBUG and the localhost database.")
    folder = ROOT / ".local" / "livekit"
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder / ASSET
    checksums = download(f"{BASE}/checksums.txt").decode()
    expected = next(line.split()[0] for line in checksums.splitlines() if line.split()[-1].lstrip("*") == ASSET)
    if not archive.exists() or hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
        archive.write_bytes(download(f"{BASE}/{ASSET}"))
    if hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
        raise SystemExit("Official release checksum mismatch; nothing was executed.")
    with zipfile.ZipFile(archive) as bundle:
        binary = next(name for name in bundle.namelist() if Path(name).name == "livekit-server.exe")
        (folder / "livekit-server.exe").write_bytes(bundle.read(binary))
        for name in bundle.namelist():
            if Path(name).name.upper().startswith("LICENSE"):
                (folder / "LICENSE").write_bytes(bundle.read(name))
    key = config.get("LIVEKIT_API_KEY") or "dars" + secrets.token_hex(8)
    secret = config.get("LIVEKIT_API_SECRET") or secrets.token_urlsafe(36)
    values = {"CLASSROOM_MODE": "local", "RECORDING_MODE": "local-sdk", "LIVEKIT_API_KEY": key, "LIVEKIT_API_SECRET": secret, "LIVEKIT_URL": "ws://127.0.0.1:7880", "LIVEKIT_API_URL": "http://127.0.0.1:7880"}
    for name, value in values.items():
        set_key(str(ROOT / ".env"), name, value)
    # JSON quoted strings are valid YAML scalars, including generated credentials.
    text = "\n".join([
        "port: 7880", "bind_addresses: ['127.0.0.1']", "rtc:", "  node_ip: 127.0.0.1", "  use_external_ip: false",
        "  enable_loopback_candidate: true", "  tcp_port: 7881", "  port_range_start: 50000", "  port_range_end: 50100",
        "keys:", f"  {json.dumps(key)}: {json.dumps(secret)}", "room:", "  auto_create: false", "  max_participants: 2", "  empty_timeout: 600", "  departure_timeout: 600",
        "webhook:", f"  api_key: {json.dumps(key)}", "  urls: ['http://127.0.0.1:8765/lessons/livekit-webhook/']",
        "logging:", "  level: warn", "",
    ])
    (folder / "livekit.yaml").write_text(text, encoding="utf-8")
    (folder / "release.json").write_text(json.dumps({"version": VERSION, "source": f"{BASE}/{ASSET}", "sha256": expected}, indent=2), encoding="utf-8")
    print(f"Verified official LiveKit {VERSION}. Private configuration is in .local/livekit; automatic room creation is disabled.")


if __name__ == "__main__":
    main()
