"""Check transferred Direct keys against the image, independently of the SAM mask."""

import json
from copy import deepcopy
from pathlib import Path

import cv2
import numpy as np
from PIL import Image


def _points(item):
    if "box" in item:
        x, y, r, b = item["box"]
        points = [[x, y], [r - 1, y], [r - 1, b - 1], [x, b - 1]]
    else:
        points = item["polygon"]
    if not isinstance(points, list) or len(points) < 3 or not all(
        isinstance(p, list) and len(p) == 2 and all(type(v) is int and abs(v) < 2**30 for v in p)
        for p in points
    ):
        raise ValueError("校准需要有效的整数矩形或多边形")
    return np.asarray(points, dtype=np.float64)


def _keys(request, frame):
    items = {}
    for a in request["regions"]:
        if (a["frame_id"] != frame or a.get("region_type") != "key" or
                "preview_size" not in a or not ("box" in a or "polygon" in a)):
            continue
        if not a.get("source") or a["region_id"] in items:
            raise ValueError("校准需要每帧的 source 和唯一的 region_id")
        items[a["region_id"]] = a
    return items


def _preview(thumbnails: Path, items: dict) -> np.ndarray:
    """A split renumbers frames, so lookup must use the source, never the frame ID."""
    sources = {v["source"] for v in items.values()}
    if len(sources) != 1:
        raise ValueError("同一帧的 source 不一致")
    source = sources.pop()
    index = json.loads((thumbnails / "manifest.json").read_text(encoding="utf-8-sig"))
    rows = [v for v in index["frames"] if v["source"] == source]
    if len(rows) != 1:
        raise ValueError(f"缩略图清单无法唯一定位 {source}")
    path = (thumbnails / rows[0]["preview"]).resolve(strict=True)
    if path.parent != thumbnails.resolve():
        raise ValueError("缩略图路径越界")
    with Image.open(path) as image:
        if any(list(image.size) != v["preview_size"] for v in items.values()):
            raise ValueError(f"{source} 的 preview_size 与缩略图不同")
        return cv2.GaussianBlur(np.asarray(image.convert("L")), (3, 3), .8)


def _affine(p, q):
    design = np.column_stack((p, np.ones(len(p))))
    matrix, _, rank, _ = np.linalg.lstsq(design, q, rcond=None)
    if rank < 3 or np.linalg.det(matrix[:2]) <= 0:
        return None
    scales = np.linalg.svd(matrix[:2], compute_uv=False)
    if scales[-1] < 0.6 or scales[0] > 1.6:
        return None
    if np.max(np.linalg.norm(design @ matrix - q, axis=1)) > 2:
        return None
    return matrix.T.copy()


def _match(reference, p, image, q):
    """Predict template scale/rotation from the draft, then search for local translation."""
    if p.shape != q.shape or len(p) < 3:
        return None
    matrix = _affine(p, q)
    if matrix is None:
        return None
    x, y, w, h = cv2.boundingRect(q.astype(np.int32))
    if min(w, h) < 6 or max(w, h) > min(image.shape) // 2:
        return None
    pad = max(2, round(min(w, h) * 0.12))
    x, y, w, h = x - pad, y - pad, w + 2 * pad, h + 2 * pad
    if x < 0 or y < 0 or x + w > image.shape[1] or y + h > image.shape[0]:
        return None
    matrix[:, 2] -= (x, y)
    corners = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], np.float64)
    src = cv2.transform(corners[None], cv2.invertAffineTransform(matrix))[0]
    if (src < 0).any() or (src >= reference.shape[::-1]).any():
        return None
    template = cv2.warpAffine(reference, matrix, (w, h))
    if template.std() < 5:
        return None
    radius = max(12, min(60, round(max(w, h) * 1.4)))
    x0, y0 = max(0, x - radius), max(0, y - radius)
    search = image[y0:y+h+radius, x0:x+w+radius]
    response = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED)
    _, peak, _, (u, v) = cv2.minMaxLoc(response)
    if peak < 0.80 or u in (0, response.shape[1] - 1) or v in (0, response.shape[0] - 1):
        return None
    # Discard the local peak, then reject ties (repeated windows, stripes, etc.).
    gap = max(3, min(12, round(min(w, h) * 0.22)))
    response[max(0, v-gap):v+gap+1, max(0, u-gap):u+gap+1] = -1
    if peak - response.max() < 0.10:
        return None
    return x0 + u - x, y0 + v - y, peak


