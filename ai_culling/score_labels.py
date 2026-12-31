"""Add Tenengrad callouts to upright previews after all requested frames are scored."""

from collections import defaultdict
from functools import lru_cache
from math import dist, fsum, hypot, isfinite
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .aesthetics import score_text
from .rankings import competition_ranks, rank_text
from .regions import Box, Size

DARK = "#0C1926"
WHITE = "#FAFCFF"
MUTED = "#B8CAD9"
REFERENCE = "#55F3DC"
RETRY = "#FF779B"


def region_color(record, colors, location):
    key = record["region_id"]
    if location and key in location["via"]:
        return RETRY
    if location and key in location.get("template_keys", ()):
        return REFERENCE
    return colors[record["region_type"]]


def ranked_frames(scores: dict, burst_id: int, items: list) -> dict[int, dict]:
    """Use only comparable regions present in this request. Leave the score JSON alone."""
    frames = scores["frames"]
    if scores["burst_id"] != burst_id or len(frames) != len(items):
        raise ValueError("评分的组号或帧数与预览请求不符")
    ranked = {}
    by_region = defaultdict(list)
    for frame, (index, source, requests) in zip(frames, items, strict=True):
        if frame["frame_id"] != index or frame["source"] != source:
            raise ValueError(f"第 {index} 张的评分与清单不符")
        for field in ("general_sharpness", "key_sharpness"):
            total = frame[field]
            if total is not None and not isfinite(total["tenengrad"]):
                raise ValueError(f"{source} 的 {field} 不是有效分数")
        details = {r["region_id"]: r.copy() for r in frame["region_scores"]}
        empty = {r["region_id"]: r["region_type"] for r in frame.get("empty_regions", [])}
        cuts = [r["region_id"] for r in requests if r.get("region_type") == "exclude"]
        if set(cuts) != set(frame.get("exclusion_ids", [])):
            raise ValueError(f"{source} 的排除区域与评分不符")
        if (len(details) + len(empty) + len(cuts) != len(requests)
                or len(details) != len(frame["region_scores"])):
            raise ValueError(f"{source} 的评分部位数量不符")
        for request in requests:
            name, kind = request["region_id"], request.get("region_type", "general")
            if kind == "exclude" or empty.get(name) == kind:
                continue
            if name not in details or details[name]["region_type"] != kind:
                raise ValueError(f"{source} 区域 {name} 的评分与请求不符")
            if not isfinite(details[name]["tenengrad"]):
                raise ValueError(f"{source} 区域 {name} 的分数无效")
            by_region[frame.get("subject_group", 1), kind, name].append(details[name])
        ranked[index] = {**frame, "region_scores": details, "key_weights": scores["key_weights"],
                         "key_weights_defaulted": scores.get("key_weights_defaulted", False)}
        if "group_name" in frame:
            parts = scores.get("subject_groups", [])
            members = parts[frame["subject_group"] - 1]["frame_ids"] if parts else frames
            ranked[index]["final_scored_count"] = len(members)
        elif len(scores.get("subject_groups", [])) > 1:
            ranked[index]["subject_group_count"] = len(scores["subject_groups"])
    for rows in by_region.values():
        ranks = competition_ranks([row["tenengrad"] for row in rows])
        for row, rank in zip(rows, ranks, strict=True):
            row.update(rank)
    return ranked


@lru_cache(maxsize=48)
def _font(size: int, bold: bool, chinese: bool):
    if chinese:
        names = ("msyhbd.ttc" if bold else "msyh.ttc", "PingFang.ttc", "NotoSansCJK-Regular.ttc")
    else:
        names = (("segoeuib.ttf", "DejaVuSans-Bold.ttf") if bold else
                 ("segoeui.ttf", "DejaVuSans.ttf"))
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return None if chinese else ImageFont.load_default(size=size)


def _percent(weight: float) -> str:
    if 0 < weight < 0.001:
        return "<0.1%"
    if 0.999 < weight < 1 - 1e-12:
        return ">99.9%"
    return f"{weight * 100:.1f}".removesuffix(".0") + "%"


