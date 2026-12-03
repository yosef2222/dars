import copy
import asyncio
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.db import close_old_connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from accounts.models import GuardianLink
from classroom.models import Classroom
from classroom.tests import ClassroomFixtures, LOCAL
from scheduling.models import Booking
from scheduling.services import cancel_booking
from .models import Board, BoardChange
from .services import BoardError, apply_operation, read_board, validate_message


MEMORY = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}


class BoardFixtures(ClassroomFixtures):
    def setup_board(self):
        self.setup_classroom()
        Classroom.objects.create(booking=self.booking, room_name="dars-" + self.booking.pk.hex, status="ready")

    def message(self, payload=None, revision=0, op=None):
        return {"type": "apply", "opId": str(op or uuid.uuid4()), "baseRevision": revision, "payload": payload or {"kind": "stroke", "color": "#2563eb", "width": 4, "points": [[40, 50], [100, 90]]}}


@override_settings(**LOCAL, CHANNEL_LAYERS=MEMORY)
class BoardServiceTests(BoardFixtures, TestCase):
    def setUp(self):
        self.setup_board()

    def test_snapshot_and_changes_are_persistent(self):
        self.assertEqual(read_board(self.student, self.booking.pk)["items"], [])
        response, broadcast = apply_operation(self.student, self.booking.pk, self.message())
        self.assertTrue(broadcast)
        self.assertEqual(response["revision"], 1)
        state = read_board(self.teacher, self.booking.pk)
        self.assertTrue(state["canClear"])
        self.assertEqual(state["items"][0]["author"], "student")
        self.assertEqual(BoardChange.objects.count(), 1)

    def test_duplicate_request_has_one_change_and_returns_current_snapshot(self):
        message = self.message()
        apply_operation(self.student, self.booking.pk, message)
        apply_operation(self.teacher, self.booking.pk, self.message({"kind": "clear"}, revision=1))
        repeated, broadcast = apply_operation(self.student, self.booking.pk, message)
        self.assertFalse(broadcast)
        self.assertEqual(repeated["revision"], 2)
        self.assertEqual(repeated["items"], [])
        self.assertEqual(repeated["ack"], message["opId"])
        self.assertEqual(BoardChange.objects.count(), 2)

    def test_reused_uuid_with_other_actor_or_payload_is_rejected(self):
        message = self.message()
        apply_operation(self.student, self.booking.pk, message)
        with self.assertRaises(BoardError):
            apply_operation(self.teacher, self.booking.pk, message)
        changed = copy.deepcopy(message)
        changed["payload"]["width"] = 7
        with self.assertRaises(BoardError):
            apply_operation(self.student, self.booking.pk, changed)
        self.assertEqual(BoardChange.objects.count(), 1)

    def test_undo_removes_only_actors_last_item(self):
        apply_operation(self.student, self.booking.pk, self.message())
        apply_operation(self.teacher, self.booking.pk, self.message())
        apply_operation(self.student, self.booking.pk, self.message({"kind": "undo"}, revision=2))
        items = Board.objects.get().items
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["author"], "teacher")

    def test_stale_clear_or_undo_returns_conflict_and_does_not_remove_work(self):
        apply_operation(self.student, self.booking.pk, self.message())
        for kind in ("clear", "undo"):
            response, changed = apply_operation(self.teacher, self.booking.pk, self.message({"kind": kind}))
            self.assertFalse(changed)
            self.assertEqual(response["error"], "conflict")
        self.assertEqual(len(Board.objects.get().items), 1)

    def test_only_teacher_can_clear_and_text_is_data(self):
        text = "المعادلة 2x + 3 = 11 <script>alert(1)</script>"
        payload = {"kind": "text", "color": "#173f38", "x": 930, "y": 80, "text": text}
        apply_operation(self.student, self.booking.pk, self.message(payload))
        self.assertEqual(read_board(self.teacher, self.booking.pk)["items"][0]["text"], text)
        with self.assertRaises(PermissionDenied):
            apply_operation(self.student, self.booking.pk, self.message({"kind": "clear"}, revision=1))
        apply_operation(self.teacher, self.booking.pk, self.message({"kind": "clear"}, revision=1))
        self.assertEqual(Board.objects.get().items, [])

    def test_parent_admin_outsider_and_anonymous_cannot_read_or_write(self):
        parent = self.make_user("board-parent@example.test", "guardian")
        GuardianLink.objects.create(guardian=parent, student=self.student)
        outsider = self.make_user("board-other@example.test", "student")
        for actor in (parent, self.reviewer, outsider, AnonymousUser()):
            with self.subTest(actor=actor):
                with self.assertRaises(PermissionDenied):
                    read_board(actor, self.booking.pk)
                with self.assertRaises(PermissionDenied):
                    apply_operation(actor, self.booking.pk, self.message())
        self.assertFalse(Board.objects.exists())

    def test_access_window_rechecked_on_every_operation(self):
        read_board(self.student, self.booking.pk)
        with patch("classroom.services.timezone.now", return_value=self.booking.ends_at + timedelta(minutes=15)):
            with self.assertRaises(PermissionDenied):
                apply_operation(self.student, self.booking.pk, self.message())
        self.assertEqual(BoardChange.objects.count(), 0)

    def test_cancel_block_and_room_closure_revoke_access(self):
        for field, value in (("status", "cancelled_by_teacher"), ("status", "confirmed")):
            Booking.objects.filter(pk=self.booking.pk).update(**{field: value})
            if value != "confirmed":
                with self.assertRaises(PermissionDenied):
                    read_board(self.student, self.booking.pk)
        self.teacher.is_active = False
        self.teacher.save(update_fields=["is_active"])
        with self.assertRaises(PermissionDenied):
            read_board(self.student, self.booking.pk)
        self.teacher.is_active = True
        self.teacher.save(update_fields=["is_active"])
        Classroom.objects.update(status="closing")
        with self.assertRaises(PermissionDenied):
            read_board(self.student, self.booking.pk)

    def test_payload_bounds_and_unknown_fields(self):
        invalid = []
        for key, value in (("points", [[-1, 20]]), ("points", [[1, 601]]), ("points", [[True, 2]]), ("points", [[1, 2]] * 301), ("color", []), ("color", "red"), ("width", 5), ("width", True), ("author", "teacher")):
            message = self.message()
            message["payload"][key] = value
            invalid.append(message)
        invalid += [self.message({"kind": "text", "text": "x" * 201, "color": "#173f38", "x": 1, "y": 1}), self.message({"kind": "text", "text": "a\nb", "color": "#173f38", "x": 1, "y": 1}), self.message(revision=True), self.message(op="not-uuid")]
        for message in invalid:
            with self.subTest(message=message):
                with self.assertRaises(BoardError):
                    validate_message(message)
        self.assertFalse(Board.objects.exists())

    def test_limits_reject_without_partial_writes(self):
        read_board(self.student, self.booking.pk)
        with patch("whiteboard.services.MAX_ITEMS", 0):
            with self.assertRaises(BoardError):
                apply_operation(self.student, self.booking.pk, self.message())
        with patch("whiteboard.services.MAX_POINTS", 1):
            with self.assertRaises(BoardError):
                apply_operation(self.student, self.booking.pk, self.message())
        with patch("whiteboard.services.MAX_OPERATIONS", 0):
            with self.assertRaises(BoardError):
                apply_operation(self.student, self.booking.pk, self.message())
        self.assertEqual(Board.objects.get().revision, 0)
        self.assertFalse(BoardChange.objects.exists())


