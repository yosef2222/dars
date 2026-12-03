"""Opt-in local integration check: real RTC connections -> signed HTTP webhooks.

Run after seed_manual_demo, Django and the configured local media server.
No cameras, microphones, speech or tokens are saved or printed.
"""
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()

from asgiref.sync import sync_to_async
from livekit import rtc
from django.utils import timezone
from accounts.models import User
from classroom.management.commands.seed_manual_demo import demo_folder
from classroom.provider import require_configuration
from classroom.services import issue_access
from core.audit import record
from lessons.models import Outcome, PresenceEvent, TeacherAccrual
from payments.providers import require_demo
from scheduling.models import Booking


def setup():
    require_configuration()
    require_demo()
    data = json.loads((demo_folder() / "data.json").read_text(encoding="utf-8"))
    booking = Booking.objects.get(pk=data["fixtures"]["classroom_booking_id"], is_demo=True, status="confirmed")
    actors = [User.objects.get(pk=data["accounts"][role]["id"], email=f"{role}-manual@example.test") for role in ("student", "teacher")]
    if [actor.pk for actor in actors] != [booking.student_id, booking.teacher_id]:
        raise RuntimeError("Fixture ownership mismatch")
    return booking.pk, [issue_access(actor, booking.pk) for actor in actors], timezone.now()


def evidence(booking_id, since):
    return list(PresenceEvent.objects.filter(booking_id=booking_id, received_at__gte=since).values("participant_id", "kind"))


def finish(booking_id, since, events):
    booking = Booking.objects.select_related("credit").get(pk=booking_id)
    assert booking.credit.status == "reserved"
    assert not Outcome.objects.filter(booking=booking).exists()
    assert not TeacherAccrual.objects.filter(booking=booking).exists()
    for uid in (booking.student_id, booking.teacher_id):
        assert {event["kind"] for event in events if event["participant_id"] == uid} == {"participant_joined", "participant_left"}
    PresenceEvent.objects.filter(booking=booking, received_at__gte=since).update(is_synthetic=True)
    record(booking.student, "demo_presence_checked", booking, synthetic_fixture=True, event_count=len(events))
    result = {"booking_id": str(booking.pk), "signed_http_delivery": True, "participants": 2, "joined_events": sum(e["kind"] == "participant_joined" for e in events), "left_events": sum(e["kind"] == "participant_left" for e in events), "credit_status": booking.credit.status, "no_automatic_settlement": True, "physical_devices": False}
    (demo_folder() / "presence-transport-results.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result))


async def main():
    booking_id, accesses, since = await sync_to_async(setup)()
    rooms = [rtc.Room(), rtc.Room()]
    try:
        for room, access in zip(rooms, accesses):
            await room.connect(access["url"], access["token"], options=rtc.RoomOptions(auto_subscribe=False))
        await asyncio.sleep(3)
    finally:
        for room in rooms:
            await room.disconnect()
    events = []
    for _ in range(15):
        events = await sync_to_async(evidence)(booking_id, since)
        if len(events) >= 4:
            break
        await asyncio.sleep(1)
    await sync_to_async(finish)(booking_id, since, events)


if __name__ == "__main__":
    asyncio.run(main())
