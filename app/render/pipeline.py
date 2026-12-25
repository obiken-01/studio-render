import logging
import shutil
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from app.editlist import FPS, EditList
from app.models import FileMeta
from app.render.assemble import assemble, encodes_again
from app.render.ffmpeg import RenderError, run_ffmpeg
from app.render.logo import LOGO_PATH
from app.render.outro import outro_start_frame, tail_frames
from app.render.segments import photo_args, segment_frames, video_args
from app.render.sound import sound_args, sound_stream

logger = logging.getLogger(__name__)

FAILED = "The video could not be rendered."


def _clear(workdir: Path) -> None:
    """Empty `workdir`. A missing workdir is fine (it must not mask the real error)."""
    try:
        children = list(workdir.iterdir())
    except FileNotFoundError:
        return
    for child in children:
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)


def render_edit_list(el: EditList, files: Mapping[str, FileMeta], out_path: Path, workdir: Path,
                     on_progress: Callable[[float], None], cancel: threading.Event,
                     timeout_sec: float) -> None:
    """Render a validated edit list to `out_path`. Always empties `workdir` on exit."""
    workdir = Path(workdir)
    deadline = time.monotonic() + timeout_sec
    last = 0.0

    def report(fraction: float) -> None:
        nonlocal last
        last = max(last, min(max(fraction, 0.0), 1.0))
        on_progress(last)

    try:
        _render(el, files, Path(out_path), workdir, report, cancel, deadline)
        report(1.0)
    except RenderError:
        Path(out_path).unlink(missing_ok=True)
        raise
    except Exception:
        Path(out_path).unlink(missing_ok=True)
        logger.exception("unexpected render failure")
        raise RenderError(FAILED) from None
    finally:
        _clear(workdir)


def _render(el, files, out_path, workdir, report, cancel, deadline) -> None:
    n = len(el.timeline)
    out_w, out_h = el.project.width, el.project.height
    if any(seg.type == "empty" for seg in el.timeline):
        raise RenderError(FAILED)

    outro_start = outro_start_frame(el)
    keep_sound = el.audioMode == "clips"
    # Made small once only: shots that are encoded again while joining stay at full quality here.
    small = el.quality == "small" and not encodes_again(el)
    parts: list[Path] = []
    sounds: list[Path] = []
    frames: list[int] = []
    for i, seg in enumerate(el.timeline):
        part = workdir / f"seg_{i:03d}.mp4"
        meta = files[seg.source.fileId]
        tail = tail_frames(el) if i == n - 1 else 0
        nframes = segment_frames(seg, tail)
        # The corner logo goes away while the outro plays, so two logos never show at once.
        logo, logo_until = LOGO_PATH if el.logo else None, None
        if logo and outro_start is not None:
            left = outro_start - round(seg.slotStartSec * FPS)
            if left <= 0:
                logo = None
            elif left < nframes:
                logo_until = (left - 0.5) / FPS  # half a frame early: never a rounding tie
        if seg.type == "video":
            args = video_args(seg, meta, out_w, out_h, part, logo, logo_until,
                              same_color=outro_start is not None, hold=keep_sound,
                              tail=tail, small=small)
        else:
            # Photos are stored as upright RGB JPEGs at upload, so ffmpeg reads them directly.
            args = photo_args(seg, meta.path, meta.width, meta.height, out_w, out_h, part,
                              logo, logo_until, same_color=outro_start is not None, tail=tail,
                              small=small)
        run_ffmpeg(args, nframes / FPS,
                   lambda f, i=i: report(0.9 * (i + f) / n), cancel, deadline)
        if keep_sound:
            sound = workdir / f"snd_{i:03d}.wav"
            stream = sound_stream(meta.path) if seg.type == "video" else None
            run_ffmpeg(sound_args(seg, meta, stream, sound, tail), nframes / FPS,
                       lambda f: None, cancel, deadline)
            sounds.append(sound)
        parts.append(part)
        frames.append(nframes)
        report(0.9 * (i + 1) / n)

    music = files[el.music.fileId] if el.audioMode == "music" else None
    assemble(el, parts, frames, music, out_path, workdir,
             lambda f: report(0.9 + 0.1 * f), cancel, deadline, sounds)
