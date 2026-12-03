"""Real HTTPS/WSS checks against two isolated Daphne containers and shared Redis."""
import asyncio
from contextlib import AsyncExitStack
import json
import ssl
import time
import uuid

import aiohttp

from scripts.verify_deployment import csrf


SITE = "https://localhost:8871"


async def exercise_board(folder, compose, run, report, installation_login):
    async def command(*arguments, **kwargs):
        return await asyncio.to_thread(run, compose + list(arguments), **kwargs)

    async def fixture(action, *arguments):
        output = await command("exec", "-T", "-e", "DARS_BOARD_TRIAL=1", "app", "python",
            "deploy/check_board_fixture.py", action, *arguments, capture=True)
        return json.loads(output)

    people = await fixture("prepare")
    booking_id = people["booking_id"]
    context = ssl.create_default_context(cafile=str(folder / "root.crt"))
    report.update(synthetic=True, real_payment=False, video_provider_used=False, tls_verified=True,
        booking_id=booking_id, nodes=["app", "app-peer"], checkpoints=[])

    async with AsyncExitStack() as stack:
        sockets = []

        async def login(email, password):
            client = await stack.enter_async_context(aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(ssl=context), cookie_jar=aiohttp.CookieJar(),
                timeout=aiohttp.ClientTimeout(total=15), headers={"Accept-Language": "en"}))
            async with client.get(SITE + "/login/") as response:
                assert response.status == 200
                token = csrf(await response.text())
            async with client.post(SITE + "/login/", data={"csrfmiddlewaretoken": token, "username": email, "password": password},
                    headers={"Origin": SITE, "Referer": SITE + "/login/"}, allow_redirects=False) as response:
                await response.read()
                assert response.status == 302
            return client

        clients = {role: await login(email, people["password"]) for role, email in people["people"].items()}
        outsider = await login(**installation_login)
        anonymous = await stack.enter_async_context(aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=context)))

        async def receive(ws, predicate, timeout=12):
            async with asyncio.timeout(timeout):
                while True:
                    incoming = await ws.receive()
                    assert incoming.type == aiohttp.WSMsgType.TEXT, ("Unexpected socket closure", incoming.type, ws.close_code)
                    value = json.loads(incoming.data)
                    if predicate(value):
                        return value

        async def connect(client, node, retry_after_restart=False):
            # As in the browser's reconnect loop, a transport left in the pool
            # by the Redis restart can fail its first use. Bound the retry window.
            deadline = time.monotonic() + 20
            attempts = 0
            while True:
                attempts += 1
                try:
                    ws = await client.ws_connect(SITE + f"/cluster/{node}/ws/classroom/{booking_id}/board/", origin=SITE)
                    break
                except (aiohttp.WSServerHandshakeError, aiohttp.ClientConnectionError) as exc:
                    transient = not isinstance(exc, aiohttp.WSServerHandshakeError) or exc.status in {500, 502, 503, 504}
                    if not retry_after_restart or not transient or time.monotonic() >= deadline:
                        raise
                    await asyncio.sleep(0.5)
            if retry_after_restart:
                report.setdefault("reconnect_attempts_after_redis", {})[node] = attempts
            sockets.append(ws)
            state = await receive(ws, lambda value: value["type"] == "snapshot")
            return ws, state

        # The marker comes from the disposable proxy's deterministic route, not application code.
        for node in ("a", "b"):
            async with clients["student"].get(SITE + f"/cluster/{node}/account/") as response:
                assert response.status == 200 and response.headers["X-Dars-Trial-Node"] == node
                assert "Synthetic board student" in await response.text()

        denials = []
        for node in ("a", "b"):
            for role, client in [("anonymous", anonymous), ("outsider", outsider),
                    *[(role, clients[role]) for role in ("guardian", "administrator", "support")]]:
                try:
                    ws = await client.ws_connect(SITE + f"/cluster/{node}/ws/classroom/{booking_id}/board/", origin=SITE)
                except aiohttp.WSServerHandshakeError as exc:
                    assert exc.status == 403
                    denials.append({"node": node, "role": role, "status": exc.status})
                else:
                    await ws.close()
                    raise AssertionError("Non-participant entered the board")
            try:
                ws = await clients["student"].ws_connect(SITE + f"/cluster/{node}/ws/classroom/{booking_id}/board/", origin="https://untrusted.example.test")
            except aiohttp.WSServerHandshakeError as exc:
                assert exc.status == 403
                denials.append({"node": node, "role": "participant_wrong_origin", "status": exc.status})
            else:
                await ws.close()
                raise AssertionError("Wrong Origin entered the board")
        report["denials"] = denials
        student, initial = await connect(clients["student"], "a")
        teacher, second = await connect(clients["teacher"], "b")
        assert initial["revision"] == second["revision"] == 0 and not initial["items"]
        assert initial["actor"] == "student" and second["canClear"]

        def operation(revision, text):
            return {"type": "apply", "opId": str(uuid.uuid4()), "baseRevision": revision,
                "payload": {"kind": "text", "color": "#2563eb", "x": 50, "y": 80, "text": text}}

        async def delivered(ws, message):
            return await receive(ws, lambda value: value["type"] == "change" and value["opId"] == message["opId"])

        async def across(sender, message):
            await sender.send_json(message)
            first, second = await asyncio.gather(delivered(student, message), delivered(teacher, message))
            assert first == second
            return first["revision"]

        first = operation(0, "Learner / طالب")
        assert await across(student, first) == 1
        assert await across(teacher, operation(1, "Teacher / معلم")) == 2
        report["checkpoints"].append({"case": "two_way_cross_process_delivery", "revision": 2})

        concurrent = [operation(2, "Concurrent learner"), operation(2, "Concurrent teacher")]
        await asyncio.gather(student.send_json(concurrent[0]), teacher.send_json(concurrent[1]))
        received = []
        for ws in (student, teacher):
            values = [await receive(ws, lambda value: value["type"] == "change") for _ in range(2)]
            assert {value["opId"] for value in values} == {value["opId"] for value in concurrent}
            assert [value["revision"] for value in values] == [3, 4]
            received.append(values)
        assert received[0] == received[1]
        report["checkpoints"].append({"case": "concurrent_writes_serialized", "revision": 4})

        # Cross multiple BZPOPMIN waits without sending any board operations.
        # This caught redis-py 8's default socket timeout matching the 5s wait.
        started_idle = time.monotonic()
        for _ in range(3):
            for ws in (student, teacher):
                heartbeat = await receive(ws, lambda value: value["type"] == "heartbeat")
                assert heartbeat["revision"] == 4
        report["idle_without_operations_ms"] = round((time.monotonic() - started_idle) * 1000, 3)
        assert report["idle_without_operations_ms"] >= 10000

        # Abruptly terminate only the second synthetic server, not the working site.
        before = (await command("ps", "-q", "app-peer", capture=True)).decode().strip()
        await command("kill", "-s", "SIGKILL", "app-peer")
        await teacher.close()
        during_restart = operation(4, "First process remains available")
        await student.send_json(during_restart)
        assert (await delivered(student, during_restart))["revision"] == 5
        await command("up", "-d", "--no-build", "--no-deps", "--wait", "--wait-timeout", "60", "app-peer", timeout=90)
        teacher, recovered = await connect(clients["teacher"], "b")
        after = (await command("ps", "-q", "app-peer", capture=True)).decode().strip()
        assert before == after and recovered["revision"] == 5 and len(recovered["items"]) == 5
        await student.send_json(first)
        retry = await receive(student, lambda value: value.get("ack") == first["opId"])
        assert retry["type"] == "snapshot" and retry["revision"] == 5 and len(retry["items"]) == 5
        stale = {"type": "apply", "opId": str(uuid.uuid4()), "baseRevision": 2, "payload": {"kind": "clear"}}
        await teacher.send_json(stale)
        conflict = await receive(teacher, lambda value: value.get("ack") == stale["opId"])
        assert conflict["error"] == "conflict" and conflict["revision"] == 5
        report["checkpoints"].append({"case": "peer_sigkill_reconnect_retry_and_conflict", "revision": 5})

        missed = await fixture("commit-unannounced", booking_id)
        assert missed["revision"] == 6
        for ws in (student, teacher):
            heartbeat = await receive(ws, lambda value: value["type"] == "heartbeat" and value["revision"] == 6)
            assert heartbeat["revision"] == 6
            # Same sync request used by static/whiteboard.js after a revision mismatch.
            await ws.send_json({"type": "sync"})
            state = await receive(ws, lambda value: value["type"] == "snapshot")
            assert state["revision"] == 6 and len(state["items"]) == 6
        await student.send_json(missed["message"])
        recovered_ack = await receive(student, lambda value: value.get("ack") == missed["message"]["opId"])
        assert recovered_ack["revision"] == 6
        report["checkpoints"].append({"case": "committed_without_notification_heartbeat_sync_retry", "revision": 6})

        await asyncio.gather(student.close(), teacher.close())
        # Redis is a transient delivery layer. No Redis persistence is enabled in this profile.
        await command("restart", "redis", timeout=60)
        await command("up", "-d", "--no-build", "--wait", "--wait-timeout", "60", "redis", timeout=90)
        student, student_state = await connect(clients["student"], "a", retry_after_restart=True)
        teacher, teacher_state = await connect(clients["teacher"], "b", retry_after_restart=True)
        assert student_state["items"] == teacher_state["items"] and student_state["revision"] == teacher_state["revision"] == 6
        assert await across(teacher, operation(6, "After Redis restart / بعد إعادة التشغيل")) == 7
        report["checkpoints"].append({"case": "redis_restart_reconnect_and_new_delivery", "revision": 7})

        # A normal logout must invalidate the same session on both application processes.
        other, other_state = await connect(clients["student"], "b")
        assert other_state["revision"] == 7
        async with clients["student"].get(SITE + "/account/") as response:
            token = csrf(await response.text())
        async with clients["student"].post(SITE + "/logout/", data={"csrfmiddlewaretoken": token},
                headers={"Origin": SITE, "Referer": SITE + "/account/"}, allow_redirects=False) as response:
            await response.read()
            assert response.status == 302

        async def closed_for_access(ws):
            async with asyncio.timeout(12):
                while True:
                    value = await ws.receive()
                    if value.type == aiohttp.WSMsgType.CLOSE:
                        assert value.data == 4403
                        return value.data
                    assert value.type == aiohttp.WSMsgType.TEXT

        assert await asyncio.gather(closed_for_access(student), closed_for_access(other)) == [4403, 4403]
        report["logout_revokes_both_processes"] = True
        clients["student"] = await login(people["people"]["student"], people["password"])
        student, _ = await connect(clients["student"], "a")
        started = time.monotonic()
        assert (await fixture("revoke", booking_id))["synthetic_student_blocked"]
        assert await asyncio.gather(closed_for_access(student), closed_for_access(teacher)) == [4403, 4403]
        report["blocking_revokes_both_participants"] = True
        report["blocking_observed_ms"] = round((time.monotonic() - started) * 1000, 3)
        final = await fixture("inspect", booking_id)
        assert final["revision"] == len(final["items"]) == len(final["changes"]) == 7
        assert [value["revision"] for value in final["changes"]] == list(range(1, 8))
        assert len({value["operation_id"] for value in final["changes"]}) == 7
        assert final["credit_status"] == "reserved" and final["booking_status"] == "confirmed"
        report["final_database"] = final
        report["passed"] = True
        for ws in sockets:
            await ws.close()
