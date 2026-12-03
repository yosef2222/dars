"""Build-time model metadata only; never connects to a database."""
import json
import hashlib
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()
from django.apps import apps
from django.db import models

root = Path(__file__).resolve().parents[1]
digest = hashlib.sha256()
for source in sorted(root.glob("*/migrations/*.py")):
    digest.update(source.relative_to(root).as_posix().encode() + b"\0" + source.read_bytes() + b"\0")
print(json.dumps({"file_fields": sorted([model._meta.db_table, field.column]
    for model in apps.get_models() for field in model._meta.local_fields if isinstance(field, models.FileField)),
    "migrations_sha256": digest.hexdigest()}))
