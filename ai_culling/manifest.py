"""Read and write user-editable burst lists without touching any photos."""

import json
import re
import secrets
from datetime import date
from pathlib import Path, PureWindowsPath

from .photos import PHOTO_FORMATS

Bursts = list[list[str]]


def new_batch_id() -> str:
    return f"{date.today():%y%m%d}-{secrets.randbelow(1000):03d}"


def validate_batch_id(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{6}-[0-9]{3}|[0-9]{8}-[0-9]{6}", value):
        raise ValueError("batch_id 应为 YYMMDD 加连字符和三位数字")
    day = value.split("-")[0]
    year = int(day[:-4]) + (2000 if len(day) == 6 else 0)
    date(year, int(day[-4:-2]), int(day[-2:]))
    return value


def group_name(batch_id: str, serial: int, version: int = 0, piece: int = 0) -> str:
    """Short display names even for legacy batches. Compare the full IDs on input."""
    day, token = validate_batch_id(batch_id).split("-")
    if type(serial) is not int or serial < 1:
        raise ValueError("最终组号必须为正整数")
    if (type(version) is not int or version < 0 or type(piece) is not int or piece < 0
            or (piece and not version)):
        raise ValueError("返工版本及分段号无效")
    name = f"{day[-6:]}-{token[-3:]}-{serial:04d}"
    if version:
        name += f"-R{version}"
    if piece:
        name += f"-{piece:02d}"
    return name


def read_batch_id(source: Path) -> str | None:
    """Legacy and hand-written lists have no batch metadata."""
    path = source.with_suffix(".batch.json")
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    return validate_batch_id(data.get("batch_id") if isinstance(data, dict) else None)


def relative_photo(line: str) -> str:
    path = PureWindowsPath(line)
    if (
        path.anchor
        or ".." in path.parts
        or ":" in line
        or "\x00" in line
        or "\n" in line
        or "\r" in line
        or path.suffix.lower() not in PHOTO_FORMATS
    ):
        raise ValueError(f"需要照片根目录内的 JPEG 或 PNG 相对路径，收到 {line!r}")
    return line.replace("\\", "/")


relative_jpeg = relative_photo  # Original Python API.


def read_bursts(source: Path) -> Bursts:
    """Keep manual order and boundaries, including singletons and repeated paths."""
    groups: Bursts = []
    current: list[str] = []
    with source.open(encoding="utf-8-sig") as stream:
        for number, line in enumerate(stream, start=1):
            if not line.strip():
                if current:
                    groups.append(current)
                    current = []
                continue
            try:
                current.append(relative_photo(line.rstrip("\n")))
            except ValueError as error:
                raise ValueError(f"{source} 第 {number} 行：{error}") from error
    if current:
        groups.append(current)
    return groups


def write_bursts(destination: Path, groups: Bursts, *, batch_id: str | None = None) -> None:
    """Create a fresh list. Never replace an existing file, even after a race."""
    if destination.suffix.lower() != ".txt":
        raise ValueError("请使用 .txt 文件保存清单")
    if not groups or not all(groups):
        raise ValueError("不能写入空清单或空组")
    if batch_id is not None:
        validate_batch_id(batch_id)
    blocks = ["\n".join(relative_photo(name) for name in group) for group in groups]
    with destination.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write("\n\n".join(blocks) + "\n")
    if batch_id is not None:
        try:
            with destination.with_suffix(".batch.json").open("x", encoding="utf-8") as meta:
                meta.write(json.dumps({"batch_id": batch_id}) + "\n")
        except OSError:
            destination.unlink()
            raise
