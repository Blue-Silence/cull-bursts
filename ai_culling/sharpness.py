"""Native-pixel focus measures. Filter once, then pool over the requested masks."""

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .aesthetics import attach_reviews, read_reviews
from .manifest import Bursts
from .rankings import with_rankings
from .regions import Box, RegionFrame, get_region_frames
from .subjects import DEFAULT_SUBJECT_SIMILARITY, split_subjects, subject_view

REBLUR_SIZE = 11
# A directional box filter followed by a 3x3 Sobel operator.
PADDING = REBLUR_SIZE // 2 + 1


@dataclass(frozen=True)
class _Area:
    box: Box
    mask: np.ndarray | None = None

    def view(self, plane: np.ndarray) -> np.ndarray:
        x0, y0, x1, y1 = self.box
        return plane[y0:y1, x0:x1]

    def pixels(self) -> int:
        if self.mask is not None:
            return cv2.countNonZero(self.mask)
        x0, y0, x1, y1 = self.box
        return (x1 - x0) * (y1 - y0)

    def mean(self, plane: np.ndarray) -> float:
        return cv2.mean(self.view(plane), mask=self.mask)[0]

    def variance(self, plane: np.ndarray) -> float:
        _, std = cv2.meanStdDev(self.view(plane), mask=self.mask)
        return float(std[0, 0]) ** 2


def _gradient(gray: np.ndarray, dx: int, dy: int) -> np.ndarray:
    return cv2.Sobel(gray, cv2.CV_32F, dx, dy, borderType=cv2.BORDER_REFLECT)


def subject_tenengrad(root: Path, groups: Bursts, burst_id: int, regions: list[dict]) -> list[dict]:
    """First pass on the designated General and its exclusions, without any Key spill."""
    rows = []
    for frame in get_region_frames(root, groups, burst_id, regions, padding=1):
        mask = frame.masks.subject_mask()
        if mask is None:
            raise ValueError(f"{frame.source} 缺少有效的参考主体")
        area = _Area((0, 0, *frame.pixels.size), np.asarray(mask))
        gray = cv2.cvtColor(np.asarray(frame.pixels), cv2.COLOR_RGB2GRAY)
        energy = 0.0
        for axis in ((1, 0), (0, 1)):
            gradient = _gradient(gray, *axis)
            cv2.multiply(gradient, gradient, dst=gradient)
            energy += area.mean(gradient)
            del gradient
        rows.append(dict(frame_id=frame.index, source=frame.source, tenengrad=energy))
    return rows


def _direction(
    gray: np.ndarray, areas: list[_Area], dx: int, dy: int
) -> tuple[list[float], list[float | None]]:
    """Mean squared gradient and fractional gradient loss per area along one axis."""
    before = _gradient(gray, dx, dy)
    np.abs(before, out=before)
    squared = cv2.multiply(before, before)
    energy = [area.mean(squared) for area in areas]
    del squared

    # Crété et al. reblur, with the pooling domain supplied by the caller.
    # Keep box sums unnormalized and scale both gradients equally. This avoids
    # rounding an 11-sample average back to 8 bits, even on very faint edges.
    kernel = (REBLUR_SIZE, 1) if dx else (1, REBLUR_SIZE)
    box = cv2.boxFilter(gray, cv2.CV_32F, kernel, normalize=False, borderType=cv2.BORDER_REFLECT)
    loss = cv2.Sobel(box, cv2.CV_32F, dx, dy, borderType=cv2.BORDER_REFLECT)
    del box
    np.abs(loss, out=loss)
    before *= REBLUR_SIZE
    np.subtract(before, loss, out=loss)
    np.maximum(loss, 0, out=loss)
    losses = []
    for area in areas:
        original = area.mean(before)
        losses.append(area.mean(loss) / original if original else None)
    return energy, losses


def _measure(gray: np.ndarray, areas: list[_Area]) -> list[dict]:
    lap = cv2.Laplacian(gray, cv2.CV_32F, ksize=1, borderType=cv2.BORDER_REFLECT)
    variances = [area.variance(lap) for area in areas]
    del lap
    ex, loss_x = _direction(gray, areas, 1, 0)
    ey, loss_y = _direction(gray, areas, 0, 1)
    results = []
    for i, area in enumerate(areas):
        # 1 - maximum directional blur. An axis without edges provides no evidence.
        valid = [loss for loss in (loss_x[i], loss_y[i]) if loss is not None]
        results.append({
            "pixels": area.pixels(),
            "tenengrad": ex[i] + ey[i],
            "laplacian_variance": variances[i],
            "reblur_sharpness": min(valid, default=None),
        })
    return results


def _score_frame(frame: RegionFrame) -> dict:
    masks = frame.masks
    gray = cv2.cvtColor(np.asarray(frame.pixels), cv2.COLOR_RGB2GRAY)
    window = (0, 0, *frame.pixels.size)
    unions = {}
    if masks.has_general:
        unions["general"] = _Area(window, np.asarray(masks.general_mask))
    if masks.has_key:
        unions["key"] = _Area(window, np.asarray(masks.key_mask))
    regions = []
    for record in masks.regions:
        detail = masks.detail_masks.get(record["region_id"])
        regions.append(_Area(record["local_box"], None if detail is None else np.asarray(detail)))
    scores = _measure(gray, [*unions.values(), *regions])
    totals = dict(zip(unions, scores[:len(unions)], strict=True))
    details = scores[len(unions):]
    row = {
        "frame_id": frame.index,
        "source": frame.source,
        "general_sharpness": totals.get("general"),
        "key_sharpness": totals.get("key"),
        "key_outside_general_pixels": masks.key_outside_general_pixels,
        "region_scores": [
            {
                "region_id": record["region_id"],
                "region_type": record["region_type"],
                "source_box": list(record["source_box"]),
                "clipped": record["clipped"],
                **score,
            }
            for record, score in zip(masks.regions, details, strict=True)
        ],
    }
    if masks.exclusion_ids:
        row.update(exclusion_ids=masks.exclusion_ids, empty_regions=masks.empty_regions)
    return row


def score_burst(
    root: Path, groups: Bursts, burst_id: int, regions: list[dict], *, key_weights: dict | None = None,
    min_subject_similarity: float | None = DEFAULT_SUBJECT_SIMILARITY,
    aesthetics: Path | None = None,
) -> dict:
    """Read each frame once, then normalize and rank only within its final group."""
    if min_subject_similarity is not None and not 0 <= min_subject_similarity <= 1:
        raise ValueError("主体相似度阈值必须在 0 到 1 之间")
    reviews = read_reviews(root, aesthetics)
    frames = get_region_frames(root, groups, burst_id, regions, padding=PADDING, key_weights=key_weights)
    rows, views = [], []
    for frame in frames:
        if min_subject_similarity is not None:
            views.append(subject_view(frame))
        rows.append(_score_frame(frame))
    report = {
        "burst_id": burst_id,
        "method": "masked_sharpness_v1",
        "reblur_size": REBLUR_SIZE,
        "higher_is_sharper": True,
        "frames": rows,
    }
    if min_subject_similarity is not None:
        report["subject_split"] = split_subjects(rows, views, min_subject_similarity)
    report = attach_reviews(report, reviews, explicit=aesthetics is not None)
    return with_rankings(report, key_weights)
