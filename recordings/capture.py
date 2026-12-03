"""Subscribe-only LiveKit recorder. Never opens host audio devices."""
import asyncio
import hashlib
import os
import threading
import time
import wave
from collections import deque
from datetime import timedelta
from pathlib import Path

import numpy as np
from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.files import File
from livekit import api, rtc

from classroom.provider import identity_for
from core.storage import private_storage
from .models import AudioRecording
from .services import finish, gate, prepare_file, request_worker_stop


RATE = 16000


class PcmMixer:
    """Bounded PCM queues. Student left, teacher right; silence fills gaps."""
    def __init__(self):
        self.buffers = [bytearray(), bytearray()]
        self.received = [0, 0]
        self.lock = threading.Lock()

    def feed(self, channel, samples):
        data = np.asarray(samples, dtype="<i2").tobytes()
        with self.lock:
            self.buffers[channel].extend(data)
            # At most two seconds of jitter buffering per participant.
            overflow = len(self.buffers[channel]) - RATE * 2 * 2
            if overflow > 0:
                del self.buffers[channel][:overflow]

    def clear(self, channel):
        with self.lock:
            self.buffers[channel].clear()

    def read(self, count):
        output = np.zeros((count, 2), dtype="<i2")
        with self.lock:
            for channel in (0, 1):
                take = min(count * 2, len(self.buffers[channel]))
                output[:take // 2, channel] = np.frombuffer(bytes(self.buffers[channel][:take]), dtype="<i2")
                del self.buffers[channel][:take]
                self.received[channel] += take // 2
        return output.tobytes()


def load_job(recording_id, lease):
    item = AudioRecording.objects.select_related("booking__classroom").get(pk=recording_id, lease=lease)
    booking = item.booking
    identities = {identity_for(booking.pk, booking.student_id): 0, identity_for(booking.pk, booking.teacher_id): 1}
    token = (api.AccessToken(settings.LIVEKIT_API_KEY, settings.LIVEKIT_API_SECRET)
        .with_identity("rec-" + item.pk.hex).with_name("Lesson audio recorder").with_kind("egress").with_ttl(timedelta(seconds=30))
        .with_grants(api.VideoGrants(room_join=True, room=booking.classroom.room_name, room_create=False, room_list=False, room_admin=False, room_record=False,
            can_publish=False, can_subscribe=True, can_publish_data=False, can_update_own_metadata=False, hidden=True, recorder=True)).to_jwt())
    return identities, token


def store_wav(path, recording_id, lease):
    digest = hashlib.sha256()
    with path.open("rb") as content:
        for block in iter(lambda: content.read(1024 * 1024), b""):
            digest.update(block)
    storage = private_storage()
    with path.open("rb") as content:
        name = storage.save(f"audio-recordings/{recording_id}/{lease}.wav", File(content))
    return name, digest.hexdigest(), path.stat().st_size


async def capture_recording(recording_id, lease, shutdown=None):
    """Each persisted block passes a fresh consent/booking/lease gate."""
    room, mixer = rtc.Room(), PcmMixer()
    streams, readers, selected = {}, {}, {}
    reason = None
    armed = False
    writer = raw = None
    samples = 0
    path = None
    stored = ""
    identities = {}

    async def read_audio(track, publication, participant):
        nonlocal reason
        channel = identities[participant.identity]
        stream = rtc.AudioStream(track, sample_rate=RATE, num_channels=1, frame_size_ms=20, capacity=50)
        streams[publication.sid] = stream
        try:
            async for event in stream:
                if not armed:
                    break
                mixer.feed(channel, np.frombuffer(event.frame.data, dtype="<i2").copy())
        except asyncio.CancelledError:
            pass
        except Exception:
            reason = "audio_stream_failed"
        finally:
            await stream.aclose()
            streams.pop(publication.sid, None)
            if selected.get(participant.identity) == publication.sid:
                selected.pop(participant.identity, None)
                mixer.clear(channel)

    def subscribe(publication, participant):
        if not armed or participant.identity not in identities or publication.kind != rtc.TrackKind.KIND_AUDIO or publication.source != rtc.TrackSource.SOURCE_MICROPHONE:
            return
        # Multiple published microphone tracks cannot grow recorder memory.
        if participant.identity in selected and selected[participant.identity] != publication.sid:
            return
        selected[participant.identity] = publication.sid
        publication.set_subscribed(True)

    @room.on("track_published")
    def published(publication, participant):
        subscribe(publication, participant)

    @room.on("track_subscribed")
    def subscribed(track, publication, participant):
        if armed and participant.identity in identities and selected.get(participant.identity) == publication.sid and publication.kind == rtc.TrackKind.KIND_AUDIO:
            readers[publication.sid] = asyncio.create_task(read_audio(track, publication, participant))

    @room.on("track_unsubscribed")
    def unsubscribed(track, publication, participant):
        task = readers.pop(publication.sid, None)
        if task:
            task.cancel()

    @room.on("participant_disconnected")
    def participant_left(participant):
        nonlocal reason
        if armed and participant.identity in identities:
            reason = "participant_left"

    @room.on("disconnected")
    def disconnected(_reason):
        nonlocal reason
        reason = reason or "room_disconnected"

    try:
        if not await sync_to_async(gate)(recording_id, lease):
            await sync_to_async(finish)(recording_id, lease, error="cancelled_before_start")
            return
        identities, token = await sync_to_async(load_job)(recording_id, lease)
        await asyncio.wait_for(room.connect(settings.LIVEKIT_URL, token, rtc.RoomOptions(auto_subscribe=False, single_peer_connection=False)), timeout=10)
        deadline = time.monotonic() + 10
        while not set(identities).issubset(room.remote_participants):
            if reason or (shutdown is not None and shutdown.is_set()) or time.monotonic() >= deadline or not await sync_to_async(gate)(recording_id, lease):
                await sync_to_async(finish)(recording_id, lease, error="participants_unavailable")
                return
            await asyncio.sleep(.2)
        if not await sync_to_async(gate)(recording_id, lease, start=True):
            await sync_to_async(finish)(recording_id, lease, error="cancelled_before_start")
            return
        folder = Path(settings.RECORDING_WORK_ROOT)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = folder / f"{recording_id}-{lease}.wav"
        # PCM is private even while it is being written, before storage.save().
        raw = os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")
        writer = wave.open(raw, "wb")
        writer.setnchannels(2); writer.setsampwidth(2); writer.setframerate(RATE)
        armed = True
        for participant in room.remote_participants.values():
            for publication in participant.track_publications.values():
                subscribe(publication, participant)
        began = time.monotonic()
        while not reason:
            if shutdown is not None and shutdown.is_set():
                reason = "worker_shutdown"
                break
            elapsed = time.monotonic() - began
            if elapsed >= settings.RECORDING_MAX_SECONDS:
                reason = "recording_limit"
                break
            target = int(elapsed * RATE)
            # Limit catch-up after a stalled event loop; gaps stay silent.
            count = min(RATE // 2, target - samples)
            if count > 0:
                def write_block():
                    writer.writeframesraw(mixer.read(count))
                if not await sync_to_async(gate)(recording_id, lease, write=write_block):
                    break
                samples += count
            await asyncio.sleep(.1)
        if reason:
            await sync_to_async(request_worker_stop)(recording_id, lease, reason)
        armed = False
        for task in readers.values():
            task.cancel()
        await asyncio.gather(*list(readers.values()), return_exceptions=True)
        writer.close(); writer = None
        raw.close(); raw = None
        if not any(mixer.received) or samples < RATE // 4:
            await sync_to_async(finish)(recording_id, lease, error="no_audio")
            return
        if not await sync_to_async(prepare_file)(recording_id, lease):
            return
        stored, digest, size = await asyncio.to_thread(store_wav, path, recording_id, lease)
        accepted = await sync_to_async(finish)(recording_id, lease, filename=stored, digest=digest, size=size, samples=samples, received=tuple(mixer.received))
        if not accepted:
            await asyncio.to_thread(private_storage().delete, stored)
            stored = ""
    except asyncio.CancelledError:
        await sync_to_async(finish)(recording_id, lease, error="worker_interrupted")
        raise
    except Exception:
        if stored:
            await asyncio.to_thread(private_storage().delete, stored)
        await sync_to_async(finish)(recording_id, lease, error="capture_failed")
    finally:
        armed = False
        for task in readers.values():
            task.cancel()
        await asyncio.gather(*list(readers.values()), return_exceptions=True)
        for stream in list(streams.values()):
            await stream.aclose()
        await room.disconnect()
        if writer:
            writer.close()
        if raw:
            raw.close()
        if path and path.exists():
            path.unlink()
