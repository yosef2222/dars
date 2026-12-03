"""Opt-in real WebRTC check: manage.py test classroom.transport_checks.

Uses generated frames and a tone, never cameras or microphones. The default
suite does not discover this module; a configured local LiveKit is required.
"""
import asyncio
from datetime import timedelta

import numpy as np
from asgiref.sync import async_to_sync, sync_to_async
from django.conf import settings
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from livekit import rtc

from scheduling.models import AvailabilitySlot, Booking
from scheduling.services import cancel_booking
from scheduling.tests import ScheduleFixtures
from .models import Classroom
from .provider import delete_room
from .services import issue_access, reconcile_classrooms


@override_settings(DEBUG=True, PAYMENTS_MODE="demo", CLASSROOM_MODE="local")
class LocalTransportTests(ScheduleFixtures, TransactionTestCase):
    serialized_rollback = True

    def setUp(self):
        self.setup_schedule()
        self.booking = self.book()
        starts = timezone.now() + timedelta(minutes=8)
        ends = starts + timedelta(minutes=50)
        AvailabilitySlot.objects.filter(pk=self.slot.pk).update(starts_at=starts, ends_at=ends)
        Booking.objects.filter(pk=self.booking.pk).update(starts_at=starts, ends_at=ends)
        self.student_access = issue_access(self.student, self.booking.pk)
        self.teacher_access = issue_access(self.teacher, self.booking.pk)
        self.addCleanup(self.cleanup_room)

    def cleanup_room(self):
        room = Classroom.objects.filter(booking=self.booking).first()
        if room:
            delete_room(room.room_name)

    def test_real_video_audio_cancellation_and_cached_token_rejection(self):
        async_to_sync(self.exchange_media)()
        self.assertEqual(Classroom.objects.get(booking=self.booking).status, "closed")
        self.credit.refresh_from_db()
        self.assertEqual(self.credit.status, "available")

    async def exchange_media(self):
        sender, receiver = rtc.Room(), rtc.Room()
        video_received = asyncio.Event()
        audio_received = asyncio.Event()
        disconnected = asyncio.Event()
        streams, readers = [], []
        facts = {}

        async def read_video(track):
            stream = rtc.VideoStream(track)
            streams.append(stream)
            async for event in stream:
                frame = event.frame.convert(rtc.VideoBufferType.RGBA)
                facts["video"] = (frame.width, frame.height, float(np.frombuffer(frame.data, dtype=np.uint8).mean()))
                video_received.set()
                break

        async def read_audio(track):
            stream = rtc.AudioStream(track)
            streams.append(stream)
            async for event in stream:
                samples = np.frombuffer(event.frame.data, dtype=np.int16)
                peak = int(np.abs(samples.astype(np.int32)).max())
                if peak > 100:
                    facts["audio"] = peak
                    audio_received.set()
                    break

        @receiver.on("track_subscribed")
        def track_subscribed(track, publication, participant):
            readers.append(asyncio.create_task(read_video(track) if track.kind == rtc.TrackKind.KIND_VIDEO else read_audio(track)))

        @receiver.on("disconnected")
        def was_disconnected(_reason):
            disconnected.set()

        try:
            await asyncio.wait_for(receiver.connect(settings.LIVEKIT_URL, self.student_access["token"]), timeout=15)
            await asyncio.wait_for(sender.connect(settings.LIVEKIT_URL, self.teacher_access["token"]), timeout=15)
            source = rtc.VideoSource(160, 120)
            video = rtc.LocalVideoTrack.create_video_track("synthetic-camera", source)
            await sender.local_participant.publish_track(video, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_CAMERA))
            audio_source = rtc.AudioSource(48000, 1)
            audio = rtc.LocalAudioTrack.create_audio_track("synthetic-tone", audio_source)
            await sender.local_participant.publish_track(audio, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))

            async def produce():
                pixels = bytes([65, 145, 95, 255]) * (160 * 120)
                offset = 0
                while not (video_received.is_set() and audio_received.is_set()):
                    source.capture_frame(rtc.VideoFrame(160, 120, rtc.VideoBufferType.RGBA, pixels))
                    frame = rtc.AudioFrame.create(48000, 1, 480)
                    values = (np.sin(2 * np.pi * 440 * (np.arange(480) + offset) / 48000) * 7000).astype(np.int16)
                    np.copyto(np.frombuffer(frame.data, dtype=np.int16), values)
                    await audio_source.capture_frame(frame)
                    offset += 480
                    await asyncio.sleep(.01)

            producer = asyncio.create_task(produce())
            try:
                await asyncio.wait_for(asyncio.gather(video_received.wait(), audio_received.wait()), timeout=20)
            finally:
                producer.cancel()
                await asyncio.gather(producer, return_exceptions=True)
            self.assertEqual(facts["video"][:2], (160, 120))
            self.assertGreater(facts["video"][2], 20)
            self.assertGreater(facts["audio"], 100)
            print("Real WebRTC: decoded 160x120 video and non-silent audio from synthetic sources.")
            await sync_to_async(cancel_booking)(self.teacher, self.booking.pk, "Automated local transport check")
            result = await sync_to_async(reconcile_classrooms)()
            self.assertEqual(result["closed"], 1)
            await asyncio.wait_for(disconnected.wait(), timeout=8)
            cached = rtc.Room()
            try:
                with self.assertRaises(Exception):
                    await asyncio.wait_for(cached.connect(settings.LIVEKIT_URL, self.student_access["token"]), timeout=10)
            finally:
                await cached.disconnect()
            print("Cancelled room disconnected clients; a still-valid cached token could not recreate it.")
        finally:
            for task in readers:
                task.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
            for stream in streams:
                await stream.aclose()
            await sender.disconnect()
            await receiver.disconnect()
