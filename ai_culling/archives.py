"""Shared packaging for per-frame images with an ordered JSON index."""

import json
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from shutil import copyfileobj
from tempfile import SpooledTemporaryFile
from zipfile import ZIP_STORED, ZipFile


@contextmanager
def new_zip(destination: Path) -> Iterator[ZipFile]:
    """Publish only a finished archive, spilling larger batches to disk."""
    if destination.suffix.lower() != ".zip":
        raise ValueError("单组输出文件须使用 .zip 扩展名")
    if destination.exists():
        raise FileExistsError(f"{destination} 已存在，请用 -o 指定新路径")

    with SpooledTemporaryFile(max_size=16 * 1024 * 1024) as buffer:
        with ZipFile(buffer, "w", compression=ZIP_STORED) as archive:
            yield archive
        buffer.seek(0)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as output:
            copyfileobj(buffer, output)


def write_image_zip(
    destination: Path, header: dict, entries: Iterable[tuple[str, bytes, dict]]
) -> int:
    frames = []
    with new_zip(destination) as archive:
        for name, data, metadata in entries:
            archive.writestr(name, data)
            frames.append(metadata)
        manifest = {**header, "count": len(frames), "frames": frames}
        archive.writestr(
            "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        )
    return len(frames)
