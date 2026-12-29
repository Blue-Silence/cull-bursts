"""Independent, upright JPEG previews in the exact order of an edited list."""

import io
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from shutil import copyfileobj
from tempfile import SpooledTemporaryFile
from zipfile import ZIP_STORED, ZipFile

from PIL import Image, ImageOps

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


def _render(root: Path, name: str, index: int, max_side: int) -> Preview:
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
        data = io.BytesIO()
        upright.save(data, "JPEG", quality=90, subsampling=0, icc_profile=profile)
        return Preview(index, name, original_size, orientation, upright.size, data.getvalue())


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
            yield _render(root, name, index, max_side)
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
    if destination.suffix.lower() != ".zip":
        raise ValueError("单组输出文件须使用 .zip 扩展名")
    if destination.exists():
        raise FileExistsError(f"{destination} 已存在，请用 -o 指定新路径")

    frames = []
    previews = get_burst_previews(
        root, groups, burst_id, max_side=max_side, start=start, count=count
    )
    with SpooledTemporaryFile(max_size=16 * 1024 * 1024) as buffer:
        with ZipFile(buffer, "w", compression=ZIP_STORED) as archive:
            for preview in previews:
                archive.writestr(preview.filename, preview.jpeg)
                frames.append(preview.metadata())
            manifest = {
                "burst_id": burst_id,
                "burst_size": len(groups[burst_id - 1]),
                "max_side": max_side,
                "start": start,
                "count": len(frames),
                "frames": frames,
            }
            archive.writestr(
                "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
            )
        buffer.seek(0)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as output:
            copyfileobj(buffer, output)
    return len(frames)
