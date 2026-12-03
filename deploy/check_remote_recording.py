"""Opt-in synthetic recording in a NEW isolated Docker trial, never working data.

The fixture represents pre-existing approved teaching and paid credit. It does
not call a bank or constitute a real contract/payment. Consent and file requests
use the running HTTPS app; capture is performed by the separate worker service.
"""
import asyncio
import contextlib
from datetime import timedelta
import hashlib
from html.parser import HTMLParser
import io
import json
import logging
import os
from pathlib import Path
from urllib.parse import urlsplit
import secrets
import shutil
import socket
import sys
import time
import uuid
import wave

os.environ["RUST_LOG"] = "off"
logging.disable(logging.CRITICAL)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import django
django.setup()

import aiohttp
import numpy as np
from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth.models import Group
from django.core.files.storage import storages
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from livekit import rtc

from accounts.models import GuardianLink, StudentProfile, TeacherProfile, User
from catalog.models import Program, Subject, TeacherOffering
from classroom.provider import delete_room
from classroom.services import issue_access
from contracts.models import Contract, ContractTemplate
from core.storage import private_storage
from payments.models import LessonCredit, Order
from recordings.models import AudioRecording, RecordingConsent
from scheduling.models import AvailabilitySlot, Booking
from teachers.models import ApplicationRevision, TeacherApplication


def guard():
    if (os.environ.get("DARS_RECORDING_TRIAL") != "1" or not Path("/.dockerenv").exists()
            or settings.DEBUG or settings.CLASSROOM_MODE != "remote" or settings.RECORDING_MODE != "remote-sdk"
            or settings.LIVEKIT_URL != "wss://livekit.test" or settings.PAYMENTS_MODE != "disabled"
            or settings.DATABASES["default"]["HOST"] != "db" or settings.DATABASES["default"]["NAME"] != "dars"):
        raise RuntimeError("Use only the new isolated recording trial")


@transaction.atomic
def fixture():
    guard()
    if (set(User.objects.values_list("email", flat=True)) != {"installation-learner@example.test"}
            or Booking.objects.exists() or Contract.objects.exists() or Order.objects.exists()):
        raise RuntimeError("The fixture requires a fresh installation trial database")
    password = secrets.token_urlsafe(24)
    people = {}
    for role in ("student", "teacher", "guardian", "admin", "support"):
        user = User.objects.create_user(f"recording-{role}@example.test", password,
            full_name="Synthetic recording " + role, preferred_language="en", is_staff=(role == "admin"))
        user.groups.add(Group.objects.get(name="administrator" if role == "admin" else role))
        people[role] = user
    student, teacher = people["student"], people["teacher"]
    StudentProfile.objects.create(user=student)
    TeacherProfile.objects.create(user=teacher, approved=True)
    GuardianLink.objects.create(guardian=people["guardian"], student=student)
    application = TeacherApplication.objects.create(teacher=teacher, status="approved", revision=1)
    revision = ApplicationRevision.objects.create(application=application, number=1, snapshot={"synthetic": True})
    template = ContractTemplate.objects.create(code="synthetic-audio-trial", language="en", title="Synthetic trial", body="Synthetic fixture only.")
    now = timezone.now()
    contract = Contract.objects.create(teacher=teacher, application_revision=revision, template=template,
        template_snapshot={"synthetic": True}, teacher_snapshot={"synthetic": True}, rate_per_lesson="7.125",
        currency="OMR", lesson_minutes=50, starts_on=now.date(), status="active", document_sha256="0" * 64,
        created_by=people["admin"], activated_at=now)
    subject = Subject.objects.create(slug="synthetic-audio", name_en="Synthetic audio", name_ar="صوت تجريبي")
    program = Program.objects.create(subject=subject, slug="synthetic-audio", name_en="Synthetic audio", name_ar="صوت تجريبي", duration_minutes=50)
    offering = TeacherOffering.objects.create(teacher=teacher, program=program, price="12.345", published=True)
    order = Order.objects.create(checkout_token=uuid.uuid4(), purchaser=student, student=student, offering=offering,
        teacher=teacher, program=program, description_en="Synthetic trial, no bank payment", description_ar="تجربة صوتية",
        teacher_name=teacher.full_name, lesson_minutes=50, amount="12.345", currency="OMR", status="paid", paid_at=now)
    credit = LessonCredit.objects.create(order=order, status="reserved")
    starts, ends = now + timedelta(minutes=1), now + timedelta(minutes=51)
    slot = AvailabilitySlot.objects.create(teacher=teacher, starts_at=starts, ends_at=ends, lesson_minutes=50)
    booking = Booking.objects.create(request_token=uuid.uuid4(), slot=slot, credit=credit, teacher=teacher, student=student,
        booked_by=student, starts_at=starts, ends_at=ends, lesson_minutes=50, contract=contract, teacher_fee="7.125", currency="OMR")
    return people, password, booking


