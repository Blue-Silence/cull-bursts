"""Workflow handoff for D. A review file contains only unresolved frame/key pairs."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZipFile

from .archives import new_folder, new_zip
from .key_locator import locate_keys
from .regions import group_regions, read_region_request, raster_regions
from .workflow_exports import load, save


@dataclass
class Located:
    draft: dict
    masks: Path | None
    report: dict
    additions: list[dict]

    def snapshot(self, folder: Path, number: int) -> Path:
        """Snapshot the resolved geometry, never an editable review or an unresolved candidate."""
        path = folder / f"regions_{number:04d}.json"
        save(folder / f"key_matches_{number:04d}.json", self.report)
        save(path, {**self.draft, "regions": self.draft["regions"] + self.additions})
        if not self.masks:
            return path
        path = path.with_suffix(".zip")
        with ZipFile(self.masks) as source, new_zip(path) as target:
            request = json.loads(source.read("regions.json"))
            for r in request["regions"]:
                if "mask" in r:
                    file = r["mask"]["file"]
                    target.writestr(file, source.read(file))
            request["regions"].extend(self.additions)
            target.writestr("regions.json", json.dumps(request, ensure_ascii=False, allow_nan=False))
        return path


def _corrections(rows, answers):
    if not isinstance(answers, list) or len(rows) != len(answers):
        raise ValueError("复核清单请保留全部条目，逐项补框或标为不可见")
    additions, unresolved = [], []
    for row, answer in zip(rows, answers, strict=True):
        fields = {k: row[k] for k in ("frame_id", "source", "region_id", "preview_size")}
        if not isinstance(answer, dict) or any(answer.get(k) != v for k, v in fields.items()):
            raise ValueError("复核条目的顺序、照片、帧号、区域 ID 和缩略图尺寸不可改变")
        shape = {k: v for k, v in answer.items() if k not in fields}
        if not shape:
            unresolved.append(row)
            continue
        if set(shape) == {"absent"} and shape["absent"] is True:
            continue
        if not shape.keys() <= {"box", "polygon", "holes", "union"}:
            raise ValueError("复核仅接受 Direct 选区或 absent 为 true")
        item = dict(fields, region_type="key", **shape)
        records, _ = raster_regions([item], tuple(fields["preview_size"]))
        if records[0]["clipped"]:
            raise ValueError("复核框超出缩略图")
        additions.append(item)
    return additions, unresolved


def prepare_keys(work, groups, number, request, checkpoint, segment):
    """Reuse inference and accepted matches on resubmission of the same unmodified draft."""
    draft = request.copy()
    rule = draft.pop("locate_keys")
    if draft["burst_id"] != number:
        raise ValueError(f"定位草稿的 burst_id 应为 {number}")
    list(group_regions(groups, **draft, allow_sam31=True))
    if not all(r.get("source") for r in draft["regions"]):
        raise ValueError("定位需要每个区域的 source")
    names = groups[number-1]
    sam = any("sam31" in r for r in draft["regions"])
    weights = None
    if sam and checkpoint:
        weights = [str(checkpoint.resolve())]
        if checkpoint.is_file():
            stat = checkpoint.stat()
            weights.extend((stat.st_size, stat.st_mtime_ns))
    data = json.dumps(["D1", names, request, weights], ensure_ascii=False, sort_keys=True, allow_nan=False)
    digest = hashlib.sha256(data.encode("utf-8")).hexdigest()[:24]
    cache = work / f"keys_{number:04d}_{digest}"
    if not cache.exists():
        with new_folder(cache) as temp:
            resolved = draft
            if sam:
                segment(temp / "masks.zip", draft)
                resolved = read_region_request(temp / "masks.zip")
            report = locate_keys(resolved, names, work / "thumbnails", rule)
            save(temp / "matches.json", report)
            if report["review"]:
                save(temp / "review.json", [
                    {k: row[k] for k in ("source", "frame_id", "region_id", "preview_size")}
                    for row in report["review"]
                ])
    report = load(cache / "matches.json")
    additions = report["located"].copy()
    if report["review"]:
        path = cache / "review.json"
        answers = load(path)
        fixes, remaining = _corrections(report["review"], answers)
        if remaining:
            return None, {"burst_id": number, "method": "D", "review_file": str(path),
                          "located": len(additions), "review": remaining}
        report["decisions"] = answers
        additions.extend(fixes)
    report["rule"] = rule
    return Located(draft, cache / "masks.zip" if sam else None, report, additions), None
