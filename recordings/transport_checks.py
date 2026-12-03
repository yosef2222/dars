"""Opt-in actual two-source WebRTC recording; no physical microphones.

Run: manage.py test recordings.transport_checks
"""
import asyncio
import json
import wave
from pathlib import Path

import numpy as np
from asgiref.sync import async_to_sync, sync_to_async
from django.conf import settings
from django.test import TransactionTestCase, override_settings
from livekit import rtc

from classroom.provider import delete_room
from classroom.services import issue_access
from .capture import capture_recording
from .models import AudioRecording
from .services import claim_next, decide
from .tests import RecordingFixtures


@override_settings(DEBUG=True, PAYMENTS_MODE="demo", CLASSROOM_MODE="local", RECORDING_MODE="local-sdk")
class RealRecordingTests(RecordingFixtures, TransactionTestCase):
    serialized_rollback = True

    def setUp(self):
        self.setup_recording()
        self.student_access = issue_access(self.student, self.booking.pk)
        self.teacher_access = issue_access(self.teacher, self.booking.pk)
        self.addCleanup(lambda: delete_room("dars-" + self.booking.pk.hex))

    def test_real_two_sources_recording_and_consent_withdrawal(self):
        item_id = async_to_sync(self.run_capture)()
        item = AudioRecording.objects.get(pk=item_id)
        self.assertEqual(item.status, "ready", item.error_code)
        self.assertEqual(item.stop_reason, "consent_withdrawn")
        self.assertGreater(item.student_samples, 16000)
        self.assertGreater(item.teacher_samples, 16000)
        with item.file.open("rb") as content:
            audio_bytes = content.read()
        import io
        with wave.open(io.BytesIO(audio_bytes), "rb") as wav:
            self.assertEqual((wav.getframerate(), wav.getnchannels(), wav.getsampwidth()), (16000, 2, 2))
            pcm = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").reshape(-1, 2).astype(np.float64)
        peaks = []
        for channel, frequency in ((0, 440), (1, 660)):
            values = pcm[:, channel]
            self.assertGreater(np.max(np.abs(values)), 500)
            spectrum = np.abs(np.fft.rfft(values * np.hanning(len(values))))
            found = float(np.fft.rfftfreq(len(values), 1 / 16000)[np.argmax(spectrum)])
            self.assertAlmostEqual(found, frequency, delta=15)
            peaks.append(round(found, 2))
        folder = Path(settings.BASE_DIR) / ".local" / "manual-test"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "recording-two-tones.wav").write_bytes(audio_bytes)
        (folder / "recording-transport-results.json").write_text(json.dumps({"synthetic": True, "frequencies_hz": peaks, "bytes": len(audio_bytes), "seconds": item.samples / 16000, "physical_devices": False}, indent=2), encoding="utf-8")
        print(f"Actual recording: both generated tones decoded, peaks {peaks} Hz; {len(audio_bytes)} bytes WAV. Withdrawal stopped capture.")

    async def run_capture(self):
        participants = [rtc.Room(), rtc.Room()]
        producers = []
        task = None
        try:
            await asyncio.gather(*(room.connect(settings.LIVEKIT_URL, access["token"]) for room, access in zip(participants, (self.student_access, self.teacher_access))))
            for index, room in enumerate(participants):
                source = rtc.AudioSource(48000, 1)
                track = rtc.LocalAudioTrack.create_audio_track("synthetic-microphone", source)
                await room.local_participant.publish_track(track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
                async def publish(source=source, frequency=(440 if index == 0 else 660)):
                    offset = 0
                    while True:
                        frame = rtc.AudioFrame.create(48000, 1, 480)
                        values = (np.sin(2 * np.pi * frequency * (np.arange(480) + offset) / 48000) * 8000).astype(np.int16)
                        np.copyto(np.frombuffer(frame.data, dtype=np.int16), values)
                        await source.capture_frame(frame)
                        offset += 480
                        await asyncio.sleep(.01)
                producers.append(asyncio.create_task(publish()))
            item = await sync_to_async(decide)(self.student, self.booking.pk, "agree")
            self.assertIsNone(await sync_to_async(claim_next)())
            await sync_to_async(decide)(self.teacher, self.booking.pk, "agree", item.pk)
            job = await sync_to_async(claim_next)()
            task = asyncio.create_task(capture_recording(*job))
            async def wait_started():
                while True:
                    state, error = await sync_to_async(lambda: AudioRecording.objects.values_list("status", "error_code").get(pk=item.pk))()
                    if state == "recording":
                        return
                    if state == "failed":
                        self.fail("Recorder failed before capture: " + error)
                    await asyncio.sleep(.1)
            await asyncio.wait_for(wait_started(), timeout=25)
            await asyncio.sleep(4)
            await sync_to_async(decide)(self.student, self.booking.pk, "withdraw", item.pk)
            await asyncio.wait_for(task, timeout=15)
            return item.pk
        finally:
            for producer in producers:
                producer.cancel()
            await asyncio.gather(*producers, return_exceptions=True)
            if task and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await asyncio.gather(*(room.disconnect() for room in participants))
