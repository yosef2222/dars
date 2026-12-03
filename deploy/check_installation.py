"""Read-only installation evidence, run inside the newly created trial only."""
import asyncio
import io
import json
import os
import platform
from pathlib import Path
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import django
django.setup()

from channels.layers import get_channel_layer
from django.conf import settings
from django.contrib.auth.models import Group
from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.core.checks import run_checks
from importlib.metadata import version
from livekit import rtc
from reportlab.pdfgen import canvas
from contracts.rendering import setup_fonts, visual

if os.environ.get("DARS_INSTALLATION_TRIAL") != "1" or settings.DEBUG or settings.DATABASES["default"]["HOST"] != "db":
    raise SystemExit("Use this probe only in the new isolated container trial")

with connection.cursor() as cursor:
    cursor.execute("SELECT current_user, rolsuper, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname=current_user")
    role = cursor.fetchone()
    cursor.execute("SELECT has_schema_privilege(current_user, 'public', 'CREATE')")
    can_create = cursor.fetchone()[0]
    cursor.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema='public'")
    tables = cursor.fetchone()[0]
    cursor.execute("SHOW server_version")
    postgresql_version = cursor.fetchone()[0]
executor = MigrationExecutor(connection)
setup_fonts()
output = io.BytesIO()
pdf = canvas.Canvas(output)
pdf.setFont("DarsArabic", 14)
pdf.drawString(50, 750, visual("درس تجريبي"))
pdf.save()

async def redis_roundtrip():
    layer = get_channel_layer()
    name = "installation." + uuid.uuid4().hex
    message = {"type": "installation.probe", "value": uuid.uuid4().hex}
    await layer.send(name, message)
    received = await asyncio.wait_for(layer.receive(name), 3)
    return received == message

result = {"debug": settings.DEBUG, "database_role": role[0], "database_superuser": role[1], "database_createdb": role[2],
    "database_createrole": role[3], "database_create_schema": can_create, "tables": tables,
    "pending_migrations": len(executor.migration_plan(executor.loader.graph.leaf_nodes())), "groups": sorted(Group.objects.values_list("name", flat=True)),
    "redis_roundtrip": asyncio.run(redis_roundtrip()), "arabic_pdf_generated": output.getvalue().startswith(b"%PDF"),
    "private_storage": str(settings.STORAGES["private"]["OPTIONS"]["location"]), "runtime_uid": os.getuid(),
    "users": get_user_model().objects.count(), "local_env_file_in_image": Path(settings.BASE_DIR, ".env").exists(),
    "manual_data_in_image": Path(settings.BASE_DIR, ".local/manual-test/data.json").exists(),
    "local_email_files": len(list(Path(settings.EMAIL_FILE_PATH).glob("*"))),
    "native_audio_frame_created": len(rtc.AudioFrame.create(16000, 1, 160).data) > 0,
    "environment": {"python": platform.python_version(), "os": platform.system(), "postgresql": postgresql_version,
        **{name: version(name) for name in ("Django", "daphne", "channels_redis", "livekit")}}}
checks = run_checks(include_deployment_checks=True)
result["deployment_check_ids"] = sorted(item.id for item in checks)
assert set(result["deployment_check_ids"]) == {"security.W005", "security.W021"}
assert not any(role[1:]) and not can_create and result["pending_migrations"] == 0 and result["redis_roundtrip"] and result["arabic_pdf_generated"]
assert not result["local_env_file_in_image"] and not result["manual_data_in_image"] and result["runtime_uid"] != 0
print(json.dumps(result))
