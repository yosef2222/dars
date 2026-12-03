"""Synthetic board data and bounded inspection, never an HTTP endpoint."""
from datetime import timedelta
import json
import os
from pathlib import Path
import secrets
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import django
django.setup()
from django.conf import settings
from django.contrib.auth.models import Group
from django.db import transaction
from django.utils import timezone

from accounts.models import GuardianLink, StudentProfile, TeacherProfile, User
from catalog.models import Program, TeacherOffering
from classroom.models import Classroom
from contracts.models import Contract, ContractTemplate
from payments.models import LessonCredit, Order
from scheduling.models import AvailabilitySlot, Booking
from teachers.models import ApplicationRevision, TeacherApplication
from whiteboard.models import Board
from whiteboard.services import apply_operation


def guard():
    if (os.environ.get("DARS_BOARD_TRIAL") != "1" or not Path("/.dockerenv").exists() or settings.DEBUG
            or settings.DATABASES["default"]["HOST"] != "db" or settings.DATABASES["default"]["NAME"] != "dars"
            or any(mode != "disabled" for mode in (settings.PAYMENTS_MODE, settings.CLASSROOM_MODE, settings.RECORDING_MODE))
            or settings.CSRF_TRUSTED_ORIGINS != ["https://localhost:8871"]):
        raise RuntimeError("Board fixture requires the isolated local installation trial")


@transaction.atomic
def prepare():
    guard()
    if (set(User.objects.values_list("email", flat=True)) != {"installation-learner@example.test"}
            or Booking.objects.exists() or Contract.objects.exists() or Order.objects.exists()):
        raise RuntimeError("Board fixture requires a fresh database")
    password = secrets.token_urlsafe(24)
    people = {}
    for role in ("student", "teacher", "guardian", "administrator", "support"):
        user = User.objects.create_user("board-" + role + "@example.test", password,
            full_name="Synthetic board " + role, preferred_language="en")
        user.groups.add(Group.objects.get(name=role))
        people[role] = user
    student, teacher = people["student"], people["teacher"]
    StudentProfile.objects.create(user=student)
    TeacherProfile.objects.create(user=teacher, approved=True)
    GuardianLink.objects.create(guardian=people["guardian"], student=student)
    application = TeacherApplication.objects.create(teacher=teacher, status="approved", revision=1)
    revision = ApplicationRevision.objects.create(application=application, number=1, snapshot={"synthetic": True})
    now = timezone.now()
    contract = Contract.objects.create(teacher=teacher, application_revision=revision,
        template=ContractTemplate.objects.get(code="teaching-en", version=1),
        template_snapshot={"synthetic": True}, teacher_snapshot={"synthetic": True}, rate_per_lesson="7.125",
        currency="OMR", lesson_minutes=50, starts_on=now.date(), status="active", document_sha256="0" * 64,
        created_by=people["administrator"], activated_at=now)
    program = Program.objects.get(slug="math-foundations")
    offering = TeacherOffering.objects.create(teacher=teacher, program=program, price="12.345", published=True)
    order = Order.objects.create(checkout_token=uuid.uuid4(), purchaser=student, student=student, offering=offering,
        teacher=teacher, program=program, description_en="Synthetic board trial, no bank payment", description_ar="اختبار اللوحة",
        teacher_name=teacher.full_name, lesson_minutes=50, amount="12.345", currency="OMR", status="paid", paid_at=now)
    credit = LessonCredit.objects.create(order=order, status="reserved")
    starts, ends = now + timedelta(minutes=1), now + timedelta(minutes=51)
    slot = AvailabilitySlot.objects.create(teacher=teacher, starts_at=starts, ends_at=ends, lesson_minutes=50)
    booking = Booking.objects.create(request_token=uuid.uuid4(), slot=slot, credit=credit, teacher=teacher, student=student,
        booked_by=student, starts_at=starts, ends_at=ends, lesson_minutes=50, contract=contract, teacher_fee="7.125", currency="OMR")
    # The video provider is deliberately disabled: this trial tests only the board.
    Classroom.objects.create(booking=booking, room_name="dars-" + booking.pk.hex, status="ready")
    return {"booking_id": str(booking.pk), "password": password,
        "people": {role: user.email for role, user in people.items()}}


def trial_booking(booking_id):
    guard()
    return Booking.objects.get(pk=booking_id, student__email="board-student@example.test",
        teacher__email="board-teacher@example.test", credit__order__description_en="Synthetic board trial, no bank payment")


def inspect(booking_id):
    booking = trial_booking(booking_id)
    board = Board.objects.get(booking=booking)
    return {"revision": board.revision, "items": board.items,
        "changes": list(board.changes.order_by("revision").values("revision", "operation_id", "change")),
        "booking_status": booking.status, "credit_status": booking.credit.status}


def commit_unannounced(booking_id):
    booking = trial_booking(booking_id)
    message = {"type": "apply", "opId": str(uuid.uuid4()), "baseRevision": booking.board.revision,
        "payload": {"kind": "text", "color": "#173f38", "x": 50, "y": 200, "text": "Saved without notification / محفوظ"}}
    state, broadcast = apply_operation(booking.student, booking.pk, message)
    assert broadcast
    # Intentionally omit group_send, modelling a failure after the DB commit.
    return {"message": message, "revision": state["revision"]}


@transaction.atomic
def revoke(booking_id):
    booking = trial_booking(booking_id)
    # Administrative account blocking, shared through PostgreSQL across nodes.
    User.objects.filter(pk=booking.student_id).update(is_active=False)
    return {"synthetic_student_blocked": True}


if __name__ == "__main__":
    command, *arguments = sys.argv[1:]
    if command == "prepare" and not arguments:
        result = prepare()
    elif command in {"inspect", "revoke", "commit-unannounced"} and len(arguments) == 1:
        result = {"inspect": inspect, "revoke": revoke, "commit-unannounced": commit_unannounced}[command](uuid.UUID(arguments[0]))
    else:
        raise ValueError("Unknown board trial action")
    # Credentials are captured in memory by the verifier, never written to its report.
    print(json.dumps(result, default=str, ensure_ascii=False))
