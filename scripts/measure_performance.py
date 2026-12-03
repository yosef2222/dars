"""Invoked by manage.py measure_performance; fixed loopback targets only."""
import asyncio
import contextlib
import csv
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import socket
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.performance_test")
import django
django.setup()

import aiohttp
from django.conf import settings
from core.performance import distribution, meets_target, prepare_pairs, require_performance_copy, rtt_within_budget

BASE = "http://127.0.0.1:8767"
ROUNDS = 30
REQUESTS_PER_ACTOR = 30
DELAY_SECONDS = .025


async def delay_at_least(seconds):
    # Some Windows event-loop timers can wake before perf_counter's deadline.
    deadline = time.perf_counter() + max(0, seconds)
    while (remaining := deadline - time.perf_counter()) > 0:
        await asyncio.sleep(remaining)


class DelayProxy:
    """At least 25 ms per forwarded TCP chunk/direction, on loopback only.

    This is a controlled delay model, not a reproduction of an Oman network.
    Ping/pong measurements determine whether the <=100 ms RTT condition holds.
    """
    def __init__(self):
        self.tasks = set()

    async def __aenter__(self):
        self.server = await asyncio.start_server(self.forward, "127.0.0.1", 8768)
        return self

    async def __aexit__(self, *_):
        self.server.close()
        await self.server.wait_closed()
        for task in tuple(self.tasks):
            task.cancel()
        await asyncio.gather(*tuple(self.tasks), return_exceptions=True)

    async def forward(self, incoming, outgoing):
        task = asyncio.current_task()
        self.tasks.add(task)
        upstream_writer = None
        pumps = []
        try:
            upstream, upstream_writer = await asyncio.open_connection("127.0.0.1", 8767)

            async def pump(reader, writer):
                while data := await reader.read(65536):
                    await delay_at_least(DELAY_SECONDS)
                    writer.write(data)
                    await writer.drain()

            pumps = [asyncio.create_task(pump(incoming, upstream_writer)), asyncio.create_task(pump(upstream, outgoing))]
            done, _ = await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
            for finished in done:
                finished.result()
        except (ConnectionError, OSError):
            pass
        finally:
            for pump_task in pumps:
                pump_task.cancel()
            await asyncio.gather(*pumps, return_exceptions=True)
            for writer in (outgoing, upstream_writer):
                if writer:
                    writer.close()
                    with contextlib.suppress(ConnectionError, OSError):
                        await writer.wait_closed()
            self.tasks.discard(task)


def available_ports():
    for port in (8767, 8768):
        with socket.socket() as candidate:
            if os.name == "nt":
                candidate.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            candidate.bind(("127.0.0.1", port))


async def wait_for_server(process):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as client:
        for _ in range(150):
            if process.poll() is not None:
                raise RuntimeError("Measurement server exited; inspect server.log")
            try:
                async with client.get(BASE + "/", headers={"Accept-Language": "en"}) as response:
                    if response.status == 200 and "Load test copy" in await response.text():
                        return
            except (aiohttp.ClientError, asyncio.TimeoutError):
                pass
            await asyncio.sleep(.1)
    raise RuntimeError("Measurement server did not start")


