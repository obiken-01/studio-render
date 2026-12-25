"""Stage 1: argument lists that turn one timeline segment into a normalised mp4."""
from pathlib import Path

from app.editlist import FPS, XFADE_FRAMES, PhotoSegment, VideoSegment
from app.models import FileMeta
from app.render.crop import contain_pad, cover_crop
from app.render.ffmpeg import INPUT_PROTOCOLS
from app.render.logo import logo_filter

# A crossfade overlaps two segments by XFADE_FRAMES (defined with the validation rules), so
# the segment before it is rendered that many frames longer to keep the total length unchanged.
ZOOM_MAX = 1.15

_ENCODE = ["-c:v", "libx264", "-preset", "veryfast", "-g", str(FPS),
           "-video_track_timescale", "15360"]
_BEST = ["-crf", "18"]
# For `quality: "small"`, on whichever stage writes the final picture. The preset stays the same,
# because slower ones need about 200 MB more memory. The rate cap (10 Mbit/s, about 75 MB a
# minute) is there for busy footage; its buffer is short because it starts full in every shot.
SMALL = ["-crf", "23", "-maxrate", "10M", "-bufsize", "5M"]


# Shots keep the colour tags of their source. When the joined video is filtered (the outro),
# ffmpeg restarts the filters wherever those tags change, which loses frames and restarts the
# outro. So those renders give every shot the same tags, the ones the outro files have.
_SAME_COLOR = (",scale=out_color_matrix=bt709:out_range=tv,setparams=range=tv:colorspace=bt709"
               ":color_primaries=bt709:color_trc=bt709,format=yuv420p")


def base_frames(seg) -> int:
    return max(1, round(seg.durationSec * FPS))


def segment_frames(seg, tail: int = 0) -> int:
    """Frames rendered in stage 1 (includes the crossfade overlap, if any, and `tail` frames
    held for the outro)."""
    extra = XFADE_FRAMES if getattr(seg, "transitionOut", "cut") == "crossfade" else 0
    return base_frames(seg) + extra + tail


def _filters(stream: str | None, vf: str, logo: Path | None, out_w: int, out_h: int,
             hide_from: float | None = None) -> list[str]:
    """`-vf` for a plain shot; with a logo, a filter_complex that also reads `logo` as input 1.
    `stream` is the input stream to map (None: ffmpeg's default, the only video stream)."""
    if logo is None:
        return [*(["-map", stream] if stream else []), "-vf", vf]
    graph = f"[{stream or '0:v'}]{vf}[src];" + logo_filter(
        "src", 1, out_w, out_h, hide_from)
    return [*INPUT_PROTOCOLS, "-i", str(logo), "-filter_complex", graph, "-map", "[v]"]


def video_args(seg: VideoSegment, meta: FileMeta, out_w: int, out_h: int, out: Path,
               logo: Path | None = None, logo_until: float | None = None,
               same_color: bool = False, hold: bool = False, tail: int = 0,
               small: bool = False) -> list[str]:
    """`hold` makes the shot exactly as long as asked and in step with its own sound: a picture
    that starts late or ends early is filled with its first or last frame. `tail` freezes the
    shot's last frame for that many frames more."""
    if seg.fit == "bars":
        sw, sh, x, y = contain_pad(meta.width, meta.height, out_w, out_h)
        size = f"scale={sw}:{sh},pad={out_w}:{out_h}:{x}:{y}:black"
    else:
        sw, sh, x, y = cover_crop(meta.width, meta.height, out_w, out_h,
                                  seg.crop.focusX, seg.crop.focusY)
        size = f"scale={sw}:{sh},crop={out_w}:{out_h}:{x}:{y}"
    rate = f"fps={FPS}"
    if hold or tail:
        end = f",trim=end_frame={base_frames(seg)}" if tail else ""
        rate += f":start_time=0{end},tpad=stop=-1:stop_mode=clone"
    vf = f"{size},{rate},setsar=1,format=yuv420p"
    if same_color:
        vf += _SAME_COLOR
    # `0:V:0` is the first video stream that is not a cover picture: the one the probe measured.
    return [*INPUT_PROTOCOLS, "-ss", f"{seg.source.inSec:.6f}", "-i", str(meta.path),
            *_filters("0:V:0", vf, logo, out_w, out_h, logo_until), "-an",
            "-frames:v", str(segment_frames(seg, tail)), *_ENCODE,
            *(SMALL if small else _BEST), str(out)]


def _motion_exprs(kind: str, frames: int) -> tuple[str, str, str]:
    """zoompan z, x and y expressions. `on` is the output frame number."""
    den = max(frames - 1, 1)
    spare = f"(iw-iw/{ZOOM_MAX})"
    centre_y = "ih/2-(ih/zoom/2)"
    if kind == "zoom_in":
        return f"1+{ZOOM_MAX - 1:.2f}*on/{den}", "iw/2-(iw/zoom/2)", centre_y
    if kind == "zoom_out":
        return f"{ZOOM_MAX}-{ZOOM_MAX - 1:.2f}*on/{den}", "iw/2-(iw/zoom/2)", centre_y
    if kind == "pan_right":
        return f"{ZOOM_MAX}", f"{spare}*on/{den}", centre_y
    return f"{ZOOM_MAX}", f"{spare}*(1-on/{den})", centre_y  # pan_left


def photo_args(seg: PhotoSegment, image: Path, img_w: int, img_h: int,
               out_w: int, out_h: int, out: Path, logo: Path | None = None,
               logo_until: float | None = None, same_color: bool = False,
               tail: int = 0, small: bool = False) -> list[str]:
    """`image` is an upright (EXIF already applied) picture of size img_w x img_h."""
    frames = segment_frames(seg, tail)
    # Work at twice the output size so zoompan's whole-pixel steps do not show as jitter.
    sw, sh, x, y = cover_crop(img_w, img_h, out_w * 2, out_h * 2,
                              seg.crop.focusX, seg.crop.focusY)
    z, zx, zy = _motion_exprs(seg.motion.kind, frames)
    vf = (f"scale={sw}:{sh},crop={out_w * 2}:{out_h * 2}:{x}:{y},"
          f"zoompan=z='{z}':x='{zx}':y='{zy}':d={frames}:s={out_w}x{out_h}:fps={FPS},"
          f"setsar=1,format=yuv420p")
    if same_color:
        vf += _SAME_COLOR
    # -loop 1 sits before the photo's -i, so it loops the photo only, never the logo.
    return [*INPUT_PROTOCOLS, "-loop", "1", "-i", str(image),
            *_filters(None, vf, logo, out_w, out_h, logo_until), "-an",
            "-frames:v", str(frames), *_ENCODE,
            *(SMALL if small else _BEST), str(out)]
