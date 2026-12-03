"""Generate a new deployment file, never overwrite the working .env."""
import argparse
from pathlib import Path
import secrets
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.deployment import deployment_profile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--site", required=True, help="Your HTTPS origin, for example https://lessons.your-domain.com")
    parser.add_argument("--output", type=Path, default=ROOT / ".local/deploy.env")
    options = parser.parse_args()
    values = {name: secrets.token_urlsafe(48) for name in ("DJANGO_SECRET_KEY", "PGPASSWORD", "DB_OWNER_PASSWORD", "REDIS_PASSWORD", "DARS_BACKUP_KEY")}
    profile = deployment_profile({**values, "DJANGO_READ_ENV_FILE": "0", "DJANGO_DEBUG": "0", "PGHOST": "db",
        "BOARD_REDIS_URL": "redis://:" + values["REDIS_PASSWORD"] + "@redis:6379/0", "DARS_SITE_URL": options.site,
        "DARS_DATA_ROOT": str(ROOT / ".local/deployment-data")})
    values.update(DARS_SITE_URL=profile["origin"], DARS_DOMAIN=profile["hostname"], DARS_IMAGE_TAG="candidate-" + secrets.token_hex(4), DARS_EMAIL_MODE="file")
    options.output.parent.mkdir(parents=True, exist_ok=True)
    with options.output.open("x", encoding="utf-8") as output:
        output.write("".join(key + "=" + value + "\n" for key, value in values.items()))
    options.output.chmod(0o600)
    print("Created a new deployment file: " + str(options.output.resolve()))
    print("External payment, video and recording adapters remain disabled. Email uses a private file sink until SMTP is configured.")


if __name__ == "__main__":
    main()