async def http_measure(pairs, report):
    records, errors, clients = [], [], []
    for pair in pairs:
        for actor in pair["actors"]:
            clients.append((actor, aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True),
                cookies={settings.SESSION_COOKIE_NAME: actor["cookie"]}, timeout=aiohttp.ClientTimeout(total=30))))
    try:
        async def request(index, actor, client, route, measured):
            start = time.perf_counter()
            try:
                async with client.get(BASE + route, allow_redirects=False) as response:
                    body = await response.read()
                    elapsed = (time.perf_counter() - start) * 1000
                    valid = response.status == 200 and b"</html>" in body and (f'lang="{actor["language"]}"'.encode() in body)
                    if not valid:
                        errors.append({"actor": index, "route": route, "status": response.status, "phase": "measure" if measured else "warmup"})
                    if measured:
                        records.append({"actor": index, "role": actor["role"], "language": actor["language"], "route": route,
                            "status": response.status, "ok": valid, "ms": round(elapsed, 3), "bytes": len(body)})
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                errors.append({"actor": index, "route": route, "error": type(exc).__name__})

        async def warmup(index, actor, client):
            for route in actor["routes"]:
                await request(index, actor, client, route, False)

        await asyncio.gather(*(warmup(i, actor, client) for i, (actor, client) in enumerate(clients)))
        start = time.perf_counter()

        async def actor_work(index, actor, client):
            for iteration in range(REQUESTS_PER_ACTOR):
                await request(index, actor, client, actor["routes"][iteration % len(actor["routes"])], True)

        await asyncio.gather(*(actor_work(i, actor, client) for i, (actor, client) in enumerate(clients)))
        duration = time.perf_counter() - start
        summary = distribution([row["ms"] for row in records if row["ok"]])
        routes = sorted({row["route"] for row in records})
        report["http"] = {"concurrent_actors": len(clients), "requests_per_actor": REQUESTS_PER_ACTOR, "warmup_requests": 6 * len(clients),
            "duration_seconds": round(duration, 3), "responses_per_second": round(len(records) / duration, 3), "summary": summary,
            "per_route": {route: distribution([row["ms"] for row in records if row["route"] == route and row["ok"]]) for route in routes},
            "errors": errors, "passed": meets_target(summary, len(clients) * REQUESTS_PER_ACTOR, 2000, errors), "records": records}
    finally:
        await asyncio.gather(*(client.close() for _, client in clients))


async def event(ws, expected_type):
    async with asyncio.timeout(30):
        while True:
            message = await ws.receive()
            if message.type == aiohttp.WSMsgType.TEXT:
                value = json.loads(message.data)
                if value.get("type") == "heartbeat":
                    continue
                if value.get("type") != expected_type:
                    raise ValueError("Unexpected board event: " + str(value.get("type")))
                return value
            if message.type == aiohttp.WSMsgType.PING:
                await ws.pong(message.data)
            else:
                raise ValueError("Unexpected WebSocket state: " + str(message.type))


async def ping_measure(ws, count=3):
    measurements = []
    for _ in range(count):
        payload = uuid.uuid4().bytes
        start = time.perf_counter()
        await ws.ping(payload)
        async with asyncio.timeout(10):
            while True:
                message = await ws.receive()
                if message.type == aiohttp.WSMsgType.PONG and message.data == payload:
                    measurements.append((time.perf_counter() - start) * 1000)
                    break
                if message.type == aiohttp.WSMsgType.TEXT and json.loads(message.data).get("type") == "heartbeat":
                    continue
                if message.type == aiohttp.WSMsgType.PING:
                    await ws.pong(message.data)
                    continue
                raise ValueError("Unexpected event during RTT calibration")
    return measurements


async def close_socket(ws):
    # Bound the whole close handshake, including intervening heartbeat frames.
    with contextlib.suppress(asyncio.TimeoutError, aiohttp.ClientError):
        async with asyncio.timeout(2):
            await ws.close()


