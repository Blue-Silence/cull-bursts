"""Workflow handoff for D. A review file contains only unresolved frame/key pairs."""

import json
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZipFile

from .archives import new_folder, new_zip
from .key_locator import locate_keys, validate_rule
from .polygons import normalize_rings
from .regions import TEMPLATE_KEYS, group_regions, read_region_request, raster_regions
from .workflow_exports import load, save
from .workflow_reference import cache_digest, checkpoint_id, reference_file, resolve_masks


@dataclass
class Located:
    draft: dict
    masks: Path | None
    report: dict
    additions: list[dict]

    def annotate(self, scores: dict) -> None:
        """Attach provenance to scores, never to the geometry consumed by the scorer."""
        report = self.report
        info = scores["key_location"] = {
            "method": "D", "located": len(report["located"]), "reviewed": len(report["review"]),
        }
        if "reference" not in report:  # Existing dual-reference review cache.
            return
        reference = report["reference"]
        rescued = [r for r in report["retries"] if not r["retry_error"]]
        info.update(reference=reference, retried=len(report["retries"]), rescued=len(rescued))
        if "recommendation" in report:
            info["recommendation"] = report["recommendation"]
        rows = {}
        for frame in scores["frames"]:
            n = frame["frame_id"]
            rows[n] = frame["key_location"] = {
                "reference": reference, "is_reference": n == reference["frame_id"], "via": {},
            }
        rows[reference["frame_id"]]["template_keys"] = report["rule"]["keys"]
        for r in rescued:
            rows[r["frame_id"]]["via"][r["region_id"]] = r["via"]
        for r in report.get("decisions", []):
            kind = "absent" if r.get("absent") else "reviewed"
            rows[r["frame_id"]].setdefault(kind, []).append(r["region_id"])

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
        if not shape.keys() <= TEMPLATE_KEYS | {"holes", "union"}:
            raise ValueError("复核仅接受 Direct 选区或 absent 为 true")
        item = dict(fields, region_type="key", **normalize_rings(shape))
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
    weights = checkpoint_id(checkpoint) if sam else None
    # A pre-upgrade review can finish with its original cached results. Never
    # silently pick one of the endpoints for a new request.
    legacy = isinstance(rule, dict) and set(rule) == {"subject", "keys"}
    digest = cache_digest("D1" if legacy else "D2", names, request, weights)
    cache = work / f"keys_{number:04d}_{digest}"
    if not cache.exists():
        validate_rule(draft, names, rule)
        with new_folder(cache) as temp:
            resolved = draft
            if sam:
                resolve_masks(temp / "masks.zip", work, names, draft, checkpoint, segment)
                resolved = read_region_request(temp / "masks.zip")
            report = locate_keys(resolved, names, work / "thumbnails", rule)
            save(temp / "matches.json", report)
            if report["review"]:
                save(temp / "review.json", [
                    {k: row[k] for k in ("source", "frame_id", "region_id", "preview_size")}
                    for row in report["review"]
                ])
    report = load(cache / "matches.json")
    recommendation = reference_file(work, names, request, checkpoint)
    if recommendation.exists():
        report["recommendation"] = load(recommendation)
    additions = report["located"].copy()
    if report["review"]:
        path = cache / "review.json"
        answers = load(path)
        fixes, remaining = _corrections(report["review"], answers)
        if remaining:
            return None, {"burst_id": number, "method": "D", "review_file": str(path),
                          "located": len(additions), "review": remaining,
                          "reference": report.get("reference"), "retries": report.get("retries", [])}
        report["decisions"] = answers
        additions.extend(fixes)
    if "reference" in report:
        # A successful retry should not move the feature to the end of the K labels.
        order = {key: i for i, key in enumerate(rule["keys"])}
        additions.sort(key=lambda r: (r["frame_id"], order[r["region_id"]]))
    report["rule"] = rule
    return Located(draft, cache / "masks.zip" if sam else None, report, additions), None
