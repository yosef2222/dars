"""Create a source archive; no database, working secrets or recordings."""
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import secrets
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.release import build_release

if __name__ == "__main__":
    name = "dars-source-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(4) + ".zip"
    target = ROOT / ".local/releases" / name
    manifest = build_release(ROOT, target)
    print("Source files: " + str(len(manifest["files"])))
    print("Archive: " + str(target))
    print("SHA-256: " + hashlib.sha256(target.read_bytes()).hexdigest())
