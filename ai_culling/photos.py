"""Shared input formats for batch discovery, metadata and local photo decoding."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from PIL import Image

PHOTO_FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG"}


@contextmanager
def open_photo(path: Path) -> Iterator[Image.Image]:
    """Keep JPEG draft decoding available and guard against silent PNG precision loss."""
    fmt = PHOTO_FORMATS.get(path.suffix.lower())
    if fmt is None:
        raise ValueError(f"只支持 JPEG 和 PNG 照片：{path.name}")
    with path.open("rb") as stream:
        if fmt == "PNG":
            # IHDR follows the 8-byte signature. Bit depth follows width and height.
            # Pillow exposes 16-bit RGB PNGs as RGB even before loading the pixels.
            header = stream.read(25)
            if header.startswith(b"\x89PNG\r\n\x1a\n") and header[24:25] == b"\x10":
                raise ValueError(f"{path.name} 是 16 位 PNG，当前请导出为每通道 8 位 PNG")
            stream.seek(0)
        with Image.open(stream, formats=[fmt]) as image:
            if fmt == "PNG" and getattr(image, "is_animated", False):
                raise ValueError(f"{path.name} 是动画 PNG，请使用单帧照片")
            yield image
