"""Clips joined without a song: their own sound, bars instead of cropping, no music."""
import array
import subprocess

import pytest
from PIL import Image, ImageChops, ImageStat
from pydantic import ValidationError

from app.editlist import EditList, validate_for_render
from app.models import FileMeta
from app.probe import probe_media
from app.render.crop import contain_pad
from app.render.sound import sound_stream
from tests.media import ffprobe_json, make_video
from tests.test_render import el_dict, pseg, run, streams, vseg
from tests.test_render import files as base_files  # noqa: F401


def _tone(path, freq, dur=3.0, size="1080x1920", rate=44100, channels=1, extra=()):
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30",
         "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate={rate}", *extra,
         "-t", str(dur), "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-ac", str(channels), str(path)], check=True)
    return path


def _meta(name, path):
    r = probe_media(path, "video")
    return FileMeta(name, "video", path, path.name, path.stat().st_size, r["duration_sec"],
                    r["width"], r["height"], r["fps"], r["rotation"], 0.0)


@pytest.fixture(scope="module")
def files(tmp_path_factory, base_files):  # noqa: F811
    d = tmp_path_factory.mktemp("clips")
    late = d / "late.mp4"  # its sound starts one second after its picture
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(_tone(d / "src.mp4", 440)), "-itsoffset", "1",
         "-i", str(d / "src.mp4"), "-map", "0:v", "-map", "1:a", "-c", "copy", "-t", "3",
         str(late)], check=True)
    # A picture that stops a second before the sound does.
    short = d / "short.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-t", "2", "-i", str(d / "src.mp4"),
         "-i", str(d / "src.mp4"), "-map", "0:v", "-map", "1:a", "-c", "copy", str(short)],
        check=True)
    made = {
        "low": _tone(d / "low.mp4", 300),
        "high": _tone(d / "high.mp4", 3000, size="1920x1080", rate=48000, channels=2),
        "mute": make_video(d / "mute.mp4", 1080, 1920, 3.0),
        "late": late,
        "short": short,
    }
    return {**base_files, **{k: _meta(k, p) for k, p in made.items()}}


def _clips(timeline, mode="clips", aspect="9:16", **extra):
    d = el_dict(aspect, mode, timeline, 1.0)
    del d["music"]
    for seg in d["timeline"]:
        if seg["type"] == "video":
            seg["fit"] = "bars"
    return {**d, **extra}


def _samples(video, start, dur):
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(video), "-ss", str(start), "-t", str(dur),
         "-ac", "1", "-ar", "48000", "-f", "s16le", "-"], check=True, capture_output=True).stdout
    return array.array("h", raw)


def _pitch(video, start, dur=0.5):
    """Frequency from zero crossings; 0 for silence."""
    s = _samples(video, start, dur)
    if max(map(abs, s)) < 100:
        return 0
    return sum((a < 0) != (b < 0) for a, b in zip(s, s[1:], strict=False)) / 2 / (len(s) / 48000)


def test_music_mode_still_needs_a_song():
    with pytest.raises(ValidationError):
        EditList.model_validate(_clips([vseg(0, 3, 0, "low")], mode="music"))


@pytest.mark.parametrize("src,out,want", [
    ((1080, 1920), (1080, 1920), (1080, 1920, 0, 0)),
    ((1920, 1080), (1080, 1920), (1080, 608, 0, 656)),
    ((1080, 1920), (1920, 1080), (608, 1080, 656, 0)),
    ((4000, 10), (1080, 1920), (1080, 2, 0, 958)),
])
def test_contain_pad(src, out, want):
    assert contain_pad(*src, *out) == want


def test_sound_stream(files):
    assert sound_stream(files["low"].path) == 1
    assert sound_stream(files["mute"].path) is None


@pytest.mark.parametrize("outro", ["off", "footage", "card"])
def test_each_clip_keeps_its_own_sound(tmp_path, files, outro):
    d = _clips([vseg(0, 3, 0, "low"), vseg(3, 3, 0, "mute"), vseg(6, 3, 0, "high"),
                pseg(9, 1)], outro=outro)
    validate_for_render(EditList.model_validate(d), files)
    out = run(tmp_path, files, d)
    info = ffprobe_json(out)
    v, a = streams(info, "video")[0], streams(info, "audio")[0]
    assert int(v["nb_frames"]) == 300
    assert float(a["duration"]) == pytest.approx(10.0, abs=0.03)
    assert _pitch(out, 2.4) == pytest.approx(300, rel=0.05)
    assert _pitch(out, 3.1) == 0 and _pitch(out, 5.4) == 0
    assert _pitch(out, 6.1) == pytest.approx(3000, rel=0.05)
    assert _pitch(out, 9.3) == 0


