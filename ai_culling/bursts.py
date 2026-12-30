"""Group photos by shutter time, frame limit and visual similarity."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction
from pathlib import Path

from PIL import ExifTags, Image

from .manifest import Bursts
from .photos import PHOTO_FORMATS, open_photo
from .similarity import DEFAULT_MIN_SIMILARITY, split_by_similarity


@dataclass(frozen=True)
class Capture:
    name: str
    seconds: Fraction
    digits: int


def _ascii(value: object) -> str:
    if isinstance(value, bytes):
        value = value.decode("ascii", errors="replace")
    return value.strip(" \x00") if isinstance(value, str) else ""


def read_capture(file: Path, root: Path) -> Capture:
    """Read the camera clock from EXIF. Never fall back to mtime."""
    with open_photo(file) as image:
        exif = image.getexif()
        # Some exporters put these tags directly in IFD0.
        tags = exif.get_ifd(ExifTags.IFD.Exif)
        date_tag = ExifTags.Base.DateTimeOriginal
        sub_tag = ExifTags.Base.SubsecTimeOriginal
        date = _ascii(tags.get(date_tag, exif.get(date_tag)))
        sub = _ascii(tags.get(sub_tag, exif.get(sub_tag)))

    try:
        clock = datetime.strptime(date, "%Y:%m:%d %H:%M:%S")
    except ValueError as error:
        raise ValueError("缺少或无法解析 DateTimeOriginal") from error

    # SubSecTimeOriginal is a decimal suffix. "05" and "005" are different.
    # Exact arithmetic avoids rounding across a boundary such as 0.55 - 0.05.
    whole = (clock - datetime.min) // timedelta(seconds=1)
    if not (sub.isascii() and sub.isdigit()):
        sub = ""
    fraction = Fraction("0." + sub) if sub else Fraction(0)
    return Capture(file.relative_to(root).as_posix(), whole + fraction, len(sub))


def _name_key(name: str) -> tuple[str, str]:
    return name.casefold(), name


def group_captures(
    captures: list[Capture], max_interval: Fraction, max_frames: int | None,
) -> Bursts:
    """Group by time. Defer the frame cap when visual splits may reset the counter."""
    if max_interval < 0 or (max_frames is not None and max_frames < 1):
        raise ValueError("相邻间隔必须非负，每组至少允许 1 张")
    groups: Bursts = []
    previous = None
    for frame in sorted(captures, key=lambda f: (f.seconds, _name_key(f.name))):
        if (
            previous is None
            or (max_frames is not None and len(groups[-1]) >= max_frames)
            or frame.seconds - previous > max_interval
        ):
            groups.append([])
        groups[-1].append(frame.name)
        previous = frame.seconds
    return groups


def scan_photos(
    root: Path, max_interval: Fraction, max_frames: int, *, recursive: bool = False,
    min_similarity: float | None = DEFAULT_MIN_SIMILARITY,
) -> tuple[Bursts, list[str]]:
    """Pass min_similarity=None to skip the composition comparison."""
    if min_similarity is not None and not 0 <= min_similarity <= 1:
        raise ValueError("相似度阈值必须在 0 到 1 之间")
    photos: list[Capture] = []
    unknown: list[str] = []
    notes: list[str] = []
    seen_times: dict[Fraction, str] = {}
    files = root.rglob("*") if recursive else root.iterdir()
    # Stable scan order also keeps the reference name in tie warnings reproducible.
    for file in sorted(files, key=lambda p: _name_key(p.as_posix())):
        if file.suffix.lower() not in PHOTO_FORMATS or not file.is_file():
            continue
        name = file.relative_to(root).as_posix()
        if file.is_symlink():
            raise ValueError(f"{name} 是符号链接，请改用实际照片目录")
        try:
            capture = read_capture(file, root)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
            notes.append(f"{name}：{error}，已在末尾单列")
            unknown.append(name)
            continue

        if not capture.digits:
            notes.append(f"{name}：缺少有效的 SubSecTimeOriginal，仅用整秒分组")
        elif 0 < max_interval < Fraction(1, 10**capture.digits):
            notes.append(f"{name}：拍摄时间只记录到小数点后 {capture.digits} 位，间隔上限更小")
        first = seen_times.setdefault(capture.seconds, name)
        if first != name:
            notes.append(f"{name} 与 {first} 拍摄时间相同，按相对路径排序")
        photos.append(capture)

    if min_similarity is None or max_frames <= 1:
        groups = group_captures(photos, max_interval, max_frames)
    else:
        timed = group_captures(photos, max_interval, max_frames=None)
        groups = split_by_similarity(root, timed, min_similarity, max_frames, notes)
    groups.extend([name] for name in sorted(unknown, key=_name_key))
    return groups, sorted(notes, key=_name_key)


scan_jpegs = scan_photos  # Original Python API.
