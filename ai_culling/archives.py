"""Shared packaging for per-frame images with an ordered JSON index."""

import json
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from shutil import copyfileobj, copytree
from tempfile import SpooledTemporaryFile, TemporaryDirectory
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


def _write_images(
    write: Callable[[str, bytes], None], header: dict, entries: Iterable[tuple[str, bytes, dict]]
) -> int:
    frames = []
    for name, data, metadata in entries:
        write(name, data)
        frames.append(metadata)
    manifest = {**header, "count": len(frames), "frames": frames}
    write("manifest.json", (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return len(frames)


def write_image_zip(
    destination: Path, header: dict, entries: Iterable[tuple[str, bytes, dict]]
) -> int:
    with new_zip(destination) as archive:
        return _write_images(archive.writestr, header, entries)


@contextmanager
def new_folder(destination: Path) -> Iterator[Path]:
    """Publish the whole folder only after every output succeeded."""
    if destination.exists():
        raise FileExistsError(f"{destination} 已存在，请指定新目录")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent, prefix=".culling-") as tmp:
        folder = Path(tmp) / "output"
        folder.mkdir()
        yield folder
        if destination.exists():
            raise FileExistsError(f"{destination} 已存在，请指定新目录")
        try:
            folder.rename(destination)
        except PermissionError as error:
            # Windows can deny renaming a populated tree even while every
            # file is readable. Retry with a fresh tree, still publishing
            # atomically and never writing into an existing destination.
            if getattr(error, "winerror", None) not in (5, 32) or destination.exists():
                raise
            retry = copytree(folder, Path(tmp) / "retry")
            if destination.exists():
                raise FileExistsError(f"{destination} 已存在，请指定新目录")
            retry.rename(destination)


def write_image_folder(
    destination: Path, header: dict, entries: Iterable[tuple[str, bytes, dict]]
) -> int:
    """Publish a complete directory so photos can be opened without unzipping."""
    with new_folder(destination) as folder:
        def write(name: str, data: bytes) -> None:
            if name != Path(name).name:
                raise ValueError("评分图文件名无效")
            with (folder / name).open("xb") as stream:
                stream.write(data)

        return _write_images(write, header, entries)
