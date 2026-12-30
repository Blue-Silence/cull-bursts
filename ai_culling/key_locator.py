"""Single-reference localisation with one non-chaining neighbour retry (method D)."""

import io
import math
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from .polygons import normalize_rings
from .regions import TEMPLATE_KEYS, raster_regions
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
            or not item.keys() & TEMPLATE_KEYS):
        raise ValueError("主参考特征须为带 preview_size 的单个 Direct Key 形状")
    records, _ = raster_regions([item], tuple(size))
    x, y, r, b = records[0]["source_box"]
    if records[0]["clipped"] or min(r-x, b-y) < 7:
        return None
    return np.array([(x+r-1)/2, (y+b-1)/2]), np.array([r-x, b-y])


def _match(image, endpoint, anchor, wh, degrees, centre):
    """Search five angles. Competing angles at the same position count as one peak."""
    w, h = wh
    x, y = np.rint(centre).astype(int)
    radius = 48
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
    # High correlation waives the ordinary margin, but identical peaks have
    # no unique winner. Never use OpenCV's scan order to choose a repeated tile.
    gap = peak - float(best.max())
    if gap <= 1e-6 or (peak < .90 and gap < .07):
        return None, "多个相近候选"
    angle = angles[int(np.argmax([r[v, u] for r in responses]))]
    return (np.array([left+w//2+u, top+h//2+v]), angle), None


def _locate(images, poses, frames, base, anchor, j, i):
    """Match one source directly to the target, without extrapolating a trajectory."""
    if anchor is None:
        return None, "模板过小或超出画面"
    if images[j].shape != images[i].shape:
        return None, "参考与当前帧缩略图尺寸不一致"
    if poses[j] is None or poses[i] is None:
        return None, "主体缺失或主轴不明确"
    centre, direction = poses[i]
    start, angle = poses[j]
    turn = (direction - angle + 90) % 180 - 90
    origin, dims = anchor
    estimate = centre + _rotation(turn) @ (origin - start)
    wh = (2 * np.rint((dims - 1) / 2) + 1).astype(int)
    hit, reason = _match(images[i], images[j], anchor, wh, turn, estimate)
    if reason:
        return None, reason
    found, angle = hit
    if "box" in base:
        left = np.floor(found - (dims - 1) / 2 + .5).astype(int)
        shape = {"box": [*left.tolist(), *(left + dims).tolist()]}
    else:
        transform = _rotation(angle)

        def transform_points(points):
            return np.rint((np.asarray(points) - origin) @ transform.T + found).astype(int).tolist()

        if "polygon" in base:
            shape = {"polygon": transform_points(base["polygon"])}
            if "holes" in base:
                shape["holes"] = [transform_points(hole) for hole in base["holes"]]
        elif "stroke" in base:
            v = base["stroke"]
            p, q = transform_points([v[:2], v[2:4]])
            shape = {"stroke": [*p, *q, v[4]]}
        elif "ellipse" in base:
            v = base["ellipse"]
            shape = {"ellipse": [*transform_points(v[:2]), *v[2:4], (v[4] % 180 + angle) % 180]}
        else:
            v = base["circle"]
            shape = {"circle": [*transform_points(v[:2]), v[2]]}
    item = dict(frame_id=i+1, source=frames[i]["source"], preview_size=frames[i]["preview_size"],
                region_type="key", region_id=base["region_id"], **shape)
    try:
        for size in (frames[i]["preview_size"], frames[i]["oriented_size"]):
            records, _ = raster_regions([item], tuple(size))
            if records[0]["clipped"]:
                return None, "定位后选区超出画面"
    except ValueError:
        return None, "定位后选区无效"
    return item, None


def validate_rule(request: dict, names: list[str], rule: dict) -> None:
    """Validate the segment-local reference before starting optional SAM inference."""
    if not isinstance(rule, dict) or set(rule) != {"subject", "keys", "reference_frame_id"}:
        raise ValueError("locate_keys 需要 subject、keys 和 reference_frame_id，请看图选择本段的一张主参考帧")
    subject, keys, ref = rule["subject"], rule["keys"], rule["reference_frame_id"]
    if (not isinstance(subject, str) or not subject.strip() or not isinstance(keys, list) or not keys
            or not all(isinstance(k, str) and k.strip() for k in keys)
            or subject in keys or len(set(keys)) != len(keys) or len(names) < 2):
        raise ValueError("定位需要至少两帧、一个主体 ID 和不重复的 Key ID")
    if type(ref) is not int or not 1 <= ref <= len(names):
        raise ValueError("reference_frame_id 必须是从 1 开始的本段帧号")
    selected = {r["region_id"]: r for r in request["regions"] if r["frame_id"] == ref}
    for key in keys:
        r = selected.get(key, {})
        if r.get("region_type") != "key" or not r.keys() & TEMPLATE_KEYS:
            raise ValueError(f"主参考帧缺少单个 Direct Key 形状：{key}")


def locate_keys(request: dict, names: list[str], thumbnails: Path, rule: dict) -> dict:
    """Only fill requested gaps. Manual keys always win, including on retry."""
    validate_rule(request, names, rule)
    subject, keys = rule["subject"], rule["keys"]
    ref = rule["reference_frame_id"] - 1
    manifest = load(thumbnails / "manifest.json")["frames"]
    lookup = {f["source"]: f for f in manifest}
    if len(lookup) != len(manifest) or not set(names) <= lookup.keys():
        raise ValueError("无法按 source 唯一确定定位缩略图")
    frames = [lookup[name] for name in names]
    items = {(a["frame_id"], a["region_id"]): a for a in request["regions"]}
    templates = {}
    for key in keys:
        base = normalize_rings(items[ref + 1, key])
        templates[key] = base, _anchor(base, frames[ref]["preview_size"])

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

    reference = {"frame_id": ref + 1, "source": names[ref]}
    result = {"method": "D", "reference": reference, "located": [], "review": [], "retries": []}
    # Always try the same reference first. Only these direct hits can supply a retry.
    direct, failures = {}, {}
    for i in range(len(frames)):
        if i == ref:
            continue
        for key, (base, anchor) in templates.items():
            if (i + 1, key) in items:
                if items[i + 1, key].get("region_type") != "key":
                    raise ValueError(f"{key} 必须是 Key")
                continue
            item, reason = _locate(images, poses, frames, base, anchor, ref, i)
            if reason:
                failures[i, key] = reason
            else:
                direct[i, key] = item
                result["located"].append(item)

    for (i, key), reason in failures.items():
        j = i + 1 if i < ref else i - 1
        row = dict(frame_id=i + 1, source=names[i], region_id=key)
        if (j, key) in direct:
            base = direct[j, key]
            anchor = _anchor(base, frames[j]["preview_size"])
            item, retry_error = _locate(images, poses, frames, base, anchor, j, i)
            via = {"frame_id": j + 1, "source": names[j]}
            result["retries"].append(dict(row, via=via, primary_error=reason, retry_error=retry_error))
            if not retry_error:
                result["located"].append(item)
                continue
            reason = f"主参考：{reason}，相邻帧 {names[j]}：{retry_error}"
        result["review"].append(dict(row, preview_size=frames[i]["preview_size"],
                                     preview=paths[i], reason=reason))
    return result
