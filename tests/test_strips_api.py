import io
import os
import threading
import time

import pytest
from PIL import Image

from app import strip_worker as strip_worker_mod
from app.errors import ApiError
from app.strips import StripError, StripLayout
from tests.media import make_photo, make_silence, make_video

ORIGIN = "https://tools.ralphalcaide.com"
STRIP_HEADERS = ("X-Strip-Count", "X-Strip-Interval", "X-Strip-Tile-Width",
                 "X-Strip-Tile-Height")


def _upload(client, auth, path, kind) -> str:
    data = path.read_bytes()
    up = client.post("/uploads", headers=auth,
                     json={"filename": path.name, "size": len(data), "kind": kind}
                     ).json()["data"]
    client.put(f"/uploads/{up['uploadId']}/chunks/0", headers=auth, content=data)
    r = client.post(f"/uploads/{up['uploadId']}/complete", headers=auth)
    assert r.status_code == 200
    return up["uploadId"]


def _video(client, auth, tmp_path, dur=6.0) -> str:
    return _upload(client, auth, make_video(tmp_path / "v.mp4", 320, 180, dur), "video")


class BlockedMaker:
    """Stands in for make_strip: blocks until released, then writes a tiny sprite."""

    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = 0

    def __call__(self, meta, dest):
        self.calls += 1
        self.started.set()
        self.release.wait(timeout=10)
        Image.new("RGB", (160, 90)).save(dest, format="JPEG")
        return StripLayout(1, 1.0, 160, 90)


def test_strip_after_complete(client, auth, tmp_path):
    fid = _video(client, auth, tmp_path)
    r = client.get(f"/files/{fid}/strip", headers=auth)
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"
    assert r.headers["X-Strip-Count"] == "6"
    assert r.headers["X-Strip-Interval"] == "1"
    assert r.headers["X-Strip-Tile-Width"] == "160"
    assert r.headers["X-Strip-Tile-Height"] == "90"
    assert r.headers["Cache-Control"] == "private, max-age=3600"
    img = Image.open(io.BytesIO(r.content))
    assert img.size == (6 * 160, 90)


def test_strip_photo(client, auth, tmp_path):
    fid = _upload(client, auth, make_photo(tmp_path / "p.jpg", 400, 300), "photo")
    r = client.get(f"/files/{fid}/strip", headers=auth)
    assert r.status_code == 200
    assert r.headers["X-Strip-Count"] == "1"
    assert r.headers["X-Strip-Tile-Width"] == "120"


def test_strip_audio_is_wrong_kind(client, auth, tmp_path, strip_worker):
    fid = _upload(client, auth, make_silence(tmp_path / "s.wav", 2.0), "audio")
    r = client.get(f"/files/{fid}/strip", headers=auth)
    assert r.status_code == 422
    assert r.json()["code"] == "wrong_file_kind"
    assert not list(strip_worker.store.strips_dir.iterdir())


def test_strip_unknown_file(client, auth):
    r = client.get("/files/up_missing/strip", headers=auth)
    assert r.status_code == 404
    assert r.json()["code"] == "unknown_file"


def test_strip_requires_auth(client):
    r = client.get("/files/up_x/strip")
    assert r.status_code == 401
    assert r.json()["code"] == "unauthorized"


def test_cors_exposes_strip_headers(client, auth):
    r = client.get("/files/up_missing/strip", headers={**auth, "Origin": ORIGIN})
    exposed = {h.strip().lower()
               for h in r.headers["access-control-expose-headers"].split(",")}
    assert {h.lower() for h in STRIP_HEADERS} <= exposed


def test_strip_survives_restart_without_remaking(client, auth, tmp_path, store, monkeypatch):
    fid = _video(client, auth, tmp_path, dur=2.0)
    assert client.get(f"/files/{fid}/strip", headers=auth).status_code == 200
    fresh = strip_worker_mod.StripWorker(store)  # a new process: nothing in memory

    def boom(*_):
        raise AssertionError("must not remake")

    monkeypatch.setattr(strip_worker_mod, "make_strip", boom)
    path, layout = fresh.get(fid, timeout=0.1)
    assert path == store.strip_path(fid) and layout.count == 2


def test_delete_file_removes_strip(client, auth, tmp_path, store):
    fid = _video(client, auth, tmp_path, dur=2.0)
    assert client.get(f"/files/{fid}/strip", headers=auth).status_code == 200
    assert store.strip_path(fid).exists()
    assert client.delete(f"/files/{fid}", headers=auth).status_code == 200
    assert not list(store.strips_dir.iterdir())


def test_clear_removes_strips(client, auth, tmp_path, store):
    fid = _video(client, auth, tmp_path, dur=2.0)
    assert client.get(f"/files/{fid}/strip", headers=auth).status_code == 200
    assert client.delete("/projects/current", headers=auth).status_code == 200
    assert not list(store.strips_dir.iterdir())


