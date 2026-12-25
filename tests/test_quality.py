import subprocess

import pytest

from app.editlist import EditList
from app.render import assemble as assemble_mod
from app.render import pipeline as pipeline_mod
from tests.media import ffprobe_json
from tests.test_render import el_dict, files, pseg, run, streams, vseg  # noqa: F401


def _el(transition="cut", length=3.0, **extra):
    timeline = [vseg(0.0, length, 0.0, transition=transition), pseg(length, 3.0)]
    return {**el_dict("9:16", "silent", timeline, length + 3.0), **extra}


def _crfs(monkeypatch, tmp_path, files, d):  # noqa: F811
    """The -crf of every encode, shots first; None where the picture is copied."""
    seen = []
    for mod in (pipeline_mod, assemble_mod):
        real = mod.run_ffmpeg

        def spy(args, *a, _real=real):
            seen.append(args[args.index("-crf") + 1] if "-crf" in args else None)
            return _real(args, *a)

        monkeypatch.setattr(mod, "run_ffmpeg", spy)
    run(tmp_path, files, d)
    return seen


def test_default_is_best():
    assert EditList.model_validate(_el()).quality == "best"


@pytest.mark.parametrize("extra,best,small", [
    ({}, ["18", "18", None], ["23", "23", None]),
    ({"transition": "crossfade"}, ["18", "18", "20"], ["18", "18", "23"]),
    ({"outro": "card"}, ["18", "18", "20"], ["18", "18", "23"]),
])
def test_only_the_last_encode_is_made_small(monkeypatch, tmp_path, files, extra,  # noqa: F811
                                            best, small):
    for quality, expected in (("best", best), ("small", small)):
        (tmp_path / quality).mkdir()
        with monkeypatch.context() as m:
            assert _crfs(m, tmp_path / quality, files, _el(**extra, quality=quality)) == expected


def test_small_file_is_smaller_and_as_long(tmp_path, files):  # noqa: F811
    noisy = tmp_path / "noisy.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(files["video"].path), "-vf",
                    "noise=alls=30:allf=t", "-t", "3", "-c:v", "libx264", "-preset", "ultrafast",
                    "-crf", "10", str(noisy)], check=True)
    media = {**files, "video": type(files["video"])(**{**vars(files["video"]), "path": noisy})}
    sizes = {}
    for quality in ("best", "small"):
        (tmp_path / quality).mkdir()
        out = run(tmp_path / quality, media,
                  {**el_dict("9:16", "silent", [vseg(0.0, 2.5, 0.0)], 2.5), "quality": quality})
        assert int(streams(ffprobe_json(out), "video")[0]["nb_frames"]) == 75
        sizes[quality] = out.stat().st_size
    assert sizes["small"] < sizes["best"] / 2
    assert sizes["small"] * 8 / 2.5 < 13_000_000  # the cap, and one full buffer