def test_muted(tmp_path, files):
    info = ffprobe_json(run(tmp_path, files, _clips([vseg(0, 3, 0, "low")], mode="silent")))
    assert not streams(info, "audio")
    assert int(streams(info, "video")[0]["nb_frames"]) == 90


def test_sound_and_picture_stay_in_step(tmp_path, files):
    out = run(tmp_path, files, _clips([vseg(0, 3, 0, "late"), vseg(3, 3, 0, "low")]))
    assert _pitch(out, 0.3) == 0                                   # the late start is kept
    assert _pitch(out, 1.3) == pytest.approx(440, rel=0.05)
    assert _pitch(out, 3.1) == pytest.approx(300, rel=0.05)


def test_short_picture_is_held(tmp_path, files):
    assert files["short"].duration_sec == pytest.approx(2.0, abs=0.1)
    # A picture that ends a little early must not pull the next clip forward.
    files = {**files, "short": FileMeta(**{**files["short"].__dict__, "duration_sec": 3.0})}
    out = run(tmp_path, files, _clips([vseg(0, 3, 0, "short"), vseg(3, 3, 0, "low")]))
    assert int(streams(ffprobe_json(out), "video")[0]["nb_frames"]) == 180
    assert _pitch(out, 3.1) == pytest.approx(300, rel=0.05)


def test_bars_show_the_whole_picture(tmp_path, files):
    out = run(tmp_path, files, _clips([vseg(0, 3, 0, "high")]))
    png = tmp_path / "f.png"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(out), "-frames:v", "1", str(png)],
                   check=True)
    img = Image.open(png).convert("RGB")
    assert img.size == (1080, 1920)
    assert max(img.getpixel((540, 300))) < 8 and max(img.getpixel((540, 1600))) < 8
    assert max(img.getpixel((540, 960))) > 40


def _shot(video, sec, out):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(sec), "-i", str(video),
                    "-frames:v", "1", str(out)], check=True)
    return Image.open(out).convert("RGB")


def _apart(a, b):
    return max(ImageStat.Stat(ImageChops.difference(a, b)).mean)


@pytest.mark.parametrize("mode", ["clips", "silent"])
@pytest.mark.parametrize("outro", ["footage", "card"])
def test_outro_after_the_end(tmp_path, files, outro, mode):
    # Trimmed, so the frozen frame must be the last one used and not later footage or sound.
    d = _clips([vseg(0, 1, 0, "high"), vseg(1, 1, 0.5, "low")], mode=mode, logo=True)
    after = {**d, "outro": outro, "outroAt": "after"}
    validate_for_render(EditList.model_validate(after), files)  # shorter than the outro is fine
    for name in ("plain", "after"):
        (tmp_path / name).mkdir()
    plain, out = run(tmp_path / "plain", files, d), run(tmp_path / "after", files, after)
    info = ffprobe_json(out)
    assert int(streams(info, "video")[0]["nb_frames"]) == 60 + 180
    png = tmp_path / "x.png"
    end = _shot(plain, 1.95, png)
    assert _apart(end, _shot(out, 1.95, png)) < 3          # nothing is covered
    assert _apart(end, _shot(out, 7.9, png)) > 10          # the outro is there at the very end
    if mode == "silent":
        assert not streams(info, "audio")
        return
    assert float(streams(info, "audio")[0]["duration"]) == pytest.approx(8.0, abs=0.03)
    assert _pitch(out, 1.4) == pytest.approx(300, rel=0.05)
    assert _pitch(out, 2.1) == 0 and _pitch(out, 7.4) == 0


def test_logo_is_gone_while_the_outro_plays_after(tmp_path, files):
    shots = {}
    for logo in (True, False):
        folder = tmp_path / str(logo)
        folder.mkdir()
        out = run(folder, files, _clips([vseg(0, 1, 0, "low")], mode="silent", logo=logo,
                                        outro="footage", outroAt="after"))
        shots[logo] = [_shot(out, t, folder / "x.png").crop((878, 1094, 1032, 1248))
                       for t in (0.95, 1.01, 4)]
    apart = [_apart(a, b) for a, b in zip(shots[True], shots[False], strict=True)]
    assert apart[0] > 8 and apart[1] < 3 and apart[2] < 3


def test_outro_after_is_not_for_music():
    d = el_dict("9:16", "music", [vseg(0, 3, 0)], 3.0)
    with pytest.raises(ValidationError):
        EditList.model_validate({**d, "outro": "card", "outroAt": "after"})


def test_accepted_by_the_api(client, auth):
    r = client.post("/renders", json=_clips([vseg(0, 3, 0, "gone")]), headers=auth)
    assert (r.status_code, r.json()["code"]) == (422, "unknown_file")
    r = client.post("/renders", json=_clips([vseg(0, 3, 0, "gone")], mode="music"), headers=auth)
    assert (r.status_code, r.json()["code"]) == (422, "invalid_request")
