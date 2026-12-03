import asyncio
import uuid

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import connection
from django.http import JsonResponse
from django.views.decorators.http import require_GET


async def channel_probe():
    async def check():
        layer = get_channel_layer()
        channel = "health." + uuid.uuid4().hex
        await layer.send(channel, {"type": "health.probe"})
        return (await layer.receive(channel)) == {"type": "health.probe"}
    return await asyncio.wait_for(check(), timeout=2)


@require_GET
def health(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            database_ok = cursor.fetchone() == (1,)
        ok = database_ok and async_to_sync(channel_probe)()
    except Exception:
        ok = False
    response = JsonResponse({"status": "ok" if ok else "unavailable"}, status=200 if ok else 503)
    response["Cache-Control"] = "no-store"
    return response