class TokenParser(HTMLParser):
    token = None
    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "input" and values.get("name") == "csrfmiddlewaretoken":
            self.token = values.get("value")


class ProxyResolver(aiohttp.abc.AbstractResolver):
    async def resolve(self, host, port=0, family=socket.AF_INET):
        return [{"hostname": host, "host": socket.gethostbyname("proxy"), "port": port,
            "family": socket.AF_INET, "proto": 0, "flags": 0}]
    async def close(self):
        pass


async def logged_client(user, password):
    client = aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=ProxyResolver()),
        timeout=aiohttp.ClientTimeout(total=15), cookie_jar=aiohttp.CookieJar(), headers={"Accept-Language": "en"})
    try:
        async with client.get("https://localhost/login/") as response:
            assert response.status == 200
            parser = TokenParser()
            parser.feed(await response.text())
        async with client.post("https://localhost/login/", data={"csrfmiddlewaretoken": parser.token,
                "username": user.email, "password": password}, allow_redirects=False,
                headers={"Origin": settings.CSRF_TRUSTED_ORIGINS[0]}) as response:
            assert response.status == 302
        return client
    except BaseException:
        await client.close()
        raise


async def request(client, path, *, data=None, expected=200, headers=None):
    options = {"allow_redirects": False, "headers": headers or {}}
    method = "GET"
    if data is not None:
        method = "POST"
        options["data"] = data
        token = client.cookie_jar.filter_cookies(aiohttp.client_reqrep.URL("https://localhost"))[settings.CSRF_COOKIE_NAME].value
        options["headers"] = {**options["headers"], "X-CSRFToken": token, "Origin": settings.CSRF_TRUSTED_ORIGINS[0]}
    async with client.request(method, "https://localhost" + path, **options) as response:
        body = await response.read()
        assert response.status == expected, (method, path, response.status, expected)
        return body, response.headers


