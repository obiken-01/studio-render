import random
from bisect import bisect_right
from dataclasses import dataclass, field
from typing import Literal

from app.editlist import EditList, snap
from app.errors import ApiError

PER_PACE = {"calm": 4, "medium": 2, "fast": 1}
MAX_SLOT_SEC = 5.0
VARIETY_WEIGHTS = {1: 50, 2: 25, 3: 15, 4: 10}  # shot length multiplier -> weight
MAX_VARIED_SLOT_SEC = 8.0
_EPS = 1e-6


@dataclass
class Slot:
    start: float
    duration: float


@dataclass
class SlotPlan:
    start_sec: float
    end_sec: float
    slots: list[Slot]
    warnings: list[str] = field(default_factory=list)


def _start_index(beats: list[float], start_sec: float | None) -> int:
    if start_sec is None:
        return 0
    return min(range(len(beats)), key=lambda i: abs(beats[i] - start_sec))


def _varied_cuts(
    beats: list[float], i0: int, i_end: int, per: int, seed: int, cap: float
) -> list[int] | None:
    """Cut indices with weighted-random shot lengths (multiples of `per` beats).

    Returns None when even a one-`per` shot exceeds the cap and `per` can still be halved.
    """
    rng = random.Random(seed)
    mults = list(VARIETY_WEIGHTS)
    weights = list(VARIETY_WEIGHTS.values())
    cuts = [i0]
    i = i0
    while i < i_end:
        m = rng.choices(mults, weights)[0]
        while True:
            j = min(i + per * m, i_end)
            if m == 1 or beats[j] - beats[i] <= cap:
                break
            m -= 1
        if m == 1 and beats[j] - beats[i] > max(cap, MAX_SLOT_SEC) and per > 1:
            return None
        cuts.append(j)
        i = j
    return cuts


def build_slots(
    beats: list[float],
    start_sec: float | None,
    length_sec: float | None,
    pace: Literal["calm", "medium", "fast"],
    variety: bool = False,
    seed: int = 0,
    max_slot_sec: float = MAX_VARIED_SLOT_SEC,
) -> SlotPlan:
    i0 = _start_index(beats, start_sec)
    start = beats[i0]
    if length_sec is None:
        i_end = len(beats) - 1
    else:
        i_end = bisect_right(beats, start + length_sec + _EPS) - 1
    n = i_end - i0
    if n < 1:
        raise ApiError(
            422, "no_beats",
            "There are not enough beats after the chosen start. "
            "Pick an earlier start or another track.")
    interval = (beats[i_end] - start) / n

    warnings: list[str] = []
    if (length_sec is not None and i_end == len(beats) - 1
            and start + length_sec - beats[i_end] >= interval):
        warnings.append("song_shorter_than_length")

    per = PER_PACE[pace]
    while True:
        cap = min(max_slot_sec, MAX_VARIED_SLOT_SEC)
        cuts = _varied_cuts(beats, i0, i_end, per, seed, cap) if variety else None
        if cuts is not None:
            break
        if not variety:
            cuts = list(range(i0, i_end, per)) + [i_end]  # spare beats form a shorter last slot
            if per == 1 or all(beats[b] - beats[a] <= MAX_SLOT_SEC
                               for a, b in zip(cuts, cuts[1:], strict=False)):
                break
        per //= 2

    times = [0.0]
    for c in cuts[1:]:
        t = snap(beats[c] - start)
        if c == i_end:  # the final cut must stay on the last beat
            while len(times) > 1 and times[-1] >= t:
                times.pop()
        if t > times[-1]:
            times.append(t)
    if len(times) < 2:
        raise ApiError(
            422, "no_beats",
            "There are not enough beats after the chosen start. "
            "Pick an earlier start or another track.")
    slots = [Slot(times[k], snap(times[k + 1] - times[k])) for k in range(len(times) - 1)]
    return SlotPlan(start, beats[i_end], slots, warnings)


def slots_from_template(
    template: EditList, beats: list[float], start_sec: float | None
) -> SlotPlan:
    i0 = _start_index(beats, start_sec)
    start = beats[i0]
    slots: list[Slot] = []
    cur = 0.0
    for seg in template.timeline:
        d = snap(seg.durationSec)
        slots.append(Slot(cur, d))
        cur = snap(cur + d)
    if cur > beats[-1] - start + _EPS:
        raise ApiError(
            422, "template_too_long",
            "This song is too short for the chosen template. "
            "Pick a longer song or an earlier start.",
            {"templateSec": round(cur, 3), "songSec": round(beats[-1] - start, 3)})
    return SlotPlan(start, start + cur, slots, [])
