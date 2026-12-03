"""Actual TLS/API/WebRTC laboratory probe. No cameras, microphones or bank data."""
import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path
import sys
import ssl
import time
import uuid

os.environ["RUST_LOG"] = "off"
logging.disable(logging.CRITICAL)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import django
django.setup()

import numpy as np
import aiohttp
import jwt
from asgiref.sync import sync_to_async
from django.conf import settings
from livekit import api, rtc
from classroom import provider


async def exercise(facts):
    name = "tls-lab-" + uuid.uuid4().hex
    sender, receiver, extra, cached = (rtc.Room() for _ in range(4))
    video_received, audio_received, disconnected = (asyncio.Event() for _ in range(3))
    readers, streams = [], []
    created, producer = False, None

    async def read_video(track):
        stream = rtc.VideoStream(track)
        streams.append(stream)
        async for item in stream:
            frame = item.frame.convert(rtc.VideoBufferType.RGBA)
            facts["video_dimensions"] = [frame.width, frame.height]
            facts["video_mean"] = float(np.frombuffer(frame.data, dtype=np.uint8).mean())
            video_received.set()
            break

    async def read_audio(track):
        stream = rtc.AudioStream(track)
        streams.append(stream)
        async for item in stream:
            peak = int(np.abs(np.frombuffer(item.frame.data, dtype=np.int16).astype(np.int32)).max())
            if peak > 100:
                facts["audio_peak"] = peak
                audio_received.set()
                break

    @receiver.on("track_subscribed")
    def subscribed(track, *_):
        readers.append(asyncio.create_task(read_video(track) if track.kind == rtc.TrackKind.KIND_VIDEO else read_audio(track)))

    @receiver.on("disconnected")
    def removed(*_):
        disconnected.set()

    try:
        facts["phase"] = "untrusted_certificate"
        try:
            async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)),
                    timeout=aiohttp.ClientTimeout(total=5)) as untrusted:
                async with untrusted.get(settings.LIVEKIT_API_URL) as response:
                    await response.read()
        except aiohttp.ClientConnectorCertificateError:
            facts["unknown_ca_refused"] = True
        else:
            raise AssertionError("An untrusted certificate was accepted")
        facts["phase"] = "https_create_room"
        for attempt in range(12):
            try:
                sid = await sync_to_async(provider.create_room, thread_sensitive=False)(name)
                created = True
                break
            except Exception:
                if attempt == 11:
                    raise
                await asyncio.sleep(1)
        assert sid
        facts["https_api_create"] = True
        assert await sync_to_async(provider.create_room, thread_sensitive=False)(name) == sid
        facts["create_room_idempotent"] = True
        student_token = provider.create_token(name, "lab-student", "student", 120)
        teacher_token = provider.create_token(name, "lab-teacher", "teacher", 120)
        facts["phase"] = "wss_connect"
        await asyncio.wait_for(receiver.connect(settings.LIVEKIT_URL, student_token), 20)
        await asyncio.wait_for(sender.connect(settings.LIVEKIT_URL, teacher_token), 20)
        facts["two_wss_clients_connected"] = True
        facts["phase"] = "third_participant"
        try:
            await asyncio.wait_for(extra.connect(settings.LIVEKIT_URL, provider.create_token(name, "lab-third", "student", 30)), 10)
        except Exception:
            facts["third_participant_refused"] = True
        else:
            raise AssertionError("Third participant was accepted")
        facts["phase"] = "media_exchange"
        video_source = rtc.VideoSource(160, 120)
        video = rtc.LocalVideoTrack.create_video_track("synthetic-camera", video_source)
        await sender.local_participant.publish_track(video, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_CAMERA))
        audio_source = rtc.AudioSource(48000, 1)
        audio = rtc.LocalAudioTrack.create_audio_track("synthetic-tone", audio_source)
        await sender.local_participant.publish_track(audio, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))

        async def produce():
            offset = 0
            while not (video_received.is_set() and audio_received.is_set()):
                video_source.capture_frame(rtc.VideoFrame(160, 120, rtc.VideoBufferType.RGBA, bytes([65, 145, 95, 255]) * (160 * 120)))
                frame = rtc.AudioFrame.create(48000, 1, 480)
                values = (np.sin(2 * np.pi * 440 * (np.arange(480) + offset) / 48000) * 7000).astype(np.int16)
                np.copyto(np.frombuffer(frame.data, dtype=np.int16), values)
                await audio_source.capture_frame(frame)
                offset += 480
                await asyncio.sleep(.01)

        producer = asyncio.create_task(produce())
        await asyncio.wait_for(asyncio.gather(video_received.wait(), audio_received.wait()), 20)
        assert facts["video_dimensions"] == [160, 120] and facts["video_mean"] > 20 and facts["audio_peak"] > 100
        facts["synthetic_media_received"] = True
        facts["phase"] = "https_delete_room"
        await sync_to_async(provider.delete_room, thread_sensitive=False)(name)
        await asyncio.wait_for(disconnected.wait(), 10)
        facts["delete_disconnected_client"] = True
        facts["phase"] = "cached_token"
        decoded = jwt.decode(student_token, settings.LIVEKIT_API_SECRET, algorithms=["HS256"], issuer=settings.LIVEKIT_API_KEY)
        facts["cached_token_remaining_seconds"] = int(decoded["exp"] - time.time())
        assert facts["cached_token_remaining_seconds"] >= 5
        try:
            await asyncio.wait_for(cached.connect(settings.LIVEKIT_URL, student_token), 10)
        except Exception:
            facts["cached_token_refused"] = True
        else:
            raise AssertionError("Cached token recreated a deleted room")
        async with api.LiveKitAPI(settings.LIVEKIT_API_URL, settings.LIVEKIT_API_KEY, settings.LIVEKIT_API_SECRET, failover=False) as client:
            rooms = await client.room.list_rooms(api.ListRoomsRequest(names=[name]))
            assert not rooms.rooms
        facts["deleted_room_not_recreated"] = True
        facts["phase"] = "complete"
    finally:
        if producer:
            producer.cancel()
            await asyncio.gather(producer, return_exceptions=True)
        for task in readers:
            task.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        for stream in streams:
            await stream.aclose()
        await asyncio.gather(*(room.disconnect() for room in (sender, receiver, extra, cached)), return_exceptions=True)
        if created:
            with contextlib.suppress(Exception):
                await sync_to_async(provider.delete_room, thread_sensitive=False)(name)


if __name__ == "__main__":
    facts = {"passed": False, "scope": "Local TLS laboratory with synthetic media, no physical devices or Oman network", "debug": settings.DEBUG}
    try:
        assert os.environ.get("DARS_VIDEO_TRIAL") == "1" and settings.CLASSROOM_MODE == "remote" and not settings.DEBUG
        assert settings.LIVEKIT_URL == "wss://livekit.test" and settings.LIVEKIT_API_URL == "https://livekit.test"
        provider.require_configuration()
        asyncio.run(exercise(facts))
        facts["passed"] = True
    except Exception as error:
        facts["error_type"] = type(error).__name__
        facts["error_keywords"] = [word for word in ("certificate", "tls", "timeout", "connect", "signal", "permission") if word in str(error).lower()]
    print(json.dumps(facts))
