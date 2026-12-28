import asyncio
import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "testbed"))
import server  # noqa: E402

from midpd import engine  # noqa: E402
from midpd.api import create_app  # noqa: E402
from midpd.planner import plan  # noqa: E402
from midpd.scheduler import Settings  # noqa: E402
from midpd.store import Store  # noqa: E402

DATA = os.urandom(6 << 20)
SHA = hashlib.sha256(DATA).hexdigest()
FAST = dict(min_segment=128 * 1024, min_steal=64 * 1024, interval=0.1, steal_min_seconds=0.2, save_every=0.2)


@pytest.fixture
def web(tmp_path):
    root = tmp_path / "www"
    root.mkdir()
    (root / "f.bin").write_bytes(DATA)
    limits = tmp_path / "limits.json"
    limits.write_text("{}")
    httpd = server.serve(root, "127.0.0.1", 0, limits)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}/f.bin", limits, root
    httpd.shutdown()
    httpd.server_close()


def job(tmp_path, url, sha=SHA, **settings):
    store = Store(tmp_path / "db.sqlite")
    did = store.create(url, tmp_path / "out.bin", ["default"], sha)
    return store, did, engine.Download(store, did, Settings(**{**FAST, **settings}))


def test_plan_covers_file_without_overlap():
    for size in (1, 999, 1 << 20, 10_000_001):
        segs = plan(size, 8, 4, 1 << 16)
        assert segs[0].start == 0 and segs[-1].end == size - 1
        assert all(a.end + 1 == b.start for a, b in zip(segs, segs[1:]))


def test_parallel_download(tmp_path, web):
    _, _, download = job(tmp_path, web[0])
    row = asyncio.run(download.run())
    assert row["status"] == "completed", row["error"]
    assert (tmp_path / "out.bin").read_bytes() == DATA


def test_fallback_without_ranges(tmp_path, web):
    url, limits, _ = web
    limits.write_text(json.dumps({"ranges": False}))
    row = asyncio.run(job(tmp_path, url)[2].run())
    assert row["status"] == "completed", row["error"]
    assert (tmp_path / "out.bin").read_bytes() == DATA


def test_work_stealing_happens(tmp_path, web):
    url, limits, _ = web
    limits.write_text(json.dumps({"per_connection_mbit": 16}))
    _, _, download = job(tmp_path, url, segments_per_worker=1, workers_per_interface=3)
    # Slow one segment down by giving the planner very uneven pieces.
    real = engine.plan
    def uneven(size, *a):
        from midpd.planner import Segment
        cuts = [0, size - 200_000, size - 100_000, size]
        return [Segment(x, y - 1, x) for x, y in zip(cuts, cuts[1:])]
    engine.plan = uneven
    try:
        row = asyncio.run(download.run())
    finally:
        engine.plan = real
    assert row["status"] == "completed", row["error"]
    assert download.last_event["steals"] > 0
    assert (tmp_path / "out.bin").read_bytes() == DATA


def test_pause_then_resume(tmp_path, web):
    url, limits, _ = web
    limits.write_text(json.dumps({"127.0.0": {"mbit": 40}}))
    store, did, download = job(tmp_path, url)

    async def interrupted():
        task = asyncio.create_task(download.run())
        await asyncio.sleep(0.6)
        task.cancel()
        await asyncio.wait([task])

    asyncio.run(interrupted())
    assert store.get(did)["status"] == "paused"
    saved = sum(s.pos - s.start for s in store.segments(did))
    assert 0 < saved < len(DATA)
    limits.write_text("{}")
    again = engine.Download(store, did, Settings(**FAST))
    row = asyncio.run(again.run())
    assert row["status"] == "completed", row["error"]
    assert again.last_event["interfaces"]["default"]["bytes"] == len(DATA) - saved
    assert (tmp_path / "out.bin").read_bytes() == DATA


def test_damaged_block_is_repaired(tmp_path, web):
    url = web[0]
    store, did, download = job(tmp_path, url)
    real = engine.verifier.sha256_file
    calls = []
    def damage_first(path):
        if not calls:
            with open(path, "r+b") as f:
                f.seek(1234)
                f.write(b"damaged!")
        calls.append(1)
        return real(path)
    engine.verifier.sha256_file = damage_first
    try:
        row = asyncio.run(download.run())
    finally:
        engine.verifier.sha256_file = real
    assert row["status"] == "completed", row["error"]
    assert (tmp_path / "out.bin").read_bytes() == DATA


def test_wrong_checksum_fails(tmp_path, web):
    row = asyncio.run(job(tmp_path, web[0], sha="0" * 64)[2].run())
    assert row["status"] == "failed" and "checksum" in row["error"]
    assert not (tmp_path / "out.bin").exists()


def test_file_changed_midway(tmp_path, web):
    url, limits, root = web
    limits.write_text(json.dumps({"127.0.0": {"mbit": 30}}))
    _, _, download = job(tmp_path, url, sha=None)

    async def change():
        task = asyncio.create_task(download.run())
        await asyncio.sleep(0.5)
        (root / "f.bin").write_bytes(os.urandom(len(DATA)))
        return await task

    row = asyncio.run(change())
    assert row["status"] == "failed" and "changed" in row["error"]


def test_api_end_to_end(tmp_path, web):
    app = create_app(tmp_path / "api.db", tmp_path / "dl")
    with TestClient(app) as client:
        assert "MIDPD" in client.get("/").text
        evil = {"origin": "https://evil.example"}
        assert client.post("/downloads", json={"url": web[0]}, headers=evil).status_code == 403
        assert client.post("/downloads", json={"url": web[0], "filename": "../x"}).status_code == 422
        r = client.post("/downloads", json={"url": web[0], "sha256": SHA})
        assert r.status_code == 201, r.text
        did = r.json()["id"]
        with client.websocket_connect(f"/ws/downloads/{did}") as ws:
            event = ws.receive_json()
            while event["status"] == "running":
                event = ws.receive_json()
        assert event["status"] == "completed", event
        assert client.get(f"/downloads/{did}").json()["status"] == "completed"
        assert len(client.get("/downloads").json()) == 1
        assert client.delete(f"/downloads/{did}").status_code == 204
        assert client.get(f"/downloads/{did}").status_code == 404


def test_socket_is_bound_before_connect(tmp_path, web):
    """Regression test: binding after connect silently breaks the second link."""
    import socket as s
    from midpd.interfaces import make_client
    seen = []
    real = s.socket.setsockopt

    def spy(sock, level, name, *value):
        if name == s.SO_BINDTODEVICE:
            try:
                sock.getpeername()
                seen.append("connected")
            except OSError:
                seen.append("not connected")
            return None
        return real(sock, level, name, *value)

    async def fetch():
        async with make_client("lo") as client:
            return (await client.get(web[0])).content

    s.socket.setsockopt = spy
    try:
        assert asyncio.run(fetch()) == DATA
    finally:
        s.socket.setsockopt = real
    assert seen == ["not connected"]
