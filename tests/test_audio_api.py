import numpy as np

from app.beats import compute_peaks
from tests.media import make_click_track, make_video


def _upload(client, auth, path, kind):
    data = path.read_bytes()
    up = client.post("/uploads", headers=auth,
                     json={"filename": path.name, "size": len(data), "kind": kind}).json()["data"]
    client.put(f"/uploads/{up['uploadId']}/chunks/0", headers=auth, content=data)
    client.post(f"/uploads/{up['uploadId']}/complete", headers=auth)
    return up["uploadId"], data


def test_compute_peaks_ramp():
    p = compute_peaks(np.linspace(0, 1, 40000, dtype=np.float32))
    assert len(p) == 400 and p[-1] == 1.0 and max(p) == 1.0
    assert all(a <= b for a, b in zip(p, p[1:], strict=False))
    assert all(round(v, 3) == v for v in p)


def test_compute_peaks_uses_absolute_values():
    p = compute_peaks(np.array([-1.0] * 4000 + [0.5] * 4000, dtype=np.float32))
    assert p[0] == 1.0 and p[-1] == 0.5


def test_compute_peaks_silence_is_all_zero():
    assert compute_peaks(np.zeros(5000, dtype=np.float32)) == [0.0] * 400


def test_compute_peaks_short_array_still_400():
    p = compute_peaks(np.array([0.2, -0.4, 0.1], dtype=np.float32))
    assert len(p) == 400 and max(p) == 1.0 and all(0 <= v <= 1 for v in p)
    assert len(compute_peaks(np.zeros(0, dtype=np.float32))) == 400


def test_analyze_returns_peaks(client, auth, tmp_path):
    song, _ = _upload(client, auth, make_click_track(tmp_path / "s.wav", dur=10), "audio")
    r = client.post("/projects/analyze", headers=auth, json={"musicFileId": song})
    assert r.status_code == 200
    d = r.json()["data"]
    assert {"beats", "tempo", "durationSec"} <= d.keys()
    assert len(d["peaks"]) == 400 and all(0 <= p <= 1 for p in d["peaks"])


def test_serves_the_song(client, auth, tmp_path):
    song, data = _upload(client, auth, make_click_track(tmp_path / "s.wav", dur=2), "audio")
    r = client.get(f"/files/{song}/audio", headers=auth)
    assert r.status_code == 200 and r.content == data
    assert r.headers["content-type"].startswith("audio/")
    assert r.headers["cache-control"] == "private, max-age=3600"


def test_audio_route_rejects_video_unknown_and_anonymous(client, auth, tmp_path):
    vid, _ = _upload(client, auth, make_video(tmp_path / "v.mp4", w=320, h=240, dur=1), "video")
    r = client.get(f"/files/{vid}/audio", headers=auth)
    assert r.status_code == 422 and r.json()["code"] == "wrong_file_kind"
    r = client.get("/files/up_missing/audio", headers=auth)
    assert r.status_code == 404 and r.json()["code"] == "unknown_file"
    r = client.get("/files/up_x/audio")
    assert r.status_code == 401
