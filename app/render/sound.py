"""The clips' own sound: one wav per shot, exactly as long as the shot."""
import json
import logging
import subprocess
from pathlib import Path

from app.editlist import FPS
from app.models import FileMeta
from app.render.ffmpeg import INPUT_PROTOCOLS, RenderError
from app.render.segments import base_frames

logger = logging.getLogger(__name__)

RATE = 48000  # a whole number of samples per video frame, so joined shots never drift


def sound_stream(path: Path) -> int | None:
    """Index of the first audio stream ffmpeg can read, or None for a clip without sound.

    Phones can add a second track in a format ffmpeg does not know (spatial audio)."""
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", *INPUT_PROTOCOLS, "-select_streams", "a",
             "-show_entries", "stream=index,codec_name", "-print_format", "json", str(path)],
            capture_output=True, text=True, timeout=60, check=True)
        streams = json.loads(proc.stdout).get("streams", [])
    except (OSError, subprocess.SubprocessError, ValueError):
        logger.exception("could not read the sound of a clip")
        raise RenderError("The sound of a clip could not be read.") from None
    return next((s["index"] for s in streams
                 if s.get("codec_name") not in (None, "none", "unknown")), None)


def sound_args(seg, meta: FileMeta, stream: int | None, out: Path, tail: int = 0) -> list[str]:
    """Silence when `stream` is None. Sound that starts late or ends early is filled up, and
    `tail` frames of silence follow it."""
    if stream is None:
        source = ["-f", "lavfi", "-i", f"anullsrc=r={RATE}:cl=stereo", "-map", "0:a"]
    else:
        source = [*INPUT_PROTOCOLS, "-ss", f"{seg.source.inSec:.6f}", "-i", str(meta.path),
                  "-map", f"0:{stream}"]
    per_frame = RATE // FPS
    samples = base_frames(seg) * per_frame
    af = (f"aresample={RATE}:async=1:first_pts=0,"
          f"aformat=sample_fmts=s16:channel_layouts=stereo,"
          f"atrim=end_sample={samples},apad,atrim=end_sample={samples + tail * per_frame}")
    return [*source, "-vn", "-af", af, "-c:a", "pcm_s16le", str(out)]
