"""Human/Agent recommendations are independent of scoring and of the D template choice."""

import csv
from collections import Counter
from fractions import Fraction
from itertools import groupby
from math import ceil, isfinite

DEFAULT_PICK = 0.25
DEFAULT_RESERVE = 0.5
TIERS = ("pick", "alt", "reserve")


def policy(pick_ratio, reserve_ratio):
    if not (all(type(r) in (float, int) and isfinite(r) for r in (pick_ratio, reserve_ratio))
            and 0 < pick_ratio <= reserve_ratio <= 1):
        raise ValueError("推荐比例须满足 0 < pick_ratio <= reserve_ratio <= 1")
    return dict(pick_ratio=pick_ratio, reserve_ratio=reserve_ratio)


def quota(size, ratios):
    if size < 2:
        return dict.fromkeys(TIERS, 0)
    top, total = (ceil(size * Fraction(str(ratios[key]))) for key in ("pick_ratio", "reserve_ratio"))
    return dict(pick=1, alt=top - 1, reserve=total - top)


def _groups(report):
    for number, members in groupby(report["frames"], lambda f: f.get("subject_group", 1)):
        yield number, list(members)


def _candidate(frame):
    result = {key: frame[key] for key in ("frame_id", "source", "aesthetic_score", "aesthetic_reason",
                                          "weighted_key_score", "ranks", "empty_regions", "key_location")
              if key in frame}
    for kind in ("general", "key"):
        result[kind + "_tenengrad"] = (frame[kind + "_sharpness"] or {}).get("tenengrad")
    result["features"] = {r["region_id"]: round(r["tenengrad"], 2) for r in frame["region_scores"]
                          if r["region_type"] == "key"}
    return result


def context(reports, ratios):
    """Use the scored partition, including any permanent cuts preserved on rework."""
    groups = []
    for report in reports:
        for number, frames in _groups(report):
            if len(frames) > 1:
                groups.append(dict(burst_id=report["burst_id"], subject_group=number,
                                   quota=quota(len(frames), ratios), key_weights=report["key_weights"],
                                   frames=[_candidate(f) for f in frames]))
    return groups


def _checked(row):
    tier, reason = row.get("tier"), row.get("reason")
    if tier not in TIERS or not isinstance(reason, str) or not reason.strip() or not reason.isprintable():
        raise ValueError("每张推荐须有 pick、alt 或 reserve 档位及单行非空理由")
    return dict(tier=tier, reason=reason.strip())


def attach(named, draft, revision, ratios):
    """Bind the Agent's answers to this snapshot only. Never choose or rank on its behalf."""
    if not isinstance(draft, dict) or draft.get("revision") != revision:
        raise ValueError("推荐版本已变化，请核对当前 selection_file")
    rows = draft.get("selections")
    if not isinstance(rows, list):
        raise ValueError("selections 必须是推荐列表")
    seen = set()
    for row in rows:
        if (not isinstance(row, dict) or type(row.get("burst_id")) is not int
                or type(row.get("frame_id")) is not int):
            raise ValueError("推荐须指定整数 burst_id 和 frame_id")
        burst, index = row["burst_id"], row["frame_id"]
        frames = named.get(burst, {}).get("frames", [])
        if not 1 <= index <= len(frames) or frames[index - 1]["source"] != row.get("source"):
            raise ValueError("推荐帧号或 source 与评分不符")
        if (burst, index) in seen:
            raise ValueError("同一帧不能重复推荐")
        seen.add((burst, index))
        frames[index - 1]["selection"] = _checked(row)
    for report in named.values():
        validate(report, ratios)


def validate(report, ratios):
    for _, frames in _groups(report):
        required = quota(len(frames), ratios)
        actual = Counter(_checked(f["selection"])["tier"] for f in frames if "selection" in f)
        if actual != Counter(required):
            raise ValueError(f"{frames[0]['group_name']} 推荐数量不符，应为 {required}，请填写 selection_file 再 publish")


def write_list(path, manifests):
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
        writer.writerow(("group_name", "tier", "source", "preview", "reason"))
        for manifest in manifests.values():
            for name, frames in groupby(manifest["frames"], lambda f: f["group_name"]):
                selected = (f for f in frames if "selection" in f)
                for frame in sorted(selected, key=lambda f: TIERS.index(f["selection"]["tier"])):
                    choice = frame["selection"]
                    writer.writerow((name, choice["tier"], frame["source"], frame["preview"], choice["reason"]))
