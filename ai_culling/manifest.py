"""Read and write user-editable burst lists without touching any photos."""

from pathlib import Path, PureWindowsPath

Bursts = list[list[str]]


def _relative_jpeg(line: str) -> str:
    path = PureWindowsPath(line)
    if (
        path.anchor
        or ".." in path.parts
        or ":" in line
        or "\x00" in line
        or "\n" in line
        or "\r" in line
        or path.suffix.lower() not in {".jpg", ".jpeg"}
    ):
        raise ValueError(f"需要照片根目录内的 JPEG 相对路径，收到 {line!r}")
    return line.replace("\\", "/")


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
                current.append(_relative_jpeg(line.rstrip("\n")))
            except ValueError as error:
                raise ValueError(f"{source} 第 {number} 行：{error}") from error
    if current:
        groups.append(current)
    return groups


def write_bursts(destination: Path, groups: Bursts) -> None:
    """Create a fresh list. Never replace an existing file, even after a race."""
    if destination.suffix.lower() != ".txt":
        raise ValueError("请使用 .txt 文件保存清单")
    if not groups or not all(groups):
        raise ValueError("不能写入空清单或空组")
    blocks = ["\n".join(_relative_jpeg(name) for name in group) for group in groups]
    with destination.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write("\n\n".join(blocks) + "\n")