@override_settings(**LOCAL, CHANNEL_LAYERS=MEMORY)
class BoardSocketTests(BoardFixtures, TransactionTestCase):
    serialized_rollback = True

    def setUp(self):
        self.setup_board()
        self.cookies = {}
        for actor in (self.student, self.teacher, self.reviewer):
            client = Client()
            client.force_login(actor)
            self.cookies[actor.pk] = f"sessionid={client.session.session_key}".encode()

    def socket(self, actor=None, origin=b"http://127.0.0.1:8765", booking=None):
        from config.asgi import application
        headers = [] if origin is None else [(b"origin", origin)]
        if actor:
            headers.append((b"cookie", self.cookies[actor.pk]))
        return WebsocketCommunicator(application, f"/ws/classroom/{booking or self.booking.pk}/board/", headers=headers)

    async def test_two_participants_broadcast_and_reconnect_snapshot(self):
        first, second = self.socket(self.student), self.socket(self.teacher)
        try:
            self.assertTrue((await first.connect())[0])
            self.assertTrue((await second.connect())[0])
            await first.receive_json_from(); await second.receive_json_from()
            await first.send_json_to(self.message())
            sent, received = await first.receive_json_from(), await second.receive_json_from()
            self.assertEqual(sent, received)
            self.assertEqual(received["revision"], 1)
            await second.disconnect()
            second = self.socket(self.teacher)
            self.assertTrue((await second.connect())[0])
            state = await second.receive_json_from()
            self.assertEqual(state["items"][0]["id"], sent["opId"])
            self.assertEqual(state["revision"], 1)
        finally:
            await first.disconnect(); await second.disconnect()

    async def test_simultaneous_socket_changes_recover_one_committed_snapshot(self):
        first, second = self.socket(self.student), self.socket(self.teacher)
        try:
            self.assertTrue((await first.connect())[0])
            self.assertTrue((await second.connect())[0])
            await first.receive_json_from()
            await second.receive_json_from()
            messages = [self.message(), self.message()]
            await asyncio.gather(first.send_json_to(messages[0]), second.send_json_to(messages[1]))
            for socket in (first, second):
                changes = [await socket.receive_json_from(timeout=3), await socket.receive_json_from(timeout=3)]
                self.assertEqual({value["revision"] for value in changes}, {1, 2})
                self.assertEqual({value["opId"] for value in changes}, {value["opId"] for value in messages})
                await socket.send_json_to({"type": "sync"})
                state = await socket.receive_json_from(timeout=3)
                self.assertEqual(state["revision"], 2)
                self.assertEqual({value["id"] for value in state["items"]}, {value["opId"] for value in messages})
        finally:
            await first.disconnect()
            await second.disconnect()

    async def test_origin_missing_wrong_port_and_cross_site_rejected(self):
        for origin in (None, b"http://evil.example", b"http://127.0.0.1:9999", b"null"):
            socket = self.socket(self.student, origin=origin)
            self.assertFalse((await socket.connect())[0])
            await socket.disconnect()

    async def test_anonymous_admin_and_other_booking_rejected(self):
        for socket in (self.socket(), self.socket(self.reviewer), self.socket(self.student, booking=uuid.uuid4())):
            self.assertFalse((await socket.connect())[0])
            await socket.disconnect()

    async def test_invalid_json_and_oversize_are_bounded(self):
        socket = self.socket(self.student)
        self.assertTrue((await socket.connect())[0]); await socket.receive_json_from()
        await socket.send_to(text_data='{"number":NaN}')
        self.assertEqual((await socket.receive_json_from())["code"], "invalid")
        await socket.send_to(text_data="x" * 16385)
        self.assertEqual((await socket.receive_output())["code"], 1009)
        await socket.disconnect()

    async def test_logout_revokes_a_previously_open_socket(self):
        socket = self.socket(self.student)
        self.assertTrue((await socket.connect())[0]); await socket.receive_json_from()
        key = self.cookies[self.student.pk].decode().split("=", 1)[1]
        await database_sync_to_async(lambda: Session.objects.filter(session_key=key).delete())()
        await socket.send_json_to({"type": "sync"})
        self.assertEqual((await socket.receive_output())["code"], 4403)
        await socket.disconnect()

    @override_settings(BOARD_HEARTBEAT_SECONDS=0.05)
    async def test_idle_socket_closes_after_cancellation(self):
        socket = self.socket(self.student)
        self.assertTrue((await socket.connect())[0]); await socket.receive_json_from()
        await database_sync_to_async(cancel_booking)(self.teacher, self.booking.pk, "Test cancellation")
        while True:
            event = await socket.receive_output(timeout=2)
            if event["type"] == "websocket.close":
                self.assertEqual(event["code"], 4403)
                break
        await socket.disconnect()

    async def test_repeated_sync_is_rate_limited(self):
        socket = self.socket(self.student)
        self.assertTrue((await socket.connect())[0]); await socket.receive_json_from()
        for _ in range(30):
            await socket.send_json_to({"type": "sync"})
            await socket.receive_json_from()
        await socket.send_json_to({"type": "sync"})
        self.assertEqual((await socket.receive_output())["code"], 4429)
        await socket.disconnect()


@override_settings(**LOCAL)
class BoardConcurrencyTests(BoardFixtures, TransactionTestCase):
    serialized_rollback = True

    def setUp(self):
        self.setup_board()

    def concurrent(self, first_actor, first_message, second_actor, second_message):
        barrier = Barrier(2)
        def run(actor, message):
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                return apply_operation(actor, self.booking.pk, message)
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(run, first_actor, first_message), pool.submit(run, second_actor, second_message)]
            return [future.result(timeout=15) for future in futures]

    def test_simultaneous_adds_preserve_both_items_and_revision_order(self):
        self.concurrent(self.student, self.message(), self.teacher, self.message())
        self.assertEqual(Board.objects.get().revision, 2)
        self.assertEqual(len(Board.objects.get().items), 2)
        self.assertEqual(set(BoardChange.objects.values_list("revision", flat=True)), {1, 2})

    def test_simultaneous_duplicate_is_committed_once(self):
        message = self.message()
        self.concurrent(self.student, message, self.student, message)
        self.assertEqual(Board.objects.get().revision, 1)
        self.assertEqual(BoardChange.objects.count(), 1)
