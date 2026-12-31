"""Burst-relative scores and independent competition ranks for the requested frames."""

from itertools import groupby
from math import fsum, isfinite

from .aesthetics import validate_review


def rank_text(rank: dict | None) -> str:
    return f"#{rank['rank']}/{rank['count']}" if rank is not None else "--"


def competition_ranks(values: list[float | None]) -> list[dict | None]:
    """Highest first. Ties share their place (1, 1, 3). Missing values do not compete."""
    ordered = sorted((v for v in values if v is not None), reverse=True)
    positions = {}
    for place, value in enumerate(ordered, 1):
        if not isfinite(value) or value < 0:
            raise ValueError("排名需要有限的非负分数")
        positions.setdefault(value, place)
    return [None if v is None else {"rank": positions[v], "count": len(ordered)} for v in values]


def normalized_weights(weights: dict | None, names: set[str]) -> dict[str, float]:
    """Apply the same weights to every frame. Unweighted legacy requests use equal parts."""
    if weights is None:
        return {name: 1 / len(names) for name in sorted(names)}
    if not isinstance(weights, dict) or not weights or set(weights) != names:
        raise ValueError("key_weights 必须逐一对应本组所有 key 部位的 region_id")
    try:
        if any(type(v) not in (int, float) or not isfinite(v) or v < 0 for v in weights.values()):
            raise ValueError("key_weights 必须是有限的非负数")
        total = fsum(weights.values())
    except OverflowError as error:
        raise ValueError("key_weights 数值过大") from error
    if not total:
        raise ValueError("key_weights 至少需要一个正权重")
    return {name: weights[name] / total for name in sorted(names)}


def with_rankings(scores: dict, key_weights: dict | None = None) -> dict:
    """Also works on saved measurement-only reports, without reading any pixels."""
    frames = [dict(frame) for frame in scores["frames"]]
    if any("aesthetic_score" in row for row in frames):
        for row in frames:
            row.setdefault("aesthetic_score", None)
            row.setdefault("aesthetic_reason", "")
            validate_review(row)
    features = [
        {r["region_id"]: r["tenengrad"] for r in frame["region_scores"] if r["region_type"] == "key"}
        for frame in frames
    ]
    names = {name for row in features for name in row}
    # Even if an exclusion removes a feature from every frame its original
    # weight still applies. An unavailable positive-weight feature has no score.
    names.update(r["region_id"] for frame in frames for r in frame.get("empty_regions", [])
                 if r["region_type"] == "key")
    # Preserve the source of equal weights across re-ranking and saved-report renders.
    defaulted = False
    if key_weights is None:
        key_weights = scores.get("key_weights") or None
        defaulted = key_weights is None or scores.get("key_weights_defaulted", False)
    weights = normalized_weights(key_weights, names)
    active = [name for name in weights if weights[name] > 0]
    groups = []
    order = groupby(zip(frames, features, strict=True), key=lambda pair: pair[0].get("subject_group", 1))
    for number, rows in order:
        if number != len(groups) + 1:
            raise ValueError("主体子组编号必须从 1 开始且连续")
        members, parts = zip(*rows)
        maxima = _rank_group(members, parts, active, weights)
        groups.append({"id": number, "frame_ids": [f["frame_id"] for f in members],
                       "key_maxima": maxima})
    result = {**scores, "key_weights": weights, "frames": frames,
              "key_maxima": groups[0]["key_maxima"] if len(groups) == 1 else {}}
    if weights and defaulted:
        result["key_weights_defaulted"] = True
    else:
        result.pop("key_weights_defaulted", None)
    if any("subject_group" in frame for frame in frames):
        result["subject_groups"] = groups
    return result


def _rank_group(frames, features, active, weights) -> dict:
    maxima = {name: max(row[name] for row in features if name in row)
              for name in active if any(name in row for row in features)}

    for frame, row in zip(frames, features, strict=True):
        # Never silently redistribute the weight of a missing feature to easier ones.
        value = None
        if active and all(name in row and maxima[name] > 0 for name in active):
            relative = fsum(weights[name] * (row[name] / maxima[name]) for name in active)
            value = 100 * min(relative, 1.0)
        frame["weighted_key_score"] = value
        frame["ranks"] = {}

    metrics = ["general_sharpness", "key_sharpness", "weighted_key_score"]
    if "aesthetic_score" in frames[0]:
        metrics.append("aesthetic_score")
    for metric in metrics:
        values = [f[metric] for f in frames]
        if metric in ("general_sharpness", "key_sharpness"):
            values = [v["tenengrad"] if v is not None else None for v in values]
        for frame, rank in zip(frames, competition_ranks(values), strict=True):
            frame["ranks"][metric] = rank
    return maxima
