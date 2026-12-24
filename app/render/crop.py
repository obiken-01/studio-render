import math


def _even_up(value: float) -> int:
    n = math.ceil(round(value, 6))
    return n + (n % 2)


def contain_pad(src_w: int, src_h: int, out_w: int, out_h: int) -> tuple[int, int, int, int]:
    """Scale so the whole source fits inside the output, centred.

    Returns (scaled_w, scaled_h, x, y), all even so the colour planes line up.
    """
    s = min(out_w / src_w, out_h / src_h)
    sw = min(max(round(src_w * s / 2) * 2, 2), out_w)
    sh = min(max(round(src_h * s / 2) * 2, 2), out_h)
    return sw, sh, (out_w - sw) // 4 * 2, (out_h - sh) // 4 * 2


def cover_crop(src_w: int, src_h: int, out_w: int, out_h: int,
               focus_x: float, focus_y: float) -> tuple[int, int, int, int]:
    """Scale so the source covers the output, then crop around the focus point.

    Returns (scaled_w, scaled_h, x, y); scaled dimensions are rounded up to even numbers.
    """
    s = max(out_w / src_w, out_h / src_h)
    sw = max(_even_up(src_w * s), out_w)
    sh = max(_even_up(src_h * s), out_h)
    x = min(max(round(focus_x * sw - out_w / 2), 0), sw - out_w)
    y = min(max(round(focus_y * sh - out_h / 2), 0), sh - out_h)
    return sw, sh, x, y
