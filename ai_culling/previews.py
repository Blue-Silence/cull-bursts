"""Independent, upright JPEG previews in the exact order of an edited list."""

import io
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageOps

from .archives import write_image_zip
from .manifest import Bursts

DEFAULT_MAX_SIDE = 1536


@dataclass(frozen=True)
class Preview:
    index: int
    source: str
    original_size: tuple[int, int]
    orientation: int
    preview_size: tuple[int, int]
    jpeg: bytes = field(repr=False)

    @property
    def filename(self) -> str:
        return f"{self.index:04d}_{Path(self.source).stem}.jpg"

    def metadata(self) -> dict:
        upright = self.original_size
        if self.orientation in (5, 6, 7, 8):
            upright = upright[::-1]
        return {
            "index": self.index,
            "source": self.source,
            "preview": self.filename,
            "original_size": self.original_size,
            "orientation": self.orientation,
            "oriented_size": upright,
            "preview_size": self.preview_size,
        }


def load_preview(root: Path, name: str, max_side: int) -> tuple[Image.Image, tuple[int, int], int]:
    """Decode once at preview scale. The caller may draw overlays before encoding."""
    if max_side < 1:
        raise ValueError("长边必须为正整数")
    root = root.resolve(strict=True)
    source = (root / name).resolve(strict=True)
    if not source.is_relative_to(root):
        raise ValueError(f"{name} 指向照片根目录之外")
    with Image.open(source, formats=["JPEG"]) as image:
        original_size = image.size
        orientation = image.getexif().get(274, 1)
        profile = image.info.get("icc_profile") if image.mode == "RGB" else None
        # Let the JPEG decoder downsample before rotating to limit peak memory.
        image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS, reducing_gap=1.0)
        upright = ImageOps.exif_transpose(image)
        if upright.mode != "RGB":
            upright = upright.convert("RGB")
        # Keep color management, but don't forward EXIF, XMP, GPS or comments.
        upright.info.clear()
        if profile:
            upright.info["icc_profile"] = profile
        return upright, original_size, orientation


def encode_preview(
    image: Image.Image, name: str, index: int, original_size: tuple[int, int], orientation: int
) -> Preview:
    data = io.BytesIO()
    image.save(data, "JPEG", quality=90, subsampling=0, icc_profile=image.info.get("icc_profile"))
    return Preview(index, name, original_size, orientation, image.size, data.getvalue())


def get_burst_previews(
    root: Path,
    groups: Bursts,
    burst_id: int,
    *,
    max_side: int = DEFAULT_MAX_SIDE,
    start: int = 1,
    count: int | None = None,
) -> Iterator[Preview]:
    """Read only the requested slice. All group and frame indices are one-based."""
    if not 1 <= burst_id <= len(groups):
        raise ValueError(f"清单共 {len(groups)} 组，找不到第 {burst_id} 组")
    group = groups[burst_id - 1]
    if not 1 <= start <= len(group):
        raise ValueError(f"第 {burst_id} 组共 {len(group)} 张，起始序号 {start} 超出范围")
    if max_side < 1 or (count is not None and count < 1):
        raise ValueError("长边和张数必须为正整数")

    root = root.resolve(strict=True)
    stop = len(group) if count is None else min(len(group), start - 1 + count)
    for index in range(start, stop + 1):
        name = group[index - 1]
        try:
            image, original_size, orientation = load_preview(root, name, max_side)
            yield encode_preview(image, name, index, original_size, orientation)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
            raise ValueError(f"第 {burst_id} 组第 {index} 张 {name}：{error}") from error


def write_preview_zip(
    destination: Path,
    root: Path,
    groups: Bursts,
    burst_id: int,
    *,
    max_side: int = DEFAULT_MAX_SIDE,
    start: int = 1,
    count: int | None = None,
) -> int:
    """Build the complete archive before creating the output. Return its frame count."""
    if not 1 <= burst_id <= len(groups):
        raise ValueError(f"清单共 {len(groups)} 组，找不到第 {burst_id} 组")
    previews = get_burst_previews(
        root, groups, burst_id, max_side=max_side, start=start, count=count
    )
    header = {
        "burst_id": burst_id,
        "burst_size": len(groups[burst_id - 1]),
        "max_side": max_side,
        "start": start,
    }
    return write_image_zip(destination, header, ((p.filename, p.jpeg, p.metadata()) for p in previews))