def test_sweep_removes_old_strips(client, auth, tmp_path, store):
    fid = _video(client, auth, tmp_path, dur=2.0)
    assert client.get(f"/files/{fid}/strip", headers=auth).status_code == 200
    now = time.time()
    old_orphan = store.strips_dir / "up_gone.jpg"
    young_orphan = store.strips_dir / "up_young.jpg"
    old_orphan.write_bytes(b"x")
    young_orphan.write_bytes(b"x")
    os.utime(old_orphan, (now - 25 * 3600, now - 25 * 3600))
    store.sweep(now)
    assert not old_orphan.exists() and young_orphan.exists()
    assert store.strip_path(fid).exists()  # its file is still young
    store.sweep(now + 24 * 3600 + 1)
    assert not store.strip_path(fid).exists()
    assert not (store.strips_dir / f"{fid}.json").exists()


def test_delete_during_make_leaves_no_strip(client, auth, tmp_path, store, strip_worker,
                                            monkeypatch):
    maker = BlockedMaker()
    monkeypatch.setattr(strip_worker_mod, "make_strip", maker)
    fid = _video(client, auth, tmp_path, dur=1.0)
    assert maker.started.wait(timeout=10)
    assert client.delete(f"/files/{fid}", headers=auth).status_code == 200
    maker.release.set()
    assert strip_worker.wait_idle(timeout=10)
    assert not list(store.strips_dir.iterdir())
    with pytest.raises(ApiError) as e:
        strip_worker.get(fid)
    assert e.value.status == 404 and e.value.code == "unknown_file"


def test_get_times_out_as_busy(client, auth, tmp_path, strip_worker, monkeypatch):
    maker = BlockedMaker()
    monkeypatch.setattr(strip_worker_mod, "make_strip", maker)
    fid = _video(client, auth, tmp_path, dur=1.0)
    assert maker.started.wait(timeout=10)
    try:
        with pytest.raises(ApiError) as e:
            strip_worker.get(fid, timeout=0.1)
        assert e.value.status == 503 and e.value.code == "strip_busy"
        assert e.value.message == "The pictures for this clip are still being made. Try again."
    finally:
        maker.release.set()
    path, layout = strip_worker.get(fid, timeout=10)
    assert path.exists() and layout.count == 1


def test_get_moves_file_to_front(client, auth, tmp_path, strip_worker, monkeypatch):
    maker = BlockedMaker()
    order = []

    def recording(meta, dest):
        order.append(meta.file_id)
        return maker(meta, dest)

    monkeypatch.setattr(strip_worker_mod, "make_strip", recording)
    first = _upload(client, auth, make_photo(tmp_path / "a.jpg", 40, 30), "photo")
    assert maker.started.wait(timeout=10)
    second = _upload(client, auth, make_photo(tmp_path / "b.jpg", 40, 30), "photo")
    third = _upload(client, auth, make_photo(tmp_path / "c.jpg", 40, 30), "photo")
    with pytest.raises(ApiError):
        strip_worker.get(third, timeout=0.05)  # still busy, but now first in line
    maker.release.set()
    assert strip_worker.wait_idle(timeout=10)
    assert order == [first, third, second]


def test_make_failure_is_strip_failed(client, auth, tmp_path, strip_worker, monkeypatch):
    calls = []

    def failing(meta, dest):
        calls.append(meta.file_id)
        raise StripError("nope")

    monkeypatch.setattr(strip_worker_mod, "make_strip", failing)
    fid = _video(client, auth, tmp_path, dur=1.0)
    assert strip_worker.wait_idle(timeout=10)
    assert len(calls) == 1
    strip_worker.enqueue(fid)  # a remembered failure is not queued again
    assert strip_worker.wait_idle(timeout=10) and len(calls) == 1

    r = client.get(f"/files/{fid}/strip", headers=auth)  # a later get retries once
    assert r.status_code == 500
    assert r.json()["code"] == "strip_failed"
    assert r.json()["message"] == "Pictures could not be made for this clip."
    assert len(calls) == 2
    r = client.get(f"/files/{fid}/strip", headers=auth)  # then it stays failed
    assert r.status_code == 500 and r.json()["code"] == "strip_failed"
    assert len(calls) == 2


def test_complete_does_not_wait_for_strip(client, auth, tmp_path, monkeypatch):
    maker = BlockedMaker()
    monkeypatch.setattr(strip_worker_mod, "make_strip", maker)
    data = make_video(tmp_path / "v.mp4", 320, 180, 1.0).read_bytes()
    up = client.post("/uploads", headers=auth,
                     json={"filename": "v.mp4", "size": len(data), "kind": "video"}
                     ).json()["data"]
    client.put(f"/uploads/{up['uploadId']}/chunks/0", headers=auth, content=data)
    try:
        t0 = time.monotonic()
        r = client.post(f"/uploads/{up['uploadId']}/complete", headers=auth)
        elapsed = time.monotonic() - t0
        assert r.status_code == 200 and r.json()["data"]["fileId"] == up["uploadId"]
        assert elapsed < 5
        assert maker.started.wait(timeout=10) and not maker.release.is_set()
    finally:
        maker.release.set()
