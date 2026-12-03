import hashlib
import json
import uuid

from django.core.exceptions import PermissionDenied
from django.db import transaction

from classroom.models import Classroom
from classroom.services import access_problem, participant_booking
from core.audit import record
from .models import Board, BoardChange


COLORS = {"#173f38", "#2563eb", "#b33b45", "#9b741d"}
MAX_ITEMS, MAX_POINTS, MAX_OPERATIONS = 300, 12000, 2000


class BoardError(Exception):
    def __init__(self, code):
        self.code = code


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise BoardError("invalid")
    return value


def validate_message(message):
    if not isinstance(message, dict) or set(message) != {"type", "opId", "baseRevision", "payload"} or message["type"] != "apply":
        raise BoardError("invalid")
    try:
        operation = uuid.UUID(message["opId"])
    except (ValueError, TypeError, AttributeError):
        raise BoardError("invalid") from None
    integer(message["baseRevision"], 0, MAX_OPERATIONS)
    payload = message["payload"]
    if not isinstance(payload, dict):
        raise BoardError("invalid")
    kind = payload.get("kind")
    if kind == "stroke":
        if set(payload) != {"kind", "color", "width", "points"} or not isinstance(payload["color"], str) or payload["color"] not in COLORS:
            raise BoardError("invalid")
        if type(payload["width"]) is not int or payload["width"] not in (2, 4, 7):
            raise BoardError("invalid")
        if not isinstance(payload["points"], list) or not 1 <= len(payload["points"]) <= 300:
            raise BoardError("invalid")
        for point in payload["points"]:
            if not isinstance(point, list) or len(point) != 2:
                raise BoardError("invalid")
            integer(point[0], 0, 1000)
            integer(point[1], 0, 600)
    elif kind == "text":
        if set(payload) != {"kind", "color", "x", "y", "text"} or not isinstance(payload["color"], str) or payload["color"] not in COLORS:
            raise BoardError("invalid")
        integer(payload["x"], 0, 1000)
        integer(payload["y"], 0, 600)
        if not isinstance(payload["text"], str) or not payload["text"].strip() or len(payload["text"]) > 200 or any(ord(char) < 32 for char in payload["text"]):
            raise BoardError("invalid")
    elif kind in ("undo", "clear"):
        if set(payload) != {"kind"}:
            raise BoardError("invalid")
    else:
        raise BoardError("invalid")
    return operation


def booking_for_board(actor, booking_id):
    booking = participant_booking(actor, booking_id, lock=True)
    if access_problem(booking) or not Classroom.objects.filter(booking=booking, status="ready").exists():
        raise PermissionDenied
    return booking


def snapshot(board, actor, booking):
    return {"type": "snapshot", "revision": board.revision, "items": board.items, "actor": "teacher" if actor.pk == booking.teacher_id else "student", "canClear": actor.pk == booking.teacher_id}


@transaction.atomic
def read_board(actor, booking_id, full=True):
    booking = booking_for_board(actor, booking_id)
    board, _ = Board.objects.get_or_create(booking=booking)
    if full:
        return snapshot(board, actor, booking)
    return {"type": "heartbeat", "revision": board.revision}


@transaction.atomic
def apply_operation(actor, booking_id, message):
    operation_id = validate_message(message)
    booking = booking_for_board(actor, booking_id)
    board, _ = Board.objects.get_or_create(booking=booking)
    # All mutations lock the booking first, including the initial board creation.
    board = Board.objects.select_for_update().get(pk=board.pk)
    digest = hashlib.sha256(json.dumps(message, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    previous = BoardChange.objects.filter(board=board, operation_id=operation_id).first()
    if previous:
        if previous.actor_id != actor.pk or previous.request_hash != digest:
            raise BoardError("invalid")
        return {**snapshot(board, actor, booking), "ack": str(operation_id)}, False
    payload = message["payload"]
    kind = payload["kind"]
    if kind == "clear" and actor.pk != booking.teacher_id:
        raise PermissionDenied
    if message["baseRevision"] > board.revision or (kind in ("undo", "clear") and message["baseRevision"] != board.revision):
        return {**snapshot(board, actor, booking), "error": "conflict", "ack": str(operation_id)}, False
    if board.revision >= MAX_OPERATIONS:
        raise BoardError("exhausted")
    role = "teacher" if actor.pk == booking.teacher_id else "student"
    items = list(board.items)
    if kind in ("stroke", "text"):
        if len(items) >= MAX_ITEMS or sum(len(item.get("points", [])) for item in items) + len(payload.get("points", [])) > MAX_POINTS:
            raise BoardError("limit")
        item = {**payload, "id": str(operation_id), "author": role}
        items.append(item)
        change = {"kind": "add", "item": item}
    elif kind == "undo":
        own = next((item for item in reversed(items) if item["author"] == role), None)
        if own is None:
            return {**snapshot(board, actor, booking), "ack": str(operation_id)}, False
        items = [item for item in items if item["id"] != own["id"]]
        change = {"kind": "remove", "id": own["id"]}
    else:
        items, change = [], {"kind": "clear"}
    board.items, board.revision = items, board.revision + 1
    board.save(update_fields=["items", "revision", "updated_at"])
    BoardChange.objects.create(board=board, operation_id=operation_id, actor=actor, revision=board.revision, request_hash=digest, change=change)
    record(actor, "board_changed", board, revision=board.revision, kind=kind)
    return {"type": "change", "revision": board.revision, "opId": str(operation_id), "change": change}, True
