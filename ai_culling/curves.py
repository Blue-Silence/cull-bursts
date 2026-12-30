"""Binary masks for circles, oriented ellipses and round-capped strokes."""

import math

import numpy as np
from PIL import Image

CURVES = {"circle", "ellipse", "stroke"}


def raster_curve(kind: str, values: list, size: tuple[int, int], grid: tuple[int, int]):
    """Test native pixel positions in the annotation grid, even for unequal x/y scales."""
    count = 3 if kind == "circle" else 5
    if not isinstance(values, list) or len(values) != count:
        raise ValueError(f"{kind} 需要 {count} 个参数")
    integers = values[:-1] if kind == "ellipse" else values
    if any(type(v) is not int or abs(v) >= 2**30 for v in integers):
        raise ValueError(f"{kind} 的坐标和尺寸必须为有效整数")
    cx, cy = values[:2]
    if kind == "stroke":
        x2, y2, width = values[2:]
        if width <= 0 or (cx, cy) == (x2, y2):
            raise ValueError("stroke 需要两个不同的端点和正的总宽度")
        radius = width / 2
        dx, dy = x2 - cx, y2 - cy
        length2 = dx*dx + dy*dy
        left, top = min(cx, x2) - radius, min(cy, y2) - radius
        right, bottom = max(cx, x2) + radius, max(cy, y2) + radius

        def contains(x, y):
            t = np.clip((x * dx + y * dy) / length2, 0, 1)
            return (x - t * dx)**2 + (y - t * dy)**2 <= radius**2 + 1e-9

    else:
        a, b, angle = values[2:] if kind == "ellipse" else (values[2], values[2], 0)
        if min(a, b) <= 0:
            raise ValueError("半径或两个半轴必须为正整数")
        if type(angle) not in (int, float) or (type(angle) is float and not math.isfinite(angle)):
            raise ValueError("ellipse 的顺时针角度必须为有限数值")
        theta = math.radians(angle % 180)
        c, s = math.cos(theta), math.sin(theta)
        rx, ry = math.hypot(a*c, b*s), math.hypot(a*s, b*c)
        left, top, right, bottom = cx - rx, cy - ry, cx + rx, cy + ry

        def contains(x, y):
            return ((x*c + y*s) / a)**2 + ((y*c - x*s) / b)**2 <= 1 + 1e-12

    # Bound before allocating, then process strips to limit full-resolution temporaries.
    w, h = size
    sx, sy = w / grid[0], h / grid[1]
    x0, y0 = max(0, math.floor(left*sx)), max(0, math.floor(top*sy))
    x1, y1 = min(w, math.ceil(right*sx) + 1), min(h, math.ceil(bottom*sy) + 1)
    if x0 >= x1 or y0 >= y1:
        raise ValueError(f"{kind} 完全位于画面之外")
    clipped = left < 0 or top < 0 or right*sx > w-1 or bottom*sy > h-1
    mask = np.empty((y1-y0, x1-x0), dtype=np.uint8)
    x = np.arange(x0, x1) / sx - cx
    for y in range(y0, y1, 64):
        rows = np.arange(y, min(y+64, y1))[:, None] / sy - cy
        mask[y-y0:y-y0+64] = contains(x, rows)
    mask *= 255
    image = Image.fromarray(mask)
    bounds = image.getbbox()
    if bounds is None:
        raise ValueError(f"{kind} 在画面内没有有效像素")
    l, t, r, b = bounds
    return (x0+l, y0+t, x0+r, y0+b), clipped, image.crop(bounds)
