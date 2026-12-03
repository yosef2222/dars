import hashlib
import hmac
from datetime import timedelta

import aiohttp
from asgiref.sync import async_to_sync
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _
from livekit import api
from core.livekit_config import validate_livekit


def require_configuration():
    try:
        validate_livekit(settings.CLASSROOM_MODE, settings.DEBUG, settings.LIVEKIT_URL, settings.LIVEKIT_API_URL,
            settings.LIVEKIT_API_KEY, settings.LIVEKIT_API_SECRET, settings.LIVEKIT_AUTO_CREATE_DISABLED)
    except ValueError:
        raise ValidationError(_("The video classroom is not configured yet.")) from None


def identity_for(booking_id, user_id):
    value = f"classroom:{booking_id}:{user_id}".encode()
    return "p-" + hmac.new(settings.SECRET_KEY.encode(), value, hashlib.sha256).hexdigest()[:32]


def create_token(room_name, identity, role, seconds):
    require_configuration()
    return (api.AccessToken(settings.LIVEKIT_API_KEY, settings.LIVEKIT_API_SECRET)
        .with_identity(identity).with_name("Teacher" if role == "teacher" else "Student")
        .with_ttl(timedelta(seconds=seconds))
        .with_grants(api.VideoGrants(room_join=True, room=room_name, room_create=False, room_list=False, room_admin=False, room_record=False,
            can_publish=True, can_subscribe=True, can_publish_data=False, can_publish_sources=["camera", "microphone"], can_update_own_metadata=False)).to_jwt())


async def _create_room(name):
    require_configuration()
    async with api.LiveKitAPI(settings.LIVEKIT_API_URL, settings.LIVEKIT_API_KEY, settings.LIVEKIT_API_SECRET, timeout=aiohttp.ClientTimeout(total=8), failover=False) as client:
        room = await client.room.create_room(api.CreateRoomRequest(name=name, max_participants=2, empty_timeout=600, departure_timeout=600))
        return room.sid


async def _delete_room(name):
    require_configuration()
    async with api.LiveKitAPI(settings.LIVEKIT_API_URL, settings.LIVEKIT_API_KEY, settings.LIVEKIT_API_SECRET, timeout=aiohttp.ClientTimeout(total=8), failover=False) as client:
        try:
            await client.room.delete_room(api.DeleteRoomRequest(room=name))
        except api.TwirpError as exc:
            if exc.code != "not_found":
                raise


create_room = async_to_sync(_create_room)
delete_room = async_to_sync(_delete_room)
