"""First-pass aesthetic judgments, keyed by original relative photo path."""

import json
from collections.abc import Iterable
from pathlib import Path

from .manifest import relative_photo

DEFAULT_FILE = "aesthetics.json"


def write_template(path: Path, names: Iterable[str]) -> None:
    """One editable entry per source, even when a hand-edited list repeats it."""
    frames = [{"source": name, "aesthetic_score": None, "aesthetic_reason": ""}
              for name in dict.fromkeys(map(relative_photo, names))]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump({"frames": frames}, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def validate_review(row: dict) -> None:
    value = row.get("aesthetic_score")
    if value is not None and (type(value) not in (float, int) or not 0 <= value <= 100):
        raise ValueError(f"{row['source']} 的 aesthetic_score 须为 0–100 的数值或 null")
    if not isinstance(row.get("aesthetic_reason", ""), str):
        raise ValueError(f"{row['source']} 的 aesthetic_reason 须为文字")


def read_reviews(root: Path, path: Path | None = None) -> dict[str, dict]:
    if path is None:
        path = root / DEFAULT_FILE
        if not path.exists():
            return {}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("frames"), list):
        raise ValueError("美学评分文件需要 frames 列表")
    reviews = {}
    for index, row in enumerate(data["frames"], 1):
        if (not isinstance(row, dict) or not isinstance(row.get("source"), str)
                or "aesthetic_score" not in row):
            raise ValueError(f"美学评分第 {index} 条需要 source 和 aesthetic_score")
        name = relative_photo(row["source"])
        if name in reviews:
            raise ValueError(f"美学评分的原片路径重复：{name}")
        validate_review(row)
        reviews[name] = {"aesthetic_score": row["aesthetic_score"],
                         "aesthetic_reason": row.get("aesthetic_reason", "").strip()}
    return reviews


def attach_reviews(report: dict, reviews: dict[str, dict], *, explicit: bool = False) -> dict:
    """Apply only matching rows. Keep saved judgments for photos absent from an update."""
    frames = report["frames"]
    if not any(f["source"] in reviews for f in frames):
        if explicit:
            raise ValueError("美学评分表与本次请求没有匹配的原片路径，请核对 source")
        return report
    return {**report, "frames": [{**f, **reviews.get(f["source"], {})} for f in frames]}


def score_text(value: float | None) -> str:
    if value is None:
        return "--"
    return f"{value:.2f}".rstrip("0").rstrip(".") + "/100"
