from pathlib import Path

from PIL import Image

from app.editlist import EditList
from app.models import FileMeta
from app.render.logo import LOGO_PATH, logo_box, logo_size
from app.render.segments import photo_args, video_args


def _el(**extra):
    return EditList.model_validate({
        "version": 1,
        "project": {"aspect": "9:16", "width": 1080, "height": 1920, "fps": 30},
        "music": {"fileId": "m", "startSec": 0.0, "endSec": 1.0, "beats": []},
        "audioMode": "silent",
        "timeline": [
            {"type": "video", "slotStartSec": 0.0, "durationSec": 1.0,
             "source": {"fileId": "v", "inSec": 0.0, "outSec": 1.0}},
            {"type": "photo", "slotStartSec": 1.0, "durationSec": 1.0,
             "source": {"fileId": "p"}, "motion": {"kind": "zoom_in"}},
        ],
        **extra,
    })


def _meta():
    return FileMeta("v", "video", Path("/x/v.mp4"), "v.mp4", 1, 5.0, 1920, 1080, 30.0, 0, 0.0)


def test_logo_box_portrait():
    assert logo_box(1080, 1920, 512, 512) == (154, 154, 878, 1286)


def test_logo_box_landscape():
    assert logo_box(1920, 1080, 512, 512) == (154, 154, 1718, 878)


def test_logo_box_four_five_keeps_aspect():
    assert logo_box(1080, 1350, 512, 256) == (154, 77, 878, 1225)


def test_asset_is_trimmed_rgba():
    assert LOGO_PATH.is_file()
    with Image.open(LOGO_PATH) as im:
        assert im.mode == "RGBA"
        assert max(im.size) == 512
        assert im.getchannel("A").getbbox() == (0, 0, *im.size)
    assert logo_size() == Image.open(LOGO_PATH).size


def test_edit_list_logo_defaults_off():
    assert _el().logo is False
    assert _el(logo=True).logo is True


def test_video_args_without_logo_are_unchanged(tmp_path):
    seg = _el().timeline[0]
    args = video_args(seg, _meta(), 1080, 1920, tmp_path / "o.mp4")
    assert args == video_args(seg, _meta(), 1080, 1920, tmp_path / "o.mp4", logo=None)
    assert args.count("-i") == 1
    assert "-vf" in args and "-filter_complex" not in args


def test_video_args_with_logo(tmp_path):
    seg = _el().timeline[0]
    args = video_args(seg, _meta(), 1080, 1920, tmp_path / "o.mp4", logo=LOGO_PATH)
    assert args.count("-i") == 2 and str(LOGO_PATH) in args
    assert "-filter_complex" in args and "-vf" not in args
    graph = args[args.index("-filter_complex") + 1]
    assert graph.endswith("format=yuv420p[v]")
    assert args[args.index("-map") + 1] == "[v]"
    assert "-frames:v" in args


def test_photo_args_without_and_with_logo(tmp_path):
    seg = _el().timeline[1]
    plain = photo_args(seg, Path("/x/p.jpg"), 2000, 1500, 1080, 1920, tmp_path / "o.mp4")
    assert plain.count("-i") == 1 and "-filter_complex" not in plain
    args = photo_args(seg, Path("/x/p.jpg"), 2000, 1500, 1080, 1920, tmp_path / "o.mp4",
                      logo=LOGO_PATH)
    assert args.count("-i") == 2 and str(LOGO_PATH) in args
    # -loop 1 applies to the photo only, not to the logo input.
    assert args.index("-loop") < args.index("-i") < args.index(str(LOGO_PATH))
    assert args.count("-loop") == 1
    assert "-filter_complex" in args and "-frames:v" in args
