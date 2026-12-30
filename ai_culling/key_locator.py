"""Independent two-endpoint localisation of Direct keys (method D)."""

import io
import math
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from .regions import raster_regions
from .workflow_exports import load


def _pose(subject, preview, oriented):
    """Quantile centre and principal axis of the thick interior, before exclusions."""
    if "mask" in subject:
        packed = subject["mask"]
        meta = packed.metadata
        if meta["oriented_size"] != oriented:
            raise ValueError("主体蒙版与照片尺寸不符")
        with Image.open(io.BytesIO(packed.png), formats=["PNG"]) as image:
            if image.mode != "1" or list(image.size) != meta["mask_size"]:
                raise ValueError("主体蒙版无效")
            mask = np.array(image, dtype=np.uint8)
        crop = np.asarray(meta["crop_box"], float).reshape(2, 2) * preview / oriented
    else:
        # Direct General regions can be used without SAM.
        if subject.get("preview_size") != preview:
            raise ValueError("用于定位的 Direct General 需要实际缩略图的 preview_size")
        records, details = raster_regions([subject], tuple(preview))
        x, y, r, b = records[0]["source_box"]
        mask = np.zeros(preview[::-1], np.uint8)
        detail = details.get(subject["region_id"])
        mask[y:b, x:r] = 1 if detail is None else np.asarray(detail) > 0
        crop = np.array([[0, 0], preview], float)
    if not mask.any():
        return None
    bounds = []
    for axis in (0, 1):
        cdf = mask.sum(axis=axis, dtype=float).cumsum()
        bounds.append(np.searchsorted(cdf, cdf[-1] * np.array([.02, .98])))
    centre = crop[0] + (np.mean(bounds, axis=1) + .5) * (crop[1]-crop[0]) / mask.shape[::-1] - .5
    small = np.zeros((preview[1] // 2, preview[0] // 2), np.uint8)
    (x, y), (r, b) = np.rint(crop / 2).astype(int)
    r, b = min(r, small.shape[1]), min(b, small.shape[0])
    if x < 0 or y < 0 or r <= x or b <= y:
        return None
    small[y:b, x:r] = cv2.resize(mask, (r-x, b-y), interpolation=cv2.INTER_NEAREST)
    dist = cv2.distanceTransform(np.pad(small, 1), cv2.DIST_L2, 5)[1:-1, 1:-1]
    moments = cv2.moments((dist >= .16 * dist.max()).astype(np.uint8), binaryImage=True)
    a, d, cross = moments["mu20"], moments["mu02"], 2 * moments["mu11"]
    if not dist.max() or math.hypot(a-d, cross) <= .05 * (a+d):
        return None
    return centre, math.degrees(math.atan2(cross, a-d)) / 2


def _rotation(degrees):
    angle = math.radians(degrees)
    c, s = math.cos(angle), math.sin(angle)
    return np.array([[c, -s], [s, c]])


def _anchor(item, size):
    if (item.get("region_type") != "key" or item.get("preview_size") != size
            or not ("box" in item or "polygon" in item)):
        raise ValueError("首尾定位点须为带 preview_size 的 Direct Key 矩形或多边形")
    records, _ = raster_regions([item], tuple(size))
    x, y, r, b = records[0]["source_box"]
    if records[0]["clipped"] or min(r-x, b-y) < 7:
        return None
    return np.array([(x+r-1)/2, (y+b-1)/2]), np.array([r-x, b-y])


def _match(image, endpoint, anchor, wh, degrees, centre):
    """Search five angles. Competing angles at the same position count as one peak."""
    w, h = wh
    x, y = np.rint(centre).astype(int)
    radius = 24
    left, top = max(0, x-radius-w//2), max(0, y-radius-h//2)
    right, bottom = min(image.shape[1], x+radius+w//2+1), min(image.shape[0], y+radius+h//2+1)
    if right-left < w+2 or bottom-top < h+2:
        return None, "搜索范围超出画面"
    region = image[top:bottom, left:right]
    origin, dims = anchor
    angles = [degrees + delta for delta in (0, -1.5, 1.5, -3., 3.)]
    responses = []
    for angle in angles:
        inverse = np.diag(dims / wh) @ _rotation(-angle)
        offset = origin - inverse @ ((wh-1)/2)
        template = cv2.warpAffine(endpoint, np.column_stack((inverse, offset)), (int(w), int(h)),
                                  flags=cv2.WARP_INVERSE_MAP | cv2.INTER_LINEAR,
                                  borderMode=cv2.BORDER_REPLICATE)
        if template.std() < 5:
            return None, "模板纹理不足"
        responses.append(cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED))
    best = np.maximum.reduce(responses)
    _, peak, _, (u, v) = cv2.minMaxLoc(best)
    if peak < .70:
        return None, "相关性低"
    if min(u, v, best.shape[1]-1-u, best.shape[0]-1-v) < 2:
        return None, "峰值贴边"
    d = max(4, round(.2*min(w, h)))
    best[max(0,v-d):v+d+1, max(0,u-d):u+d+1] = -1
    if peak - best.max() < .07:
        return None, "多个相近候选"
    angle = angles[int(np.argmax([r[v, u] for r in responses]))]
    return (np.array([left+w//2+u, top+h//2+v]), angle), None


def _locate(images, poses, frames, endpoints, anchors, i):
    if any(a is None for a in anchors):
        return None, "首尾模板过小或超出画面"
    if any(images[k].shape != images[i].shape for k in (0, -1)):
        return None, "首尾与当前帧缩略图尺寸不一致"
    if any(poses[k] is None for k in (0, i, -1)):
        return None, "主体缺失或主轴不明确"
    t = i / (len(images)-1)
    centre, direction = poses[i]
    estimate = centre.copy()
    turns = []
    for j, weight, anchor in zip((0, -1), (1-t, t), anchors):
        start, angle = poses[j]
        turn = (direction-angle+90) % 180 - 90
        estimate += weight * (_rotation(turn) @ (anchor[0]-start))
        turns.append(turn)
    dims = (1-t)*anchors[0][1] + t*anchors[1][1]
    wh = (2*np.rint((dims-1)/2)+1).astype(int)
    hits = []
    for j, anchor, angle in zip((0, -1), anchors, turns):
        hit, reason = _match(images[i], images[j], anchor, wh, angle, estimate)
        if reason:
            return None, reason
        hits.append(hit)
    if np.linalg.norm(hits[0][0]-hits[1][0]) > 4:
        return None, "首尾模板定位不一致"
    found = (hits[0][0]+hits[1][0])/2
    j = 0 if t <= .5 else 1
    base = endpoints[j]
    if "box" in base:
        size = np.rint(dims).astype(int)
        left = np.floor(found-(size-1)/2+.5).astype(int)
        shape = {"box": [*left.tolist(), *(left+size).tolist()]}
    else:
        # Keep a real outline and its holes together, even for unequal vertex counts.
        origin, extent = anchors[j]
        transform = _rotation(hits[j][1]) @ np.diag(dims/extent)

        def ring(points):
            return np.rint((np.asarray(points)-origin) @ transform.T + found).astype(int).tolist()

        shape = {"polygon": ring(base["polygon"])}
        if "holes" in base:
            shape["holes"] = [ring(hole) for hole in base["holes"]]
    item = dict(frame_id=i+1, source=frames[i]["source"], preview_size=frames[i]["preview_size"],
                region_type="key", region_id=base["region_id"], **shape)
    try:
        for size in (frames[i]["preview_size"], frames[i]["oriented_size"]):
            records, _ = raster_regions([item], tuple(size))
            if records[0]["clipped"]:
                return None, "定位后选区超出画面"
    except ValueError:
        return None, "定位后多边形无效"
    return item, None


def locate_keys(request: dict, names: list[str], thumbnails: Path, rule: dict) -> dict:
    """Only fill explicitly requested gaps. Failed matches never supply scoring geometry."""
    if not isinstance(rule, dict) or set(rule) != {"subject", "keys"}:
        raise ValueError("locate_keys 需要 subject 和 keys")
    subject, keys = rule["subject"], rule["keys"]
    if (not isinstance(subject, str) or not isinstance(keys, list) or not keys
            or not all(isinstance(k, str) and k.strip() for k in keys)
            or subject in keys or len(set(keys)) != len(keys) or len(names) < 3):
        raise ValueError("定位需要至少三帧、一个主体 ID 和不重复的 Key ID")
    manifest = load(thumbnails / "manifest.json")["frames"]
    lookup = {f["source"]: f for f in manifest}
    if len(lookup) != len(manifest) or not set(names) <= lookup.keys():
        raise ValueError("无法按 source 唯一确定定位缩略图")
    frames = [lookup[name] for name in names]
    items = {(a["frame_id"], a["region_id"]): a for a in request["regions"]}
    pairs = {}
    for key in keys:
        ends = [items.get((j, key), {}) for j in (1, len(names))]
        anchors = [_anchor(a, f["preview_size"]) for a, f in zip(ends, (frames[0], frames[-1]))]
        if ("box" in ends[0]) != ("box" in ends[1]):
            raise ValueError(f"{key} 的首尾几何类型不一致")
        pairs[key] = ends, anchors

    images, poses, paths = [], [], []
    for n, f in enumerate(frames, 1):
        path = (thumbnails / f["preview"]).resolve(strict=True)
        if path.parent != thumbnails.resolve():
            raise ValueError("缩略图路径越界")
        gray = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_GRAYSCALE)
        if gray is None or list(gray.shape[::-1]) != f["preview_size"]:
            raise ValueError(f"{f['source']} 缩略图或尺寸无效")
        body = items.get((n, subject))
        if body and body.get("region_type", "general") != "general":
            raise ValueError(f"{subject} 必须是 General")
        poses.append(_pose(body, f["preview_size"], f["oriented_size"]) if body else None)
        paths.append(str(path))
        images.append(gray)

    result = {"method": "D", "located": [], "review": []}
    for i, f in enumerate(frames[1:-1], 1):
        for key, (ends, anchors) in pairs.items():
            if (i+1, key) in items:
                if items[i+1, key].get("region_type") != "key":
                    raise ValueError(f"{key} 必须是 Key")
                continue
            item, reason = _locate(images, poses, frames, ends, anchors, i)
            if reason:
                result["review"].append(dict(frame_id=i+1, source=f["source"], region_id=key,
                                             preview_size=f["preview_size"], preview=paths[i], reason=reason))
            else:
                result["located"].append(item)
    return result