def _offset(reference, item, image, target):
    p, q = _points(item), _points(target)
    result = _match(reference, p, image, q)
    if result is None:
        return None
    dx, dy, peak = result
    if max(abs(dx), abs(dy)) <= 2:
        return 0, 0, peak
    # Confirm that the matched patch maps back to the same physical detail.
    back = _match(image, q + (dx, dy), reference, p)
    if back is None or max(abs(back[0]), abs(back[1])) > 2:
        return None
    return dx, dy, peak


def _translate(item, dx, dy):
    if "box" in item:
        item["box"] = [v + shift for v, shift in zip(item["box"], [dx, dy, dx, dy])]
    else:
        for ring in [item["polygon"], *item.get("holes", [])]:
            for point in ring:
                point[0] += dx
                point[1] += dy


def align_keys(request, thumbnails, reference, reference_thumbnails, frame, keys):
    """Return a new draft and diagnostics. Each frame uses the same verified reference."""
    anchors = _keys(reference, frame)
    if frame < 1 or not keys or not set(keys) <= anchors.keys():
        raise ValueError("参考帧须包含指定的 Direct Key 矩形或多边形及 preview_size")
    ref = _preview(reference_thumbnails, anchors)
    draft = deepcopy(request)
    report = {"adjusted": [], "review": [], "unchanged": 0}
    for index in sorted({a["frame_id"] for a in draft["regions"]}):
        targets = _keys(draft, index)
        image = _preview(thumbnails, targets) if targets else None
        for key in dict.fromkeys(keys):
            target = targets.get(key)
            row = {"frame_id": index, "region_id": key}
            if target is None:
                report["review"].append({**row, "reason": "缺失或非简单 Direct Key"})
                continue
            row["source"] = target["source"]
            if target == anchors[key]:
                report["unchanged"] += 1
                continue
            hit = _offset(ref, anchors[key], image, target)
            if hit is None:
                report["review"].append({**row, "reason": "匹配不可靠，保留原框"})
                continue
            dx, dy, score = hit
            if dx or dy:
                _translate(target, dx, dy)
                report["adjusted"].append({**row, "dx": dx, "dy": dy, "correlation": round(score, 4)})
            else:
                report["unchanged"] += 1
    return draft, report


def inherited_drift(previous, previous_thumbs, request, thumbnails):
    """Flag systematic drift only with evidence of whole-layout reuse across bursts."""
    last = max(a["frame_id"] for a in previous["regions"])
    anchors = _keys(previous, last)
    ids = sorted({a["frame_id"] for a in request["regions"]})
    if len(anchors) < 4 or len(ids) < 2:
        return []
    samples = [_keys(request, i) for i in (ids[0], ids[-1])]
    keys = sorted(anchors.keys() & samples[0].keys() & samples[1].keys())
    keys = [k for k in keys if all(_points(g[k]).shape == _points(anchors[k]).shape for g in samples)]
    if len(keys) < 4:
        return []

    # A new annotation of the same subject need not reproduce every vertex of
    # the old layout to within the two rounds of integer quantization.
    def layout(items):
        return np.concatenate([_points(items[k]) for k in keys])

    p = layout(anchors)
    if any(_affine(p, layout(items)) is None for items in samples):
        return []
    reference = _preview(previous_thumbs, anchors)
    evidence = []
    for items in samples:
        image = _preview(thumbnails, items)
        shifts = {}
        for k in keys:
            hit = _offset(reference, anchors[k], image, items[k])
            if hit is None:
                continue
            delta = np.array(hit[:2])
            span = np.ptp(_points(items[k]), axis=0) + 1
            if np.any(np.abs(delta) >= np.maximum(5, span * 0.10)):
                shifts[k] = delta
        evidence.append(shifts)
    first, end = evidence
    return [k for k in keys if k in first and k in end and first[k] @ end[k] > 0]
