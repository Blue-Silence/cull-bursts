"""Compare annotated subjects within one burst, keeping the original frame IDs."""

from dataclasses import dataclass

import cv2
import numpy as np

from .manifest import Bursts
from .regions import RegionFrame

DEFAULT_SUBJECT_SIMILARITY = 0.80
_SIDE = 96
_SHIFT = 3


@dataclass(frozen=True)
class SubjectView:
    mask: np.ndarray
    gray: np.ndarray
    area: float


def _comparison_box(alpha: np.ndarray) -> tuple[int, int, int, int]:
    """Limit the influence of sparse mask extremities on centering and scale."""
    def extent(axis):
        mass = alpha.sum(axis=axis, dtype=np.float64).cumsum()
        lo, hi = np.searchsorted(mass, mass[-1] * np.array([0.02, 0.98]))
        return int(lo), int(hi) + 1

    left, right = extent(0)
    top, bottom = extent(1)
    margin = round(0.10 * max(right - left, bottom - top))
    h, w = alpha.shape
    return (max(0, left - margin), max(0, top - margin),
            min(w, right + margin), min(h, bottom + margin))


def subject_view(frame: RegionFrame) -> SubjectView | None:
    """Center the explicit General union at a common scale without stretching it."""
    mask = frame.masks.subject_mask()
    if mask is None:
        return None
    box = mask.getbbox()
    if box is None:
        raise ValueError(f"{frame.source} 的整体区域为空")
    # A few disconnected pixels or a partially detected blade can move the
    # tight bounds substantially. Only adjust the comparison window for a
    # segmented subject. Preserve explicit Direct shapes and native masks.
    general = [r for r in frame.masks.regions if r["region_type"] == "general"]
    if len(general) == 1 and "mask" in general[0]["input"]:
        l, t, r, b = _comparison_box(np.asarray(mask.crop(box)))
        box = (box[0] + l, box[1] + t, box[0] + r, box[1] + b)
    w, h = box[2] - box[0], box[3] - box[1]
    scale = _SIDE / max(w, h)
    size = max(1, round(w * scale)), max(1, round(h * scale))
    alpha = np.asarray(mask.crop(box))
    gray = np.asarray(frame.pixels.crop(box).convert("L"))
    # Mask before any filtering so holes, gaps and other background cannot bleed in.
    selected = cv2.bitwise_and(gray, gray, mask=alpha)
    side = _SIDE + 2 * _SHIFT
    x, y = (side - size[0]) // 2, (side - size[1]) // 2

    def fit(values):
        small = cv2.resize(values.astype(np.float32), size, interpolation=cv2.INTER_AREA)
        canvas = np.zeros((side, side), np.float32)
        canvas[y:y + size[1], x:x + size[0]] = small
        return canvas

    coverage = fit(alpha) / 255
    # Normalize by mask support, rather than treating transparent pixels as black detail.
    support = cv2.GaussianBlur(coverage, (11, 11), 1.5)
    intensity = cv2.GaussianBlur(fit(selected), (11, 11), 1.5)
    intensity /= np.maximum(support, 1e-8)
    return SubjectView(coverage, intensity, float(coverage.sum()))


def _content(a: np.ndarray, b: np.ndarray, weights: np.ndarray, mass: float) -> float:
    """Luminance and contrast/structure terms of SSIM over one weighted overlap."""
    x, y = float((weights * a).sum()) / mass, float((weights * b).sum()) / mass
    u, v = a - x, b - y
    variance = float((weights * (u * u + v * v)).sum()) / mass
    covariance = float((weights * u * v).sum()) / mass
    brightness = (2 * x * y + 6.5025) / (x * x + y * y + 6.5025)
    structure = (2 * covariance + 58.5225) / (variance + 58.5225)
    return max(0.0, min(1.0, brightness * structure))


def subject_similarity(a: SubjectView, b: SubjectView) -> dict:
    """Compare silhouette and internal detail at the same small translation."""
    inner = np.s_[_SHIFT:-_SHIFT, _SHIFT:-_SHIFT]
    mask, gray = a.mask[inner], a.gray[inner]
    best = {"score": 0.0, "shape": 0.0, "content": 0.0}
    for y in range(2 * _SHIFT + 1):
        for x in range(2 * _SHIFT + 1):
            patch = np.s_[y:y + _SIDE, x:x + _SIDE]
            common = np.minimum(mask, b.mask[patch])
            overlap = float(common.sum())
            if not overlap:
                continue
            shape = min(1.0, overlap / (a.area + b.area - overlap))
            if shape < best["score"]:
                continue
            content = _content(gray, b.gray[patch], common, overlap)
            score = min(shape, content)
            if (score, shape) > (best["score"], best["shape"]):
                best = {"score": score, "shape": shape, "content": content}
    return best


def split_subjects(frames: list[dict], views: list[SubjectView | None], threshold: float) -> dict:
    """Mark cuts only within this request. Never infer a subject from Key alone."""
    missing = [f["frame_id"] for f, v in zip(frames, views, strict=True) if v is None]
    if missing:
        return {"threshold": threshold, "missing_general": missing}
    current = []
    group = 1
    for frame, view in zip(frames, views, strict=True):
        if current:
            comparisons = ({"reference_frame_id": i, **subject_similarity(old, view)}
                           for i, old in current)
            weakest = min(comparisons, key=lambda pair: pair["score"])
            frame["subject_match"] = weakest
            if weakest["score"] <= threshold:
                current.clear()
                group += 1
        frame["subject_group"] = group
        current.append((frame["frame_id"], view))
    return {"threshold": threshold, "count": group}


def split_burst(source: list[str], scores: dict) -> Bursts:
    """Insert boundaries before the first original frame of each new subgroup."""
    starts = [0] + [g["frame_ids"][0] - 1 for g in scores.get("subject_groups", [])[1:]]
    return [source[a:b] for a, b in zip(starts, starts[1:] + [len(source)], strict=True)]


def refined_bursts(groups: Bursts, scores: dict) -> Bursts:
    index = scores["burst_id"] - 1
    return groups[:index] + split_burst(groups[index], scores) + groups[index + 1:]
