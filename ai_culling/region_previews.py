"""On-demand annotation checks using only preview-resolution images."""

from collections.abc import Iterator
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .archives import write_image_zip
from .manifest import Bursts
from .previews import DEFAULT_MAX_SIDE, Preview, encode_preview, load_preview
from .regions import Box, Size, group_regions, prepare_regions

COLORS = {"general": "#47E5FF", "key": "#FFBD38"}


def _outlines(mask: Image.Image, box: Box) -> list[list[tuple[int, int]]]:
    """Show the resulting union, including holes and disconnected components."""
    x0, y0, x1, y1 = box
    small = mask.resize((x1 - x0, y1 - y0), Image.Resampling.BOX)
    contours, _ = cv2.findContours(np.asarray(small), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    return [
        [(x0 + x, y0 + y) for x, y in cv2.approxPolyDP(c, 0.6, True).reshape(-1, 2).tolist()]
        for c in contours
    ]


def _annotate(
    image: Image.Image, oriented_size: Size, records: list[dict], details: dict[str, Image.Image]
) -> None:
    """Project native regions to the actual display size. Draw key regions last."""
    w, h = image.size
    sw, sh = oriented_size
    draw = ImageDraw.Draw(image)
    line = max(1, round(max(w, h) / 560))
    font = ImageFont.load_default(size=max(11, round(max(w, h) / 88)))
    dark = "#101923"
    counters = {"general": 0, "key": 0}
    occupied = []
    for record in sorted(records, key=lambda r: r["region_type"] == "key"):
        kind = record["region_type"]
        color = COLORS[kind]
        counters[kind] += 1
        tag = kind[0].upper() + str(counters[kind])
        left, top, right, bottom = record["source_box"]
        x0, y0 = min(w - 1, round(left * w / sw)), min(h - 1, round(top * h / sh))
        x1, y1 = max(x0 + 1, round(right * w / sw)), max(y0 + 1, round(bottom * h / sh))
        record.update(label=tag, preview_box=(x0, y0, x1, y1))

        name = record["region_id"]
        if name in details:
            contours = _outlines(details[name], record["preview_box"])
            record["preview_contours"] = contours
            for points in contours:
                closed = points + points[:1]
                draw.line(closed, fill=dark, width=line + 2, joint="curve")
                draw.line(closed, fill=color, width=line, joint="curve")
        else:
            # ImageDraw includes the right and lower edges, whereas our boxes exclude them.
            draw.rectangle((x0 - 1, y0 - 1, x1, y1), outline=dark, width=1)
            draw.rectangle((x0, y0, x1 - 1, y1 - 1), outline=color, width=min(line, x1 - x0, y1 - y0))
        label = f"{tag}  {name}" if name.isascii() and name.isprintable() and len(name) <= 22 else tag
        l, t, r, b = draw.textbbox((0, 0), label, font=font)
        tw, th = r - l + 12, b - t + 10
        if tw > w or th > h:
            continue
        # Anchor on the outline. A polygon's bounding-box corner can be far away.
        paths = record.get("preview_contours")
        if paths:
            points = [point for path in paths for point in path]
            top = min(points, key=lambda p: p[1])
            bottom = max(points, key=lambda p: p[1])
            candidates = [(top[0] - tw // 2, top[1] - th - line),
                          (bottom[0] - tw // 2, bottom[1] + line + 1)]
            if y0 > h // 2:
                candidates.reverse()
        else:
            candidates = [(x0, y0 - th), (x0, y1)]
        candidates.extend([(x1 + line, y0), (x0 - tw - line, y0)])
        for x, y in candidates:
            x = max(0, min(x, w - tw))
            if 0 <= y <= h - th and not any(
                x < r and x + tw > l and y < b and y + th > t for l, t, r, b in occupied
            ):
                break
        else:
            x, y = min(x0, w - tw), max(0, y0 - th)
        occupied.append((x, y, x + tw, y + th))
        if kind == "key":
            occupied.append((x0, y0, x1, y1))
        draw.rectangle((x, y, x + tw - 1, y + th - 1), fill=color)
        draw.text((x + 6 - l, y + 5 - t), label, fill=dark, font=font)


def get_region_previews(
    root: Path, groups: Bursts, burst_id: int, regions: list[dict], *,
    max_side: int = DEFAULT_MAX_SIDE,
) -> Iterator[tuple[Preview, list[dict]]]:
    for index, name, requests in group_regions(groups, burst_id, regions):
        try:
            image, size, orientation = load_preview(root, name, max_side)
            oriented = size[::-1] if orientation in (5, 6, 7, 8) else size
            records, details = prepare_regions(requests, oriented)
            _annotate(image, oriented, records, details)
            preview = encode_preview(image, name, index, size, orientation)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
            raise ValueError(f"第 {burst_id} 组第 {index} 张 {name}：{error}") from error
        yield preview, records


def write_region_preview_zip(
    destination: Path, root: Path, groups: Bursts, burst_id: int, regions: list[dict], *,
    max_side: int = DEFAULT_MAX_SIDE,
) -> int:
    items = get_region_previews(root, groups, burst_id, regions, max_side=max_side)
    header = {"burst_id": burst_id, "max_side": max_side, "colors": COLORS}
    return write_image_zip(destination, header, (
        (p.filename, p.jpeg, {**p.metadata(), "regions": records}) for p, records in items
    ))