async def board_measure(pairs, report):
    records, rtt, rtt_during, errors, connections = [], [], [], [], []
    report["board"] = {"rooms": len(pairs), "connections": 2 * len(pairs), "rounds_per_room": ROUNDS,
        "points_per_stroke": 64, "minimum_round_interval_seconds": 1, "proxy_delay_ms_per_direction_per_chunk": round(DELAY_SECONDS * 1000),
        "errors": errors, "records": records, "passed": False}
    async with DelayProxy():
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as client:
            async def connect(pair):
                sockets = []
                for actor in pair["actors"]:
                    ws = await client.ws_connect("http://127.0.0.1:8768/ws/classroom/" + pair["booking"] + "/board/", autoping=False,
                        origin=BASE, headers={"Cookie": settings.SESSION_COOKIE_NAME + "=" + actor["cookie"]})
                    connections.append(ws)
                    snapshot = await event(ws, "snapshot")
                    if snapshot["revision"] != 0 or snapshot["items"]:
                        raise ValueError("Expected a newly created board")
                    sockets.append(ws)
                return sockets

            try:
                rooms = await asyncio.gather(*(connect(pair) for pair in pairs))
                samples = await asyncio.gather(*(ping_measure(ws) for ws in connections))
                rtt = [value for sample in samples for value in sample]
                report["board"]["rtt_before"] = distribution(rtt)
                print("Board: 20 connections ready; calibrated p95 RTT %.1f ms" % report["board"]["rtt_before"]["p95_ms"], flush=True)
                workload_start = time.perf_counter()

                async def room_work(index, sockets):
                    expected_ids = []
                    for revision in range(1, ROUNDS + 1):
                        round_start = time.perf_counter()
                        op_id = str(uuid.uuid4())
                        expected_ids.append(op_id)
                        sender, peer = sockets if revision % 2 else list(reversed(sockets))
                        message = {"type": "apply", "opId": op_id, "baseRevision": revision - 1,
                            "payload": {"kind": "stroke", "color": "#2563eb", "width": 4,
                                "points": [[40 + point * 3, 60 + (point % 12) * 4] for point in range(64)]}}
                        start = time.perf_counter()
                        await sender.send_json(message)

                        async def delivery(ws):
                            change = await event(ws, "change")
                            elapsed = (time.perf_counter() - start) * 1000
                            if change["opId"] != op_id or change["revision"] != revision or change["change"]["item"]["id"] != op_id:
                                raise ValueError("Lost, reordered or cross-room operation")
                            return elapsed

                        ack_ms, peer_ms = await asyncio.gather(delivery(sender), delivery(peer))
                        records.append({"room": index, "revision": revision, "op_id": op_id, "ack_ms": round(ack_ms, 3), "peer_ms": round(peer_ms, 3)})
                        if revision % 10 == 0:
                            rtt_during.extend(await ping_measure(sender, count=1))
                            if index == 0:
                                print("Board: room 1 reached revision " + str(revision), flush=True)
                        await delay_at_least(max(0, 1 - (time.perf_counter() - round_start)))
                    for ws in sockets:
                        await ws.send_json({"type": "sync"})
                        snapshot = await event(ws, "snapshot")
                        if snapshot["revision"] != ROUNDS or [item["id"] for item in snapshot["items"]] != expected_ids:
                            raise ValueError("Final board snapshot mismatch")
                    # A new authenticated connection must recover the committed board.
                    actor = pairs[index]["actors"][1]
                    fresh = await client.ws_connect("http://127.0.0.1:8768/ws/classroom/" + pairs[index]["booking"] + "/board/", autoping=False,
                            origin=BASE, headers={"Cookie": settings.SESSION_COOKIE_NAME + "=" + actor["cookie"]})
                    try:
                        snapshot = await event(fresh, "snapshot")
                        if snapshot["revision"] != ROUNDS or [item["id"] for item in snapshot["items"]] != expected_ids:
                            raise ValueError("Reconnected board snapshot mismatch")
                    finally:
                        await close_socket(fresh)

                results = await asyncio.gather(*(room_work(index, sockets) for index, sockets in enumerate(rooms)), return_exceptions=True)
                for index, result in enumerate(results):
                    if isinstance(result, BaseException):
                        errors.append({"room": index, "error": type(result).__name__, "detail": str(result)})
                samples_after = await asyncio.gather(*(ping_measure(ws) for ws in connections))
                rtt_after = [value for sample in samples_after for value in sample]
                report["board"]["rtt_after"] = distribution(rtt_after)
                report["board"]["rtt_during"] = distribution(rtt_during)
                report["board"]["rtt"] = distribution(rtt + rtt_during + rtt_after)
                report["board"]["rtt_samples_ms"] = [round(value, 3) for value in rtt + rtt_during + rtt_after]
                summary = distribution([row["peer_ms"] for row in records])
                valid_rtt = rtt_within_budget(rtt + rtt_during + rtt_after)
                report["board"].update(summary=summary, rtt_condition_met=valid_rtt, final_snapshots_verified=not errors,
                    duration_seconds=round(time.perf_counter() - workload_start, 3), passed=valid_rtt and meets_target(summary, len(pairs) * ROUNDS, 500, errors))
            except Exception as exc:
                errors.append({"error": type(exc).__name__, "detail": str(exc)})
            finally:
                await asyncio.gather(*(close_socket(ws) for ws in connections), return_exceptions=True)