def _weight_notice(frame, chinese, font, available):
    """One line: missing positive-weight parts take priority over default weights."""
    weights = frame.get("key_weights")
    if not weights:
        return None
    measured = {name for name, row in frame["region_scores"].items() if row["region_type"] == "key"}
    missing = [name for name, value in weights.items() if value > 0 and name not in measured]
    if missing:
        share = _percent(fsum(weights[name] for name in missing))
        title = f"缺失权重 {share}" if chinese else f"Missing {share}"
        names = ", ".join(missing)
        if not names.isprintable() or (not chinese and not names.isascii()) or (
                font.getlength(f"{title} · {names}") > available):
            count = len(missing)
            names = f"{count} 项" if chinese else ("1 key" if count == 1 else f"{count} keys")
        return f"{title} · {names}", "#B32D27", WHITE
    if frame.get("key_weights_defaulted"):
        return ("未指定权重 · 已等权" if chinese else "Using default weights"), "#FFD166", DARK
    return None


def _header(draw, size: Size, frame, colors, count, total, unit) -> Box | None:
    w, h = size
    title = _font(round(unit * 1.12), True, False)
    small = _font(round(unit * 0.87), False, False)
    cn = _font(round(unit * 0.9), True, True)
    label = cn or small
    name = Path(frame["source"]).name
    name_font = title if name.isascii() else _font(round(unit * 1.12), True, True)
    if name_font is None or not name.isprintable():
        name, name_font = f"Frame {frame['frame_id']}", title
    group_name = frame.get("group_name")
    if group_name:
        count, total = frame["final_scored_count"], frame["final_group_size"]
    scope = f"已评 {count}/{total} 张" if cn else f"Scored {count}/{total}"
    if "subject_group_count" in frame:
        number = f"{frame['subject_group']}/{frame['subject_group_count']}"
        scope = f"子组 {number}" if cn else f"Group {number}"
    left = unit
    pad = round(unit * 0.75)
    labels = ("整体锐度", "重点锐度", "加权特征分") if cn else ("General", "Key", "Weighted key")
    accents = (colors["general"], colors["key"], "#79E6B2")
    metrics = ("general_sharpness", "key_sharpness", "weighted_key_score")
    values = [frame[k]["tenengrad"] if frame[k] is not None else None for k in metrics[:2]]
    values.append(frame["weighted_key_score"])
    nums = [f"{v:.2f}" if v is not None else "--" for v in values]
    if "aesthetic_score" in frame:
        labels += ("美学评分" if cn else "Aesthetic",)
        accents += ("#D4AEFF",)
        metrics += ("aesthetic_score",)
        nums.append(score_text(frame["aesthetic_score"]))
    ranks = [rank_text(frame["ranks"][key]) for key in metrics]
    rank_width = round(max(map(title.getlength, ranks)))
    required = round(max(map(label.getlength, labels)) + max(map(title.getlength, nums))
                     + rank_width + 4 * pad)
    if group_name:
        required = max(required, round(label.getlength("组名" if cn else "Group")
                                       + title.getlength(group_name) + 3 * pad))
    width = min(w - 2 * left, max(required, unit * 17))
    location = frame.get("key_location")
    sources = []
    if location:
        if location["is_reference"]:
            caption = "本张为主参考" if cn else "This reference"
        else:
            caption = "主参考" if cn else "Reference"
        sources.append((caption, location["reference"], REFERENCE))
        if location["via"]:
            # All retried keys on a frame use the same inward neighbour.
            sources.append(("邻帧重试" if cn else "Retry via", next(iter(location["via"].values())), RETRY))
    step = round(unit * 1.4)
    notice = _weight_notice(frame, bool(cn), label, width - 2 * pad)
    extra = step * (int(bool(group_name)) + len(sources) + int(bool(notice)))
    height = round(unit * (7.15 + (len(labels) - 3) * 1.62)) + extra
    choice = frame.get("selection")
    if choice and height + step + left <= h:
        height += step
    else:
        choice = None
    if width < required or height + left > h:
        return None
    if name_font.getlength(name) + label.getlength(scope) + 3 * pad > width:
        name = "..." + name[-14:]
        while len(name) > 4 and name_font.getlength(name) + label.getlength(scope) + 3 * pad > width:
            name = "..." + name[4:]
    box = (left, left, left + width, left + height)
    draw.rounded_rectangle(box, radius=round(unit / 2), fill=DARK)
    x, right = left + pad, left + width - pad
    y = left + unit
    draw.text((x, y), name, WHITE, font=name_font, anchor="lm")
    draw.text((right, y), scope, MUTED, font=label, anchor="rm")
    if group_name:
        y += step
        draw.text((x, y), "组名" if cn else "Group", MUTED, font=label, anchor="lm")
        draw.text((right, y), group_name, WHITE, font=title, anchor="rm")
    for caption, origin, color in sources:
        y += step
        text = Path(origin["source"]).name
        face = small if text.isascii() else cn
        if not face or not text.isprintable():
            text, face = f"#{origin['frame_id']}", small
        available = right - x - label.getlength(caption) - pad
        if face.getlength(text) > available:
            prefix = f"#{origin['frame_id']} ..."
            while text and face.getlength(prefix + text) > available:
                text = text[1:]
            text = prefix + text
        draw.text((x, y), caption, color, font=label, anchor="lm")
        draw.text((right, y), text, color, font=face, anchor="rm")
    if notice:
        message, background, foreground = notice
        y += step
        draw.rounded_rectangle((x - pad // 2, y - step // 2, right + pad // 2, y + step // 2),
                               radius=max(2, pad // 3), fill=background)
        draw.text((x, y), message, foreground, font=label, anchor="lm")
    y = left + extra + round(unit * 1.95)
    draw.line((x, y, right, y), fill="#425364", width=max(1, unit // 20))
    for i, color in enumerate(accents):
        y = left + extra + round(unit * (2.85 + i * 1.62))
        draw.text((x, y), labels[i], color, font=label, anchor="lm")
        draw.text((right - rank_width - pad, y), nums[i], WHITE, font=title, anchor="rm")
        draw.text((right, y), ranks[i], color, font=title, anchor="rm")
    if choice:
        tier, reason = choice["tier"], choice["reason"]
        mark = {"pick": "★", "alt": "☆", "reserve": "·"}[tier] if cn else ""
        caption = f"{mark} {tier.title()}   ".lstrip()
        face = _font(round(unit * 0.73), False, bool(cn))
        if not cn and not reason.isascii():
            reason = ""
        available = right - x - face.getlength(caption)
        if face.getlength(reason) > available:
            reason = reason[:64]
            while reason and face.getlength(reason + "...") > available:
                reason = reason[:-1]
            reason += "..."
        draw.text((x, y + step), caption + reason, MUTED, font=face, anchor="lm")
    return box


def _coverage(size: Size, records: list[dict]) -> np.ndarray:
    """Small placement cost map only. The photograph itself is never shaded."""
    w, h = size
    grid = np.zeros((h // 4 + 1, w // 4 + 1), np.uint8)
    for r in sorted(records, key=lambda r: r["region_type"] == "key"):
        cost = 6 if r["region_type"] == "key" else 1
        if r.get("preview_contours"):
            cv2.fillPoly(grid, [np.int32(c) // 4 for c in r["preview_contours"]], cost)
        else:
            left, top, right, bottom = r["preview_box"]
            grid[top // 4:bottom // 4 + 1, left // 4:right // 4 + 1] = cost
    return cv2.dilate(grid, np.ones((5, 5), np.uint8))


def _label_origin(subject, width, height, occupied, center, gap=0):
    """Closest clear label. If none fits, minimize covered pixels, then distance."""
    h, w = subject.shape
    x0, y0 = center[0] - width // 2, center[1] - height // 2

    # Visit possible origins in nearby tiles first. A whole tile can be skipped
    # once even its closest origin is farther than a clear spot already found.
    def spans(length, target):
        for start in range(0, length, 256):
            end = min(length, start + 256)
            yield start, end, max(start - target, target - end + 1, 0)

    tiles = ((dx * dx + dy * dy, l, t, r, b)
             for t, b, dy in spans(h - height + 1, y0)
             for l, r, dx in spans(w - width + 1, x0))
    best = None
    blocked = width * height + 1
    for distance, l, t, r, b in sorted(tiles):
        if best and best[0] == 0 and distance > best[1]:
            break
        patch = subject[t:b + height - 1, l:r + width - 1]
        costs = cv2.boxFilter(patch, cv2.CV_32S, (width, height), anchor=(0, 0), normalize=False,
                              borderType=cv2.BORDER_CONSTANT)[:b - t, :r - l]
        for left, top, right, bottom in occupied:
            costs[max(0, top - gap - height + 1 - t):max(0, bottom + gap - t),
                  max(0, left - gap - width + 1 - l):max(0, right + gap - l)] = blocked
        count = int(costs.min())
        if count == blocked or (best and count > best[0]):
            continue
        ys, xs = np.nonzero(costs == count)
        ys += t
        xs += l
        d2 = (xs - x0) ** 2 + (ys - y0) ** 2
        i = d2.argmin()
        candidate = (count, int(d2[i]), int(xs[i]), int(ys[i]))
        if best is None or candidate < best:
            best = candidate
    if gap and (best is None or best[0]):
        return _label_origin(subject, width, height, occupied, center)
    if best is None and occupied:
        return _label_origin(subject, width, height, [], center)
    if best is None:
        raise ValueError("标签超过画面大小")
    return best[2:]


def _place_score(record, width, height, pad, subject, occupied):
    left, top, right, bottom = record["preview_box"]
    cx, cy = (left + right) // 2, (top + bottom) // 2
    x, y = _label_origin(subject, width, height, occupied, (cx, cy), pad)
    points = [p for path in record.get("preview_contours", []) for p in path]
    points = points or [(cx, top), (cx, bottom - 1), (left, cy), (right - 1, cy)]
    center = (x + width // 2, y + height // 2)
    ax, ay = min(points, key=lambda p: dist(p, center))
    end_x = max(x + pad, min(ax, x + width - pad))
    end_y = max(y + pad, min(ay, y + height - pad))
    return (x, y, x + width, y + height), (ax, ay), (end_x, end_y)


def _place_template(record, size, width, height, unit, grid, occupied):
    """Prefer a short leader from the real boundary to a clear area outside the subject."""
    w, h = size
    left, top, right, bottom = record["preview_box"]
    cx, cy = (left + right) // 2, (top + bottom) // 2
    points = [p for path in record.get("preview_contours", []) for p in path]
    points = points or [(cx, top), (cx, bottom - 1), (left, cy), (right - 1, cy)]
    best = None
    gap = max(2, unit // 2)
    margin = min(gap, (w - width) // 2, (h - height) // 2)
    for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0)):
        ax, ay = max(points, key=lambda p: (dx * p[0] + dy * p[1], -abs(p[0] - cx) - abs(p[1] - cy)))
        for distance in (1, 2, 4, 7, 11):
            for shift in (0, -1, 1, -2, 2):
                x = ax + dx * (distance * unit + width // 2) + dy * shift * width // 2
                y = ay + dy * (distance * unit + height // 2) + dx * shift * height
                x = max(margin, min(x - width // 2, w - width - margin))
                y = max(margin, min(y - height // 2, h - height - margin))
                # End the leader just inside the rounded label, even near a corner.
                end_x = max(x + gap, min(ax, x + width - gap))
                end_y = max(y + gap, min(ay, y + height - gap))
                distance_px = hypot(end_x - ax, end_y - ay)
                rect = (x, y, x + width, y + height)
                overlap = sum(max(0, min(x + width, c + gap) - max(x, a - gap))
                              * max(0, min(y + height, d + gap) - max(y, b0 - gap))
                              for a, b0, c, d in occupied)
                area = grid[y // 4:(y + height) // 4 + 1, x // 4:(x + width) // 4 + 1]
                cost = (overlap, float(area.mean()) * 40 + distance_px / unit
                        + (12 if distance_px <= gap else 0) + abs(shift) * 0.4)
                if best is None or cost < best[0]:
                    best = cost, rect, (ax, ay), (end_x, end_y)
    return best[1:]


def draw_template_labels(image: Image.Image, records: list[dict], color: str) -> None:
    """Keep labels clear of the details being checked, including small adjacent templates."""
    w, h = image.size
    unit = max(10, min(26, round(max(w, h) / 90)))
    draw = ImageDraw.Draw(image)
    grid, occupied, labels = _coverage(image.size, records), [], []
    # A misplaced box may leave the true detail just outside its outline.
    # Prefer labels beyond the cluster of templates, even for that first, imperfect draft.
    hull = cv2.convexHull(cv2.findNonZero(grid))
    cv2.fillConvexPoly(grid, hull, 6)
    grid = cv2.dilate(grid, np.ones((unit, unit), np.uint8))
    for record in records:
        name = record["region_id"]
        font = _font(unit, True, not name.isascii())
        text = record["label"]
        if font and name.isprintable() and font.getlength(text + " " + name) < min(w - unit, 14 * unit):
            text += " " + name
        else:
            font = _font(unit, True, False)
        width, height = min(w, round(font.getlength(text)) + unit), min(h, round(unit * 1.6))
        box, anchor, end = _place_template(record, image.size, width, height, unit, grid, occupied)
        occupied.append(box)
        draw.line((anchor, end), fill=DARK, width=3)
        draw.line((anchor, end), fill=color, width=1)
        labels.append((box, text, font))
    for (x, y, r, b), text, font in labels:
        draw.rounded_rectangle((x, y, r - 1, b - 1), radius=unit // 4, fill=DARK, outline=color)
        draw.text(((x + r) // 2, (y + b) // 2), text, color, font=font, anchor="mm")


def draw_scores(image: Image.Image, records: list[dict], frame: dict, colors: dict,
                count: int, total: int, protected: np.ndarray) -> None:
    w, h = image.size
    unit = max(10, min(68, round(max(w, h) / 82), min(w, h) // 23))
    draw = ImageDraw.Draw(image)
    header = _header(draw, image.size, frame, colors, count, total, unit)
    occupied = [header] if header else []
    normal = _font(round(unit * 0.9), False, False)
    bold = _font(unit, True, False)
    tag_font = _font(round(unit * 0.78), True, False)
    pad = max(3, unit // 2)
    layout = []
    for record in sorted(records, key=lambda r: r["region_type"] != "key"):
        name = record["region_id"]
        score = frame["region_scores"][name]
        if list(record["source_box"]) != score["source_box"]:
            raise ValueError(f"区域 {name} 的评分坐标与预览不符")
        record["score"] = {k: score[k] for k in ("tenengrad", "rank", "count")}
        number = f"{score['tenengrad']:.2f}"
        rank = rank_text(score) if score["count"] > 1 else ""
        font = normal if name.isascii() else _font(round(unit * 0.9), False, True)
        if not font or not name.isprintable():
            name, font = "", normal
        name = name[:16] + "..." if len(name) > 19 else name
        tag_width = round(tag_font.getlength(record["label"])) + pad
        suffix = ""
        if record["region_type"] == "key":
            weight = frame["key_weights"][record["region_id"]]
            suffix = f" ({_percent(weight)})"
        available = w - tag_width - 3 * pad
        while name and font.getlength(name + suffix) > available:
            name = name[:-1]
        name = (name + suffix).strip()
        width = round(max(font.getlength(name) + tag_width + pad,
                          bold.getlength(number) + normal.getlength(rank) + unit,
                          unit * 7.2)) + 2 * pad
        width, height = min(width, w), min(round(unit * 3.1), h)
        box, anchor, end = _place_score(record, width, height, pad, protected, occupied)
        record.update(label_box=box, anchor=anchor)
        occupied.append(box)
        color = region_color(record, colors, frame.get("key_location"))
        line = min(4, max(1, round(unit / 10)))
        draw.line((anchor, end), fill=DARK, width=line + 2)
        draw.line((anchor, end), fill=color, width=line)
        ax, ay = anchor
        rad = max(2, unit // 4)
        draw.ellipse((ax - rad, ay - rad, ax + rad, ay + rad), fill=color, outline=DARK)
        layout.append((box, color, record["label"], name, font, number, rank))

    for box, color, tag, name, font, number, rank in layout:
        x, y, right, bottom = box
        draw.rounded_rectangle((x, y, right - 1, bottom - 1), radius=pad, fill=DARK)
        tx, ty = x + pad, y + round(unit * 0.85)
        tag_w = round(tag_font.getlength(tag)) + pad
        draw.rounded_rectangle((tx, ty - pad, tx + tag_w, ty + pad), radius=pad // 3, fill=color)
        draw.text((tx + tag_w // 2, ty), tag, DARK, font=tag_font, anchor="mm")
        draw.text((tx + tag_w + pad, ty), name, WHITE, font=font, anchor="lm")
        ty = bottom - round(unit * 0.85)
        draw.text((tx, ty), number, WHITE, font=bold, anchor="lm")
        draw.text((right - pad, ty), rank, color, font=normal, anchor="rm")
