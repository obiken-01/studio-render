import json
import logging
import subprocess
import sys
import threading
from collections import OrderedDict
from dataclasses import asdict, dataclass
from pathlib import Path

from app.errors import ApiError
from app.models import FileMeta
from app.render.ffmpeg import INPUT_PROTOCOLS

logger = logging.getLogger(__name__)

MIN_BEATS = 4
SAMPLE_RATE = 22050
DECODE_TIMEOUT_SEC = 300
ANALYZE_TIMEOUT_SEC = 600
_CACHE_SIZE = 8
PEAK_BUCKETS = 400


@dataclass
class BeatAnalysis:
    beats: list[float]
    tempo: float
    duration_sec: float
    peaks: list[float]


def compute_peaks(y, buckets: int = PEAK_BUCKETS) -> list[float]:
    """Waveform outline: the largest |sample| in each of `buckets` equal time slices, scaled so
    the loudest slice is 1 (all 0 for silence). Always returns exactly `buckets` values."""
    import numpy as np

    a = np.abs(np.asarray(y, dtype=np.float32))
    if a.size == 0:
        return [0.0] * buckets
    edges = np.linspace(0, a.size, buckets + 1).astype(int)
    # A slice is never empty: when there are fewer samples than buckets it takes the nearest one.
    starts = np.minimum(edges[:-1], a.size - 1)
    ends = np.maximum(edges[1:], starts + 1)
    peaks = np.array([a[s:e].max() for s, e in zip(starts, ends, strict=True)], dtype=np.float64)
    top = peaks.max()
    if not top > 0:
        return [0.0] * buckets
    return [round(float(v), 3) for v in peaks / top]


def _tempo(beats: list[float], fallback: float) -> float:
    """librosa's tempo is quantised to its analysis frames, so report the average pace of the
    beats it actually found (first to last) instead."""
    span = beats[-1] - beats[0]
    return round(60.0 * (len(beats) - 1) / span, 2) if span > 0 else fallback


def _unreadable() -> ApiError:
    return ApiError(
        422, "unreadable_file", "This file can't be read as a video, photo or audio file.")


def _decode(path: Path):
    """Decode any supported song (wav, mp3, m4a/AAC) to mono float32 at SAMPLE_RATE through
    ffmpeg. libsndfile alone cannot read AAC, so librosa.load is not used."""
    import numpy as np

    try:
        proc = subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", *INPUT_PROTOCOLS, "-i", str(path),
             "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "pipe:1"],
            capture_output=True, timeout=DECODE_TIMEOUT_SEC, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        logger.exception("ffmpeg could not decode the song")
        raise _unreadable() from None
    if proc.returncode != 0:
        logger.warning("ffmpeg could not decode the song: %s",
                       proc.stderr[-500:].decode("utf-8", errors="replace"))
        raise _unreadable()
    usable = len(proc.stdout) - len(proc.stdout) % 4
    y = np.frombuffer(proc.stdout[:usable], dtype=np.float32)
    if y.size == 0 or not np.all(np.isfinite(y)):
        raise _unreadable()
    return y


def analyze(path: Path) -> BeatAnalysis:
    """Beats, tempo and waveform of a song, worked out in a process of its own. librosa keeps
    about 300 MB for as long as its process lives, so the service itself never loads it."""
    proc = subprocess.run(
        [sys.executable, "-m", "app.beats", str(Path(path).resolve())],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,  # stderr goes to the service log
        cwd=Path(__file__).resolve().parent.parent, timeout=ANALYZE_TIMEOUT_SEC, check=True)
    result = json.loads(proc.stdout)
    if "error" in result:
        raise ApiError(**result["error"])
    return BeatAnalysis(**result)


def analyze_in_process(path: Path) -> BeatAnalysis:
    import librosa
    import numpy as np

    y = _decode(Path(path))
    sr = SAMPLE_RATE
    tempo, times = librosa.beat.beat_track(y=y, sr=sr, units="time")
    beats = [round(float(b), 3) for b in np.atleast_1d(times)]
    if len(beats) < MIN_BEATS:
        raise ApiError(422, "no_beats", "No clear beat was found in this song. Try another track.")
    return BeatAnalysis(
        beats=beats,
        tempo=_tempo(beats, float(np.atleast_1d(tempo)[0])),
        duration_sec=round(len(y) / sr, 3),
        peaks=compute_peaks(y),
    )


_cache: OrderedDict[tuple[str, int, float], BeatAnalysis] = OrderedDict()
_cache_lock = threading.Lock()


def analyze_cached(store_file: FileMeta) -> BeatAnalysis:
    """Memoised per file. The key includes size and creation time so a deleted file's id
    can never serve stale beats, and the cache holds at most a few songs."""
    key = (store_file.file_id, store_file.size, store_file.created_at)
    with _cache_lock:
        hit = _cache.get(key)
        if hit is not None:
            _cache.move_to_end(key)
            return hit
    result = analyze(store_file.path)
    with _cache_lock:
        _cache[key] = result
        _cache.move_to_end(key)
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
    return result


def _main(path: str) -> None:
    try:
        result = asdict(analyze_in_process(Path(path)))
    except ApiError as e:
        result = {"error": {"status": e.status, "code": e.code, "message": e.message}}
    print(json.dumps(result))


if __name__ == "__main__":
    _main(sys.argv[1])
