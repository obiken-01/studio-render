import subprocess

import pytest
from PIL import Image, ImageChops, ImageStat

from app.editlist import ASPECTS, FPS, OUTRO_FRAMES, EditList, validate_for_render
from app.errors import ApiError
from app.render.outro import outro_filter, outro_input, outro_path, outro_start_frame
from tests.media import ffprobe_json
from tests.test_render import el_dict, files, pseg, run, streams, vseg  # noqa: F401


def _timeline(transition="cut"):
    # The outro starts at 2.0 s, in the middle of the first shot.
    return [vseg(0.0, 3.0, 0.0, transition=transition), pseg(3.0, 2.0), vseg(5.0, 3.0, 1.0)]


def _el(aspect="9:16", mode="silent", transition="cut", **extra):
    return {**el_dict(aspect, mode, _timeline(transition), 8.0), **extra}


def _frame(video, n, out):
    # By time, not by `n`: ffmpeg restarts the filter, and its count, when colour tags change.
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-vf",
                    f"select=gte(t\\,{(n - 0.5) / FPS:.6f})", "-frames:v", "1", str(out)],
                   check=True)
    return Image.open(out).convert("RGB")


def _diff(a, b, box=None):
    if box:
        a, b = a.crop(box), b.crop(box)
    return max(ImageStat.Stat(ImageChops.difference(a, b)).mean)


def test_defaults_off():
    d = _el()
    assert EditList.model_validate(d).outro == "off"
    assert outro_start_frame(EditList.model_validate(d)) is None


@pytest.mark.parametrize("mode", ["footage", "card"])
@pytest.mark.parametrize("aspect", list(ASPECTS))
def test_assets_match_the_output(mode, aspect):
    v = streams(ffprobe_json(outro_path(mode, aspect)), "video")[0]
    assert (v["width"], v["height"]) == ASPECTS[aspect]
    assert v["r_frame_rate"] == "30/1"
    if mode == "footage":
        assert v["tags"].get("alpha_mode", v["tags"].get("ALPHA_MODE")) == "1"


def test_too_short_is_refused(files):  # noqa: F811
    d = {**el_dict("9:16", "silent", [vseg(0.0, 5.0, 0.0)], 5.0), "outro": "card"}
    with pytest.raises(ApiError) as e:
        validate_for_render(EditList.model_validate(d), files)
    assert e.value.code == "outro_too_long"
    validate_for_render(EditList.model_validate({**d, "outro": "off"}), files)


@pytest.mark.parametrize("transition", ["cut", "crossfade"])
@pytest.mark.parametrize("mode", ["footage", "card"])
def test_length_and_music_are_unchanged(tmp_path, files, mode, transition):  # noqa: F811
    info = ffprobe_json(run(tmp_path, files, _el("4:5", "music", transition, outro=mode)))
    v = streams(info, "video")[0]
    assert int(v["nb_frames"]) == 240 and v["pix_fmt"] == "yuv420p"
    assert float(streams(info, "audio")[0]["duration"]) == pytest.approx(8.0, abs=0.1)


def test_outro_covers_only_the_last_six_seconds(tmp_path, files):  # noqa: F811
    for name in ("plain", "footage", "card"):
        (tmp_path / name).mkdir()
    plain = run(tmp_path / "plain", files, _el())
    foot = run(tmp_path / "footage", files, _el(outro="footage"))
    card = run(tmp_path / "card", files, _el(outro="card"))
    start = 240 - OUTRO_FRAMES
    f = {(k, n): _frame(p, n, tmp_path / f"{k}{n}.png")
         for k, p in (("plain", plain), ("foot", foot), ("card", card))
         for n in (start - 1, 239)}
    corner = (0, 1700, 200, 1900)  # clear of the logo and the handle in 9:16
    assert _diff(f["plain", start - 1], f["foot", start - 1]) < 3
    assert _diff(f["plain", start - 1], f["card", start - 1]) < 3
    # Footage shows through dimmed, so it differs from both the plain shot and the card.
    assert _diff(f["plain", 239], f["foot", 239], corner) > 10
    assert _diff(f["card", 239], f["foot", 239], corner) > 10


def test_corner_logo_stops_when_the_outro_starts(tmp_path, files):  # noqa: F811
    for name in ("with", "without"):
        (tmp_path / name).mkdir()
    a = run(tmp_path / "with", files, _el(logo=True, outro="footage"))
    b = run(tmp_path / "without", files, _el(logo=False, outro="footage"))
    box = (878, 1094, 1032, 1248)
    for n, shown in ((59, True), (60, False), (89, False), (120, False), (239, False)):
        d = _diff(_frame(a, n, tmp_path / "a.png"), _frame(b, n, tmp_path / "b.png"), box)
        assert (d > 8) == shown, (n, d)


def _hashes(el, frames):
    """One hash per frame of the outro drawn over a plain grey video."""
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
         "color=gray:s=1080x1350:r=30,format=yuv420p,settb=1/15360", *outro_input(el),
         "-filter_complex", outro_filter(el, "0:v", 1), "-map", "[v]",
         "-frames:v", str(frames), "-f", "framemd5", "-"],
        check=True, capture_output=True, text=True).stdout
    return [ln.split(",")[-1].strip() for ln in out.splitlines() if not ln.startswith("#")]


@pytest.mark.parametrize("mode", ["footage", "card"])
def test_outro_is_frame_exact_from_any_start(mode):
    """Cuts sit on beats, so the outro can start on any frame, not only on whole seconds."""
    tails = []
    for start in (0, 1, 2):
        sec = (start + OUTRO_FRAMES) / FPS
        el = EditList.model_validate(
            {**el_dict("4:5", "silent", [vseg(0.0, sec, 0.0)], sec), "outro": mode})
        hashes = _hashes(el, start + OUTRO_FRAMES)
        assert len(set(hashes[:start])) <= 1
        tails.append(hashes[start:])
        assert hashes[-1] != hashes[0]  # still drawn on the very last frame
    assert len(tails[0]) == OUTRO_FRAMES
    assert tails[0] == tails[1] == tails[2]