async def wait_state(item_id, expected, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        item = await sync_to_async(AudioRecording.objects.get)(pk=item_id)
        if item.status == expected:
            return item
        if item.status == "failed":
            raise RuntimeError("Recorder failed with a sanitized state code")
        await asyncio.sleep(.2)
    raise TimeoutError("Recording worker did not reach the expected state")


async def exercise(facts):
    guard()
    people, password, booking = await sync_to_async(fixture)()
    facts.update(debug=settings.DEBUG, recording_mode=settings.RECORDING_MODE, synthetic=True,
        physical_devices=False, real_payment=False, real_contract=False)
    rooms, producers, sources, clients = [rtc.Room(), rtc.Room()], [], [], {}
    name = "dars-" + booking.pk.hex
    try:
        facts["phase"] = "https_room_and_wss_participants"
        for role, room in zip(("student", "teacher"), rooms):
            access = await sync_to_async(issue_access)(people[role], booking.pk)
            await room.connect(access["url"], access["token"])
        for index, room in enumerate(rooms):
            source = rtc.AudioSource(48000, 1)
            sources.append(source)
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
        for role, person in people.items():
            clients[role] = await logged_client(person, password)
        facts["https_sessions"] = True
        facts["classroom_page_policy"] = {}
        for role in ("student", "teacher"):
            body, headers = await request(clients[role], reverse("classroom", args=[booking.pk]),
                headers={"Host": urlsplit(settings.CSRF_TRUSTED_ORIGINS[0]).netloc})
            policy = headers["Content-Security-Policy"]
            origins = next(part.split()[1:] for part in policy.split(";") if part.strip().startswith("connect-src "))
            assert set(origins) == {"'self'", "wss://localhost:8871", "wss://livekit.test", "https://livekit.test"}
            assert settings.LIVEKIT_API_SECRET not in policy and "ws://127.0.0.1" not in policy
            assert headers["Permissions-Policy"] == "camera=(self), microphone=(self), display-capture=()"
            facts["classroom_page_policy"][role] = {"exact_tls_origins": origins, "physical_devices_self_only": True}
        action = reverse("recording_action", args=[booking.pk])
        status = reverse("recording_status", args=[booking.pk])
        facts["phase"] = "first_consent"
        body, _ = await request(clients["student"], status)
        assert json.loads(body)["canAgree"]
        body, _ = await request(clients["student"], action, data={"action": "agree", "agree": "yes"})
        item_id = json.loads(body)["current"]["id"]
        await asyncio.sleep(2.5)  # Worker has polled, but must not claim one consent.
        item = await sync_to_async(AudioRecording.objects.get)(pk=item_id)
        assert item.status == "awaiting" and item.lease is None and not item.file
        assert len(rooms[0].remote_participants) == 1  # Teacher only; no recorder.
        facts["one_consent_no_capture"] = True
        for role in ("guardian", "admin", "support"):
            await request(clients[role], action, data={"action": "agree", "agree": "yes", "recording_id": item_id}, expected=404)
        facts["other_roles_cannot_consent"] = True
        facts["phase"] = "second_consent_and_worker"
        await request(clients["teacher"], action, data={"action": "agree", "agree": "yes", "recording_id": item_id})
        await sync_to_async(AudioRecording.objects.filter(pk=item_id).update)(is_synthetic=True)
        await sync_to_async(RecordingConsent.objects.filter(recording_id=item_id).update)(is_synthetic=True)
        item = await wait_state(item_id, "recording")
        facts["two_consents_started_separate_worker"] = True
        work = Path(settings.RECORDING_WORK_ROOT) / f"{item.pk}-{item.lease}.wav"
        await asyncio.sleep(4)
        assert work.exists() and work.stat().st_uid == 10001 and work.stat().st_mode & 0o777 == 0o600
        facts["temporary_pcm_owner"] = work.stat().st_uid
        facts["temporary_pcm_permissions"] = "0600"
        facts["phase"] = "withdrawal"
        await request(clients["student"], action, data={"action": "withdraw", "recording_id": item_id})
        item = await wait_state(item_id, "ready")
        assert item.stop_reason == "consent_withdrawn" and not item.error_code
        assert item.student_samples > 16000 and item.teacher_samples > 16000
        assert Path(storages["private"].path(item.file.name)).stat().st_mode & 0o777 == 0o600
        facts["stored_wav_permissions"] = "0600"
        deadline = time.monotonic() + 5
        while work.exists() and time.monotonic() < deadline:
            await asyncio.sleep(.1)
        assert not work.exists()
        facts["withdrawal_stopped_capture"] = True
        facts["temporary_pcm_removed"] = True
        facts["phase"] = "private_https_audio"
        audio = reverse("recording_audio", args=[booking.pk, item.pk])
        body, headers = await request(clients["student"], audio)
        assert hashlib.sha256(body).hexdigest() == item.sha256 and len(body) == item.size
        assert "no-store" in headers["Cache-Control"]
        teacher_body, _ = await request(clients["teacher"], audio + "?download=1")
        assert teacher_body == body
        partial, headers = await request(clients["student"], audio, headers={"Range": "bytes=0-43"}, expected=206)
        assert partial == body[:44] and headers["Content-Range"] == f"bytes 0-43/{len(body)}"
        for role in ("guardian", "admin", "support"):
            await request(clients[role], audio, expected=404)
        await request(clients["student"], "/private/" + item.file.name, expected=404)
        facts.update(participants_can_play_and_download=True, other_roles_cannot_read=True,
            public_file_path_denied=True, range_request_verified=True, sha256_verified=True)
        with wave.open(io.BytesIO(body), "rb") as wav:
            assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (16000, 2, 2)
            pcm = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").reshape(-1, 2).astype(float)
        peaks = []
        for channel, frequency in ((0, 440), (1, 660)):
            values = pcm[:, channel]
            assert np.max(np.abs(values)) > 500
            spectrum = np.abs(np.fft.rfft(values * np.hanning(len(values))))
            found = float(np.fft.rfftfreq(len(values), 1 / 16000)[np.argmax(spectrum)])
            assert abs(found - frequency) < 15
            peaks.append(round(found, 2))
        facts.update(frequencies_hz=peaks, seconds=round(item.samples / 16000, 3), bytes=len(body),
            student_samples=item.student_samples, teacher_samples=item.teacher_samples)
        facts["phase"] = "fresh_consent_and_expiry"
        new_body, _ = await request(clients["teacher"], action, data={"action": "agree", "agree": "yes"})
        new_id = json.loads(new_body)["current"]["id"]
        assert new_id != item_id
        await asyncio.sleep(2)
        new = await sync_to_async(AudioRecording.objects.get)(pk=new_id)
        assert new.status == "awaiting" and new.lease is None
        await request(clients["teacher"], action, data={"action": "withdraw", "recording_id": new_id})
        facts["new_attempt_requires_two_fresh_consents"] = True
        stored_name = item.file.name
        await sync_to_async(AudioRecording.objects.filter(pk=item_id).update)(expires_at=timezone.now() - timedelta(seconds=1))
        await request(clients["student"], audio, expected=404)
        await wait_state(item_id, "expired")
        assert not private_storage().exists(stored_name)
        facts["expired_audio_denied_and_deleted_by_worker"] = True
        orphan = Path(settings.RECORDING_WORK_ROOT) / f"{uuid.uuid4()}-{uuid.uuid4()}.wav"
        orphan.write_bytes(b"synthetic orphan PCM")
        orphan.chmod(0o600)
        os.utime(orphan, (time.time() - 700, time.time() - 700))
        deadline = time.monotonic() + 5
        while orphan.exists() and time.monotonic() < deadline:
            await asyncio.sleep(.1)
        assert not orphan.exists()
        facts["old_orphan_pcm_removed_by_worker"] = True
        facts["phase"] = "complete"
        facts["passed"] = True
    finally:
        for producer in producers:
            producer.cancel()
        await asyncio.gather(*producers, return_exceptions=True)
        for client in clients.values():
            await client.close()
        await asyncio.gather(*(room.disconnect() for room in rooms), return_exceptions=True)
        for source in sources:
            await source.aclose()
        with contextlib.suppress(Exception):
            await sync_to_async(delete_room)(name)


if __name__ == "__main__":
    guard()
    if sys.argv[1:] == ["--prepare-trust"]:
        # Public certificates only. Preserve production recorder UID/read-only FS.
        shutil.copytree("/etc/ssl/certs", "/trust", dirs_exist_ok=True, symlinks=False)
        print(json.dumps({"trial_trust_prepared": True}))
    else:
        facts = {"passed": False, "phase": "setup"}
        try:
            asyncio.run(exercise(facts))
        except Exception as error:
            facts["error_type"] = type(error).__name__
        print(json.dumps(facts))
