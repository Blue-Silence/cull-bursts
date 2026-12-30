"""Render a union of regions in the upright, full-resolution photo pixel grid."""

import io
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

from .archives import write_image_zip
from .manifest import Bursts
from .regions import Box, Size, get_region_frames


@dataclass(frozen=True)
class Crop:
    index: int
    source: str
    original_size: Size
    orientation: int
    oriented_size: Size
    crop_box: Box
    regions: list[dict]
    png: bytes = field(repr=False)

    @property
    def filename(self) -> str:
        return f"{self.index:04d}_{Path(self.source).stem}.png"

    def metadata(self) -> dict:
        left, top, right, bottom = self.crop_box
        return {
            "index": self.index,
            "source": self.source,
            "crop": self.filename,
            "original_size": self.original_size,
            "orientation": self.orientation,
            "oriented_size": self.oriented_size,
            "crop_box": self.crop_box,
            "crop_size": (right - left, bottom - top),
            "regions": self.regions,
        }


def get_burst_crops(
    root: Path, groups: Bursts, burst_id: int, regions: list[dict], *, key_weights: dict | None = None,
) -> Iterator[Crop]:
    """Encode full-resolution PNGs only when the caller requests a visual check."""
    for frame in get_region_frames(root, groups, burst_id, regions, key_weights=key_weights):
        # Clear hidden RGB as well as alpha outside the requested union.
        canvas = Image.new("RGBA", frame.pixels.size)
        canvas.paste(frame.pixels, (0, 0), frame.masks.general_mask)
        data = io.BytesIO()
        canvas.save(data, "PNG", icc_profile=frame.pixels.info.get("icc_profile"))
        yield Crop(
            frame.index, frame.source, frame.original_size, frame.orientation,
            frame.oriented_size, frame.masks.bounds, frame.masks.regions, data.getvalue(),
        )


def write_crop_zip(
    destination: Path, root: Path, groups: Bursts, burst_id: int, regions: list[dict], *,
    key_weights: dict | None = None,
) -> int:
    crops = get_burst_crops(root, groups, burst_id, regions, key_weights=key_weights)
    header = {"burst_id": burst_id, "box_format": "xyxy_half_open", "space": "oriented_pixels"}
    return write_image_zip(destination, header, ((c.filename, c.png, c.metadata()) for c in crops))
