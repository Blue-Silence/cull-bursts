"""Expand concise, source-keyed annotations at the workflow boundary."""

import json
from pathlib import Path

from .regions import REGION_TYPES, TEMPLATE_KEYS, validate_request
from .workflow_exports import load


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"标注 JSON 字段重复：{key}")
        result[key] = value
    return result


def _expand(frames, names, thumbnails):
    if not isinstance(frames, dict) or not frames:
        raise ValueError("frames 应为以原片相对路径为键的非空对象")
    if len(set(names)) != len(names) or set(frames) != set(names):
        missing = sorted(set(names) - frames.keys())
        extra = sorted(frames.keys() - set(names))
        raise ValueError(f"frames 必须逐一对应本段原片，不能重复。缺少 {missing}，多出 {extra}")
    entries = load(thumbnails / "manifest.json")["frames"]
    sizes = {f["source"]: f["preview_size"] for f in entries}
    if len(sizes) != len(entries) or not frames.keys() <= sizes.keys():
        raise ValueError("缩略图清单无法唯一对应原片，请重新核对 next")
    regions = []
    for i, source in enumerate(names, 1):
        sections = frames[source]
        if not isinstance(sections, dict) or not sections or sections.keys() - set(REGION_TYPES):
            raise ValueError(f"{source} 只能按 general、key、exclude 提供非空标注")
        seen = set()
        for kind, parts in sections.items():
            if not isinstance(parts, dict) or not parts:
                raise ValueError(f"{source} 的 {kind} 应为以区域 ID 为键的非空对象")
            for rid, shape in parts.items():
                if not rid.strip() or rid in seen:
                    raise ValueError(f"{source} 的区域 ID 为空或重复：{rid}")
                seen.add(rid)
                if (not isinstance(shape, dict) or not shape
                        or shape.keys() - (TEMPLATE_KEYS | {"holes", "union", "sam31"})):
                    raise ValueError(f"{source} 的 {rid} 只填写预览坐标形状或 sam31，不能覆盖本地字段")
                regions.append(dict(frame_id=i, source=source, preview_size=sizes[source],
                                    region_type=kind, region_id=rid, **shape))
    return regions


def read_draft(path: Path, number: int, names: list[str], thumbnails: Path) -> dict:
    """Use current segment order, never object order, paths guessed from basenames or defaults."""
    draft = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)
    if isinstance(draft, dict) and "frames" in draft:
        if "regions" in draft:
            raise ValueError("frames 与 regions 不能同时指定")
        draft.setdefault("burst_id", number)
        draft["regions"] = _expand(draft.pop("frames"), names, thumbnails)
    request = validate_request(draft, workflow=True)
    if request["burst_id"] != number:
        raise ValueError(f"{path.name} 的 burst_id 应为 {number}，请按 next 返回的分段顺序提交")
    return request
