"""The @lakbayOksi outro: over the last six seconds of the video, or after it has ended."""
from pathlib import Path

from app.editlist import FPS, OUTRO_FRAMES, EditList
from app.render.ffmpeg import INPUT_PROTOCOLS

OUTRO_DIR = Path(__file__).resolve().parent.parent / "assets" / "outro"
CARD_FADE_SEC = 0.5


def outro_path(mode: str, aspect: str) -> Path:
    ext = "webm" if mode == "footage" else "mp4"
    return OUTRO_DIR / f"{mode}-{aspect.replace(':', 'x')}.{ext}"


def outro_start_frame(el: EditList) -> int | None:
    """The output frame the outro starts on, or None when it is off."""
    if el.outro == "off":
        return None
    video = sum(round(s.durationSec * FPS) or 1 for s in el.timeline)
    return video + tail_frames(el) - OUTRO_FRAMES


def tail_frames(el: EditList) -> int:
    """Frames the last shot is held for, so an outro that plays after the video has a picture."""
    return OUTRO_FRAMES if el.outro != "off" and el.outroAt == "after" else 0


def outro_input(el: EditList) -> list[str]:
    # ffmpeg's built-in vp9 decoder drops the alpha channel, so libvpx must be named.
    decoder = ["-c:v", "libvpx-vp9"] if el.outro == "footage" else []
    return [*INPUT_PROTOCOLS, *decoder, "-i", str(outro_path(el.outro, el.project.aspect))]


def outro_filter(el: EditList, src: str, outro_input_index: int) -> str:
    """Draws the outro over the stream labelled `src` and ends in `[v]`.

    The outro is timed by frame number. Its own timestamps are whole milliseconds in the webm
    files, and shifting them by seconds can lose the outro on the last frame of the video."""
    start = outro_start_frame(el)
    fade = "" if el.outro == "footage" else (
        f"format=yuva420p,fade=t=in:st=0:d={CARD_FADE_SEC}:alpha=1,")
    return (f"[{outro_input_index}:v]{fade}settb=1/{FPS},setpts=N+{start}[outro];"
            f"[{src}][outro]overlay=0:0:eof_action=pass,format=yuv420p[v]")
