"""Upright thumbnails and full-resolution review copies in edited list order."""

import io
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path

from PIL import Image, ImageOps, PngImagePlugin

from .archives import write_image_zip
from .manifest import Bursts
from .photos import PHOTO_FORMATS, open_photo
from .score_metadata import ScoreMetadata

DEFAULT_MAX_SIDE = 1536
REVIEW_QUALITY = 100
THUMBNAIL_QUALITY = 90
# Each JPEG APP1 segment reserves two bytes for the length and its own identifier.
MAX_JPEG_TIFF_BYTES = 65533 - len(b"Exif\0\0")
MAX_JPEG_XMP_BYTES = 65533 - len(b"http://ns.adobe.com/xap/1.0/\0")


def review_filenames(frames: Iterable[tuple[str, str]], fmt: str) -> Iterator[str]:
    """Keep basenames per output folder, reserving real names before handling collisions."""
    fmt = fmt.upper()
    targets = []
    owners = {}
    for i, (folder, source) in enumerate(frames):
        path = Path(source)
        converted = PHOTO_FORMATS.get(path.suffix.lower()) != fmt
        if converted:
            path = path.with_suffix(".png" if fmt == "PNG" else ".jpg")
        key = (folder, path.name.casefold())
        # Give the original spelling priority over a converted file of the same stem.
        if key not in owners or (not converted and owners[key][0]):
            owners[key] = (converted, i)
        targets.append((key, path))
    reserved = set(owners)
    for i, (key, path) in enumerate(targets):
        if owners[key][1] == i:
            yield path.name
            continue
        for n in count(2):
            name = f"{path.stem}__{n}{path.suffix}"
            candidate = (key[0], name.casefold())
            if candidate not in reserved:
                reserved.add(candidate)
                yield name
                break


@dataclass(frozen=True)
class Preview:
    index: int
    source: str
    original_size: tuple[int, int]
    orientation: int
    preview_size: tuple[int, int]
    data: bytes = field(repr=False)
    format: str = "JPEG"
    review_name: str | None = None

    @property
    def jpeg(self) -> bytes:
        """Original preview API. Never pass PNG bytes to a JPEG consumer."""
        if self.format != "JPEG":
            raise ValueError("该图片是 PNG，请使用 .data")
        return self.data

    @property
    def filename(self) -> str:
        if self.review_name is not None:
            return self.review_name
        ext = "png" if self.format == "PNG" else "jpg"
        return f"{self.index:04d}_{Path(self.source).stem}.{ext}"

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


def load_preview(root: Path, name: str, max_side: int | None) -> tuple[Image.Image, tuple[int, int], int]:
    """Decode an upright photo. A native review copy bypasses thumbnailing altogether."""
    if max_side is not None and max_side < 1:
        raise ValueError("长边必须为正整数")
    root = root.resolve(strict=True)
    source = (root / name).resolve(strict=True)
    if not source.is_relative_to(root):
        raise ValueError(f"{name} 指向照片根目录之外")
    with open_photo(source) as image:
        original_size = image.size
        orientation = image.getexif().get(274, 1)
        profile = image.info.get("icc_profile") if image.mode in ("RGB", "RGBA") else None
        source_exif = image.info.get("exif") if max_side is None else None
        # Let the JPEG decoder downsample before rotating to limit peak memory.
        if max_side is not None:
            image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS, reducing_gap=1.0)
        upright = ImageOps.exif_transpose(image)
        if upright.mode != "RGB":
            upright = upright.convert("RGB")
        # Carry the original TIFF only to the full-size review metadata builder.
        # The raster is already upright. Do not reapply the input orientation.
        upright.info.clear()
        if source_exif:
            upright.info["source_exif"] = source_exif
        if profile:
            upright.info["icc_profile"] = profile
        return upright, original_size, orientation


def encode_preview(
    image: Image.Image, name: str, index: int, original_size: tuple[int, int], orientation: int,
    *, metadata: ScoreMetadata | None = None, preview_format: str = "JPEG", review_name: str | None = None,
) -> Preview:
    data = io.BytesIO()
    fmt = preview_format.upper()
    profile = image.info.get("icc_profile")
    if fmt == "PNG":
        info = PngImagePlugin.PngInfo()
        if metadata:
            info.add_itxt("XML:com.adobe.xmp", metadata.xmp.decode("utf-8"))
        image.save(data, "PNG", compress_level=2, exif=metadata.exif if metadata else b"",
                   pnginfo=info, icc_profile=profile)
    elif fmt == "JPEG":
        if metadata and len(metadata.exif) > MAX_JPEG_TIFF_BYTES:
            raise ValueError("评分 EXIF 超出 JPEG 容量，请用 --format png 保留完整评分")
        if metadata and len(metadata.xmp) > MAX_JPEG_XMP_BYTES:
            raise ValueError("评分 XMP 超出 JPEG 容量，请用 --format png 保留完整评分")
        exif = b"Exif\0\0" + metadata.exif if metadata else b""
        quality = REVIEW_QUALITY if metadata else THUMBNAIL_QUALITY
        image.save(data, "JPEG", quality=quality, subsampling=0, exif=exif,
                   xmp=metadata.xmp if metadata else b"", icc_profile=profile)
    else:
        raise ValueError("图片格式须为 JPEG 或 PNG")
    if metadata:
        # Check headers only. Older Pillow releases can silently ignore xmp=.
        with Image.open(data) as saved:
            if saved.info.get("xmp") != metadata.xmp:
                raise ValueError("评分图缺少完整 XMP，请确认已安装 Pillow>=11.0")
    return Preview(index, name, original_size, orientation, image.size, data.getvalue(), fmt, review_name)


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
