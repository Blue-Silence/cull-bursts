"""Compare coarse, upright compositions independently of native-pixel sharpness."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from .manifest import Bursts
from .photos import open_photo

# Leave subtle pose changes for review of the individual previews.
DEFAULT_MIN_SIMILARITY = 0.80
SIZE = (96, 64)


def blurred_thumbnail(path: Path) -> np.ndarray:
    """Use reduced decoding when available before resizing and blurring."""
    with open_photo(path) as image:
        if image.format == "JPEG":
            image.draft("L", SIZE)
        ImageOps.exif_transpose(image, in_place=True)
        gray = image if image.mode == "L" else image.convert("L")
        small = cv2.resize(np.asarray(gray), SIZE, interpolation=cv2.INTER_AREA)
    return cv2.GaussianBlur(small.astype(np.float32), (11, 11), 1.5)


def composition_similarity(earlier: np.ndarray, later: np.ndarray) -> float:
    """Best normalized correlation within ±3 columns and ±2 rows of the earlier frame."""
    template = earlier[2:-2, 3:-3]
    # A constant template can match every scene with a coefficient of 1.
    if template.std() < 1:
        if later.std() >= 1:
            return 0.0
        return 1.0 - abs(float(template.mean()) - float(later.mean())) / 255
    matches = cv2.matchTemplate(later, template, cv2.TM_CCOEFF_NORMED)
    return float(matches.max())


def split_by_similarity(
    root: Path, timed: Bursts, threshold: float, max_frames: int, notes: list[str],
) -> Bursts:
    """Decode concurrently but always make grouping decisions in shutter order."""
    def thumbnail(name: str) -> np.ndarray | None:
        try:
            return blurred_thumbnail(root / name)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError, cv2.error) as error:
            notes.append(f"{name}：无法解码相似度缩略图，已按拍摄顺序单列（{error}）")
            return None

    def thumbnails(names: list[str]) -> Iterator[np.ndarray | None]:
        # Bound the decode queue even if a long sequence has no time gaps.
        for start in range(0, len(names), 16):
            yield from pool.map(thumbnail, names[start:start + 16])

    groups: Bursts = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for names in timed:
            if len(names) == 1:
                groups.append(names)
                continue
            current: list[np.ndarray] = []
            for name, image in zip(names, thumbnails(names), strict=True):
                if image is None:
                    groups.append([name])
                    current.clear()
                    continue
                # Checking only the previous frame would miss gradual changes of view.
                if (not current or len(current) >= max_frames
                        or any(composition_similarity(old, image) <= threshold for old in current)):
                    groups.append([])
                    current.clear()
                groups[-1].append(name)
                current.append(image)
    return groups
