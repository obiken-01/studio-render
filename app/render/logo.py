"""The Ralphy logo drawn in the lower-right of every frame when the edit list asks for it."""
from functools import cache
from pathlib import Path

from PIL import Image

LOGO_PATH = Path(__file__).resolve().parent.parent / "assets" / "ralphy-logo.png"

MARGIN = 48          # px from the right edge (and from the bottom, except 9:16)
TALL_BOTTOM = 0.65   # 9:16: logo bottom at this fraction of the height (Reels safe zone)
OPACITY = 0.85
SHADOW_ALPHA = 0.6   # strength of the dark copy behind the logo


@cache
def logo_size() -> tuple[int, int]:
    with Image.open(LOGO_PATH) as im:
        return im.size


def logo_box(out_w: int, out_h: int, logo_w: int, logo_h: int) -> tuple[int, int, int, int]:
    """(w, h, x, y) of the logo in an out_w x out_h frame."""
    w = round(min(out_w, out_h) / 7)
    h = round(w * logo_h / logo_w)
    x = out_w - MARGIN - w
    # 9:16 is the only shape taller than 3:2; there the bottom of the frame is kept clear
    # for platform captions and the Reels buttons (bottom 35 %), so the logo sits higher.
    bottom = round(out_h * TALL_BOTTOM) if out_h * 2 > out_w * 3 else out_h - MARGIN
    return w, h, x, bottom - h


def logo_filter(src: str, logo_input: int, out_w: int, out_h: int,
                hide_from: float | None = None) -> str:
    """A filter_complex that draws the logo (input `logo_input`) over the stream labelled
    `src` and ends in the label `[v]` as yuv420p. From `hide_from` seconds on it is not drawn."""
    w, h, x, y = logo_box(out_w, out_h, *logo_size())
    sigma = max(2, round(w / 40))
    pad = 3 * sigma               # room for the blur so the shadow is not cut off square
    off = max(1, round(w / 60))   # the shadow falls a little down and to the right
    until = "" if hide_from is None else f":enable='lt(t,{hide_from:.6f})'"
    return (
        f"[{logo_input}:v]scale={w}:{h},format=rgba,split[lg][sh];"
        f"[sh]pad={w + 2 * pad}:{h + 2 * pad}:{pad}:{pad}:color=black@0,"
        f"colorchannelmixer=rr=0:gg=0:bb=0:aa={SHADOW_ALPHA},gblur=sigma={sigma}[shadow];"
        f"[lg]colorchannelmixer=aa={OPACITY}[logo];"
        f"[{src}][shadow]overlay={x - pad + off}:{y - pad + off}{until}[base];"
        f"[base][logo]overlay={x}:{y}{until},format=yuv420p[v]"
    )
