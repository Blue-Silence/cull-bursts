"""Rasterize one simple polygon at a time, in upright source pixel coordinates."""

import cv2
import numpy as np
from PIL import Image

Point = tuple[int, int]


def point_pairs(raw):
    """Accept an entire ring of pairs or one flat sequence of integer coordinates."""
    if isinstance(raw, list) and raw and not isinstance(raw[0], list):
        if len(raw) < 6 or len(raw) % 2 or any(type(n) is not int for n in raw):
            raise ValueError("扁平多边形应为至少三对整数坐标 [x1,y1,x2,y2,x3,y3,...]")
        return [raw[i:i+2] for i in range(0, len(raw), 2)]
    return raw


def normalize_rings(shape: dict) -> dict:
    """Keep a single representation in snapshots, cache keys and D templates."""
    def normalize(part):
        if not isinstance(part, dict):
            return part
        result = part.copy()
        if "polygon" in part:
            result["polygon"] = point_pairs(part["polygon"])
        if isinstance(part.get("holes"), list):
            result["holes"] = [point_pairs(ring) for ring in part["holes"]]
        return result

    result = normalize(shape)
    if isinstance(shape.get("union"), list):
        result["union"] = [normalize(part) for part in shape["union"]]
    return result


def _turn(a: Point, b: Point, c: Point) -> int:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _segments_meet(a: Point, b: Point, c: Point, d: Point) -> bool:
    for k in (0, 1):
        if max(a[k], b[k]) < min(c[k], d[k]) or max(c[k], d[k]) < min(a[k], b[k]):
            return False
    return (_turn(a, b, c) * _turn(a, b, d) <= 0 and
            _turn(c, d, a) * _turn(c, d, b) <= 0)


def _visible(points: list[Point], size: Point) -> bool:
    """Reject an entirely off-frame ring before fillPoly can round it onto a corner."""
    w, h = size
    if any(0 <= x < w and 0 <= y < h for x, y in points):
        return True
    corners = [(0, 0), (w - 1, 0), (w - 1, h - 1), (0, h - 1)]
    for i, p in enumerate(points):
        if any(_segments_meet(points[i - 1], p, corners[j - 1], q)
               for j, q in enumerate(corners)):
            return True
    # With no edge crossings the polygon could still cover the entire photo.
    return cv2.pointPolygonTest(np.asarray(points, np.int32), (0, 0), False) >= 0


def _validate(points: list[Point]) -> None:
    if len(points) < 3 or len(set(points)) != len(points):
        raise ValueError("多边形至少需要三个不同的顶点，除闭合点外不能重复")
    edges = list(zip(points, points[1:] + points[:1]))
    for i, (a, b) in enumerate(edges):
        prev = points[i - 1]
        if _turn(prev, a, b) == 0 and (
            (prev[0] - a[0]) * (b[0] - a[0]) + (prev[1] - a[1]) * (b[1] - a[1]) > 0
        ):
            raise ValueError("多边形退化或相邻边回折")
        for j in range(i + 2, len(edges)):
            if i == 0 and j == len(edges) - 1:
                continue  # The last and first edges are neighbors too.
            if _segments_meet(a, b, *edges[j]):
                raise ValueError("多边形边界自交，请按轮廓顺序给出顶点")


def _vertices(raw: object, size: Point, grid: Point) -> list[Point]:
    raw = point_pairs(raw)
    if not isinstance(raw, list):
        raise ValueError("polygon 和每个孔洞都应为 [[x, y], ...]")
    w, h = size
    pw, ph = grid
    points = []
    for point in raw:
        if not (isinstance(point, list) and len(point) == 2 and
                all(type(v) is int for v in point)):
            raise ValueError("多边形顶点应为两个整数 [x, y]")
        x, y = point
        # Pixel positions, rounded to nearest with ties toward the lower right.
        u, v = (2 * x * w + pw) // (2 * pw), (2 * y * h + ph) // (2 * ph)
        if max(abs(u), abs(v)) >= 2**30:
            raise ValueError("多边形顶点超出 OpenCV 坐标范围")
        points.append((u, v))
    if len(raw) > 1 and raw[0] == raw[-1]:
        points.pop()
    _validate(points)
    return points


def raster_polygon(
    raw: object, holes: object, size: Point, grid: Point
) -> tuple[tuple[int, int, int, int], bool, Image.Image]:
    """Return the tight clipped box, clipping flag and its box-local binary mask."""
    if not isinstance(holes, list):
        raise ValueError("holes 应为多边形列表")
    outer = _vertices(raw, size, grid)
    xs, ys = zip(*outer)
    left, top = max(0, min(xs)), max(0, min(ys))
    right, bottom = min(size[0], max(xs) + 1), min(size[1], max(ys) + 1)
    if left >= right or top >= bottom or not _visible(outer, size):
        raise ValueError("多边形完全位于画面之外")
    clipped = (left, top, right, bottom) != (min(xs), min(ys), max(xs) + 1, max(ys) + 1)
    mask = np.zeros((bottom - top, right - left), np.uint8)
    offset = (-left, -top)
    cv2.fillPoly(mask, [np.asarray(outer, np.int32)], 255, offset=offset)
    # Holes affect only their parent. Separate fills also prevent parity cancellation.
    for hole in holes:
        ring = _vertices(hole, size, grid)
        if _visible([(u - left, v - top) for u, v in ring], (right - left, bottom - top)):
            cv2.fillPoly(mask, [np.asarray(ring, np.int32)], 0, offset=offset)
    x, y, w, h = cv2.boundingRect(mask)
    if not w or not h:
        raise ValueError("多边形裁到画面并去除孔洞后没有有效像素")
    bounds = left + x, top + y, left + x + w, top + y + h
    return bounds, clipped, Image.fromarray(mask[y:y + h, x:x + w].copy())