async def measure(pairs, report, process):
    await wait_for_server(process)
    print("HTTP: 20 authenticated actors, 600 measured responses after warmup", flush=True)
    await http_measure(pairs, report)
    print("HTTP p95: %.1f ms; errors: %s" % (report["http"]["summary"]["p95_ms"], len(report["http"]["errors"])), flush=True)
    await board_measure(pairs, report)


def save_report(folder, report):
    (folder / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    for name in ("http", "board"):
        rows = report.get(name, {}).get("records", [])
        if rows:
            with (folder / (name + ".csv")).open("w", encoding="utf-8", newline="") as output:
                writer = csv.DictWriter(output, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
    lines = ["# Локальное измерение производительности", "", "Начало (UTC): " + report["started_at_utc"],
        "", "Общий результат: " + ("цели выполнены" if report["passed"] else "цели не подтверждены"), "",
        "| Проверка | Измерений | p50, мс | p95, мс | Максимум, мс |", "| --- | ---: | ---: | ---: | ---: |"]
    for key, label in (("http", "Страницы: 20 пользователей"), ("board", "Доска: 10 комнат")):
        summary = report.get(key, {}).get("summary", {})
        lines.append("| " + label + " | " + " | ".join(str(summary.get(field, "—")) for field in ("count", "p50_ms", "p95_ms", "max_ms")) + " |")
    rtt = report.get("board", {}).get("rtt", {})
    lines.extend(["", "RTT: p95 " + str(rtt.get("p95_ms", "—")) + " мс; максимум " + str(rtt.get("max_ms", "—")) + " мс.",
        "", "Отдельная восстановленная база, один ASGI-процесс, Windows, DEBUG, генератор на том же компьютере.",
        "Видео, запись звука, реальные платежи, отрисовка браузера и сети Омана в измерения не входят.",
        "Полная методика и ограничения: docs/19-performance-explained.md. Данные: report.json, http.csv, board.csv."])
    (folder / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    profile = require_performance_copy()
    if len(sys.argv) != 2 or sys.argv[1] != profile["folder"].name:
        raise ValueError("The expected restoration run ID is required")
    available_ports()
    folder = ROOT / ".local/performance" / profile["folder"].name
    folder.mkdir(parents=True, exist_ok=False)
    report = {"started_at_utc": datetime.now(timezone.utc).isoformat(), "restoration_run": profile["folder"].name,
        "database": profile["database"], "source_database_untouched": True, "passed": False,
        "environment": {"python": platform.python_version(), "os": platform.system() + " " + platform.release(), "logical_cpus": os.cpu_count(),
            **{name: importlib.metadata.version(name) for name in ("Django", "daphne", "channels", "aiohttp", "psycopg")},
            "debug": settings.DEBUG, "asgi_processes": 1, "channel_layer": "InMemory", "generator_on_same_host": True},
        "scope": "HTTP HTML responses and board delivery; excludes browser render, login hashing, video, audio recording, external payments and real Oman networks"}
    process = None
    try:
        print("Preparing 10 independent teacher/student pairs in the new copy", flush=True)
        pairs = prepare_pairs()
        from django.db import connection
        from django.contrib.auth import get_user_model
        from scheduling.models import Booking
        with connection.cursor() as cursor:
            cursor.execute("SHOW server_version")
            report["environment"]["postgresql"] = cursor.fetchone()[0]
        report["dataset"] = {"users": get_user_model().objects.count(), "bookings": Booking.objects.count(), "synthetic_pairs_added": len(pairs)}
        connection.close()
        with (folder / "server.log").open("wb") as log:
            process = subprocess.Popen([sys.executable, "-u", "manage.py", "runserver", "127.0.0.1:8767", "--noreload"],
                cwd=ROOT, env=os.environ.copy(), stdout=log, stderr=subprocess.STDOUT)
            asyncio.run(measure(pairs, report, process))
        report["passed"] = report.get("http", {}).get("passed", False) and report.get("board", {}).get("passed", False)
    except Exception as exc:
        report["failure"] = {"error": type(exc).__name__, "detail": str(exc)}
    finally:
        if process and process.poll() is None:
            # Only the process tree spawned above; Windows venv launchers have a child.
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            else:
                process.terminate()
            process.wait(timeout=15)
        report["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        save_report(folder, report)
        print("Saved: " + str(folder / "report.json"), flush=True)
        print("Targets passed: " + str(report["passed"]), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
