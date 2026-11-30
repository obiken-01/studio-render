"""Frame strips: one JPEG sprite of evenly spaced thumbnails per video (or one tile per photo)."""
import logging
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from app.models import FileMeta
from app.render.ffmpeg import INPUT_PROTOCOLS

logger = logging.getLogger(__name__)

TILE_HEIGHT = 90
MAX_TILES = 120
FFMPEG_TIMEOUT_SEC = 60
KEYFRAME_ONLY_FROM_SEC = 20
STDERR_LOG_CHARS = 2048


class StripError(Exception):
    """A strip could not be made."""


@dataclass(frozen=True)
class StripLayout:
    count: int
    interval: float
    tile_width: int
    tile_height: int

    def headers(self) -> dict[str, str]:
        return {
            "X-Strip-Count": str(self.count),
            "X-Strip-Interval": f"{self.interval:.3f}".rstrip("0").rstrip("."),
            "X-Strip-Tile-Width": str(self.tile_width),
            "X-Strip-Tile-Height": str(self.tile_height),
        }


def plan_layout(kind: str, duration_sec: float | None, width: int, height: int) -> StripLayout:
    tile_w = round(TILE_HEIGHT * width / height)
    if tile_w % 2:
        tile_w -= 1
    tile_w = max(tile_w, 2)
    if kind == "photo":
        return StripLayout(1, 0.0, tile_w, TILE_HEIGHT)
    duration = duration_sec or 0.0
    count = max(1, min(MAX_TILES, int(duration)))
    interval = max(1.0, duration / MAX_TILES)
    return StripLayout(count, interval, tile_w, TILE_HEIGHT)


def _save_atomic(img: Image.Image, dest: Path) -> None:
    tmp = dest.with_name(dest.name + ".tmp")
    try:
        img.save(tmp, format="JPEG", quality=80)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def make_strip(meta: FileMeta, dest: Path) -> StripLayout:
    dest = Path(dest)
    lay = plan_layout(meta.kind, meta.duration_sec, meta.width or 0, meta.height or 0) \
        if meta.width and meta.height else None
    if lay is None:
        raise StripError("The file has no usable dimensions.")
    try:
        if meta.kind == "photo":
            with Image.open(meta.path) as src:
                tile = src.convert("RGB").resize((lay.tile_width, lay.tile_height),
                                                 Image.LANCZOS)
            _save_atomic(tile, dest)
            return lay
        return _video_strip(meta, dest, lay)
    except StripError:
        raise
    except Exception as exc:
        logger.exception("strip failed")
        raise StripError("The strip could not be made.") from exc


def _extract_frames(meta: FileMeta, lay: StripLayout, out_dir: str,
                    keyframes_only: bool) -> list[Path]:
    fast = ["-skip_frame", "nokey"] if keyframes_only else []
    cmd = ["ffmpeg", "-v", "error", "-y", *INPUT_PROTOCOLS, *fast, "-i", str(meta.path),
           "-map", "0:V:0", "-an",
           "-vf", f"fps=1/{lay.interval:.6f},scale={lay.tile_width}:{lay.tile_height}",
           "-frames:v", str(lay.count), "-q:v", "5", os.path.join(out_dir, "%03d.jpg")]
    try:
        subprocess.run(cmd, check=True, capture_output=True, stdin=subprocess.DEVNULL,
                       timeout=FFMPEG_TIMEOUT_SEC)
    except (OSError, subprocess.SubprocessError) as exc:
        stderr = getattr(exc, "stderr", None) or b""
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
        logger.warning("ffmpeg could not make a strip: %s; stderr: %s",
                       exc, stderr[-STDERR_LOG_CHARS:])
        raise StripError("ffmpeg failed.") from exc
    return sorted(Path(out_dir).glob("*.jpg"))[:lay.count]


def _video_strip(meta: FileMeta, dest: Path, lay: StripLayout) -> StripLayout:
    with tempfile.TemporaryDirectory(prefix="strip-") as tmp:
        # Decoding every frame of a long 4K clip is too slow (~20 s for 60 s of HEVC). For long
        # clips, with one-second tiles or sparser, keyframes alone are close enough: the fps
        # filter repeats a frame across any gap. Short clips stay exact. A clip with too few
        # keyframes can give no frames that way; it is then decoded in full.
        long_clip = (meta.duration_sec or 0) >= KEYFRAME_ONLY_FROM_SEC
        frames: list[Path] = []
        if long_clip and lay.interval >= 1:
            try:
                frames = _extract_frames(meta, lay, tmp, keyframes_only=True)
            except StripError:
                frames = []
        if not frames:
            for f in Path(tmp).glob("*.jpg"):
                f.unlink()
            frames = _extract_frames(meta, lay, tmp, keyframes_only=False)
        if not frames:
            raise StripError("No frames were produced.")
        sprite = Image.new("RGB", (len(frames) * lay.tile_width, lay.tile_height))
        for i, f in enumerate(frames):
            with Image.open(f) as tile:
                sprite.paste(tile.convert("RGB"), (i * lay.tile_width, 0))
        _save_atomic(sprite, dest)
    return StripLayout(len(frames), lay.interval, lay.tile_width, lay.tile_height)
