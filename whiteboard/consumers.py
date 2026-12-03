import asyncio
import json
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from types import SimpleNamespace

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.contrib.auth import get_user
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import connections

from scheduling.models import Booking
from .services import BoardError, apply_operation, read_board


# Each job owns its thread-local DB connection and closes it on completion.
# Different rooms can progress together; service transactions still lock each
# booking before changes. Bound concurrency rather than opening a thread per user.
BOARD_DATABASE_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="board-db")


class BoardConsumer(AsyncWebsocketConsumer):
    def session_actor(self):
        # Reload the session rather than keeping a logged-out user in scope.
        session = import_module(settings.SESSION_ENGINE).SessionStore(session_key=self.scope["session"].session_key)
        return get_user(SimpleNamespace(session=session))

    @staticmethod
    async def database_job(function, *args, **kwargs):
        def run():
            try:
                return function(*args, **kwargs)
            finally:
                # These bounded jobs never retain a connection between events,
                # including when a caller changes CONN_MAX_AGE in another profile.
                connections.close_all()
        task = asyncio.create_task(database_sync_to_async(run, thread_sensitive=False, executor=BOARD_DATABASE_EXECUTOR)())
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # A running DB thread cannot be cancelled. Finish its transaction and
            # connection cleanup before allowing the consumer to disconnect.
            await asyncio.gather(task, return_exceptions=True)
            raise

    def read_current(self, full=True):
        # Authenticate and authorize in the same connection lifetime.
        return read_board(self.session_actor(), self.booking_id, full=full)

    def apply_current(self, message):
        return apply_operation(self.session_actor(), self.booking_id, message)

    async def connect(self):
        self.group = None
        self.watcher = None
        self.requests = deque()
        self.booking_id = self.scope["url_route"]["kwargs"]["booking_id"]
        self.group_name = "board." + self.booking_id.hex
        try:
            # Subscribe first: a concurrent committed change cannot fall between
            # the snapshot and subscription. Older queued revisions are ignored.
            await self.channel_layer.group_add(self.group_name, self.channel_name)
            self.group = self.group_name
            state = await self.database_job(self.read_current)
        except (PermissionDenied, Booking.DoesNotExist):
            if self.group:
                await self.channel_layer.group_discard(self.group, self.channel_name)
                self.group = None
            await self.close(code=4403)
            return
        await self.accept()
        await self.send_json(state)
        self.watcher = asyncio.create_task(self.watch_access())

    async def send_json(self, payload):
        await self.send(text_data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")))

    async def watch_access(self):
        try:
            while True:
                await asyncio.sleep(settings.BOARD_HEARTBEAT_SECONDS)
                state = await self.database_job(self.read_current, full=False)
                await self.send_json(state)
        except asyncio.CancelledError:
            return
        except (PermissionDenied, Booking.DoesNotExist):
            await self.close(code=4403)
        except Exception:
            # Reconnect reloads the persistent snapshot; no raw exception goes
            # to the client and no writes are guessed during a service failure.
            await self.close(code=1011)

    async def receive(self, text_data=None, bytes_data=None):
        if bytes_data is not None or text_data is None or len(text_data.encode("utf-8")) > 16384:
            await self.close(code=1009)
            return
        now = time.monotonic()
        while self.requests and self.requests[0] < now - 10:
            self.requests.popleft()
        if len(self.requests) >= 30:
            await self.close(code=4429)
            return
        self.requests.append(now)
        try:
            message = json.loads(text_data, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            if message == {"type": "sync"}:
                state = await self.database_job(self.read_current)
                await self.send_json(state)
                return
            state, broadcast = await self.database_job(self.apply_current, message)
            if broadcast:
                await self.channel_layer.group_send(self.group_name, {"type": "board.change", "message": state})
            else:
                await self.send_json(state)
        except (json.JSONDecodeError, ValueError, BoardError) as error:
            await self.send_json({"type": "error", "code": error.code if isinstance(error, BoardError) else "invalid"})
        except (PermissionDenied, Booking.DoesNotExist):
            await self.close(code=4403)
        except Exception:
            await self.close(code=1011)

    async def board_change(self, event):
        # Recheck on outbound delivery too: revoked access must not keep receiving
        # another participant's changes until the next heartbeat.
        try:
            await self.database_job(self.read_current, full=False)
        except (PermissionDenied, Booking.DoesNotExist):
            await self.close(code=4403)
            return
        await self.send_json(event["message"])

    async def disconnect(self, code):
        if self.watcher:
            self.watcher.cancel()
            await asyncio.gather(self.watcher, return_exceptions=True)
        if self.group:
            await self.channel_layer.group_discard(self.group, self.channel_name)
