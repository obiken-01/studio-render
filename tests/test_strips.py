import pytest
from PIL import Image

from app import strips
from app.models import FileMeta
from app.probe import probe_media
from app.strips import StripError, StripLayout, make_strip, plan_layout
from tests.media import make_photo, make_video


def _meta(path, kind):
    r = probe_media(path, kind)
    return FileMeta("f", kind, path, path.name, path.stat().st_size, r["duration_sec"],
                    r["width"], r["height"], r["fps"], r["rotation"], 0.0)


def test_plan_short_video():
    lay = plan_layout("video", 6.0, 1920, 1080)
    assert (lay.count, lay.interval, lay.tile_width, lay.tile_height) == (6, 1.0, 160, 90)


def test_plan_long_video_caps_at_120():
    lay = plan_layout("video", 600.0, 1920, 1080)
    assert lay.count == 120 and lay.interval == 5.0


def test_plan_portrait_and_photo():
    assert plan_layout("video", 3.0, 1080, 1920).tile_width == 50  # round(50.6)=51 -> even 50
    assert plan_layout("photo", None, 4000, 3000) == StripLayout(1, 0.0, 120, 90)


def test_plan_sub_second_video_has_one_tile():
    assert plan_layout("video", 0.4, 1920, 1080).count == 1


def test_headers():
    h = StripLayout(6, 1.0, 160, 90).headers()
    assert h == {"X-Strip-Count": "6", "X-Strip-Interval": "1", "X-Strip-Tile-Width": "160",
                 "X-Strip-Tile-Height": "90"}
    assert StripLayout(7, 1.23456, 50, 90).headers()["X-Strip-Interval"] == "1.235"


def test_make_strip_video(tmp_path):
    meta = _meta(make_video(tmp_path / "v.mp4", 1920, 1080, 6.0), "video")
    lay = make_strip(meta, tmp_path / "s.jpg")
    assert Image.open(tmp_path / "s.jpg").size == (lay.count * lay.tile_width, lay.tile_height)
    assert lay.count == 6 and lay.tile_width == 160


def test_make_strip_rotated_video_is_upright(tmp_path):
    meta = _meta(make_video(tmp_path / "r.mp4", 640, 360, 3.0, rotate=90), "video")
    lay = make_strip(meta, tmp_path / "s.jpg")
    assert lay.tile_width < lay.tile_height
    assert Image.open(tmp_path / "s.jpg").size == (lay.count * lay.tile_width, lay.tile_height)


def test_make_strip_reports_real_count(tmp_path, monkeypatch):
    meta = _meta(make_video(tmp_path / "v.mp4", 320, 180, 3.0), "video")
    monkeypatch.setattr(strips, "plan_layout",
                        lambda *a, **k: StripLayout(10, 1.0, 160, 90))
    lay = make_strip(meta, tmp_path / "s.jpg")
    w, _ = Image.open(tmp_path / "s.jpg").size
    assert lay.count == w // lay.tile_width < 10


def test_make_strip_photo(tmp_path):
    meta = _meta(make_photo(tmp_path / "p.jpg", 4000, 3000), "photo")
    lay = make_strip(meta, tmp_path / "s.jpg")
    assert lay == StripLayout(1, 0.0, 120, 90)
    assert Image.open(tmp_path / "s.jpg").size == (120, 90)


def test_make_strip_failure_raises_and_leaves_no_file(tmp_path):
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video")
    meta = FileMeta("f", "video", bad, "bad.mp4", 11, 3.0, 320, 180, 30.0, 0, 0.0)
    with pytest.raises(StripError):
        make_strip(meta, tmp_path / "s.jpg")
    assert not (tmp_path / "s.jpg").exists()


def _ffmpeg_calls(monkeypatch) -> list[list[str]]:
    calls = []
    real = strips.subprocess.run

    def spy(cmd, *a, **k):
        calls.append(cmd)
        return real(cmd, *a, **k)

    monkeypatch.setattr(strips.subprocess, "run", spy)
    return calls


def test_make_strip_keyframe_only_branch(tmp_path, monkeypatch):
    meta = _meta(make_video(tmp_path / "v.mp4", 320, 180, 6.0, gop=15), "video")
    monkeypatch.setattr(strips, "KEYFRAME_ONLY_FROM_SEC", 0)
    calls = _ffmpeg_calls(monkeypatch)
    planned = plan_layout("video", meta.duration_sec, meta.width, meta.height)
    lay = make_strip(meta, tmp_path / "s.jpg")
    assert len(calls) == 1 and "nokey" in calls[0]
    assert 1 <= lay.count <= planned.count
    assert Image.open(tmp_path / "s.jpg").size == (lay.count * lay.tile_width, lay.tile_height)


def test_keyframe_only_falls_back_to_full_decode(tmp_path, monkeypatch):
    # One keyframe only (the default x264 GOP is longer than the clip): keyframes alone
    # give the fps filter nothing to work with, so the clip is decoded in full.
    meta = _meta(make_video(tmp_path / "v.mp4", 320, 180, 4.0), "video")
    monkeypatch.setattr(strips, "KEYFRAME_ONLY_FROM_SEC", 0)
    calls = _ffmpeg_calls(monkeypatch)
    lay = make_strip(meta, tmp_path / "s.jpg")
    assert len(calls) == 2 and "nokey" in calls[0] and "nokey" not in calls[1]
    assert lay.count == 4
    assert Image.open(tmp_path / "s.jpg").size == (4 * lay.tile_width, lay.tile_height)


def test_ffmpeg_failure_logs_stderr(tmp_path, caplog):
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video")
    meta = FileMeta("f", "video", bad, "bad.mp4", 11, 3.0, 320, 180, 30.0, 0, 0.0)
    with caplog.at_level("WARNING", logger="app.strips"), pytest.raises(StripError):
        make_strip(meta, tmp_path / "s.jpg")
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert warnings and "Invalid data" in warnings[0].getMessage()
