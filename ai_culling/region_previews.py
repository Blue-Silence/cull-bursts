"""On-demand annotation checks using only preview-resolution images."""

from collections.abc import Iterator
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .archives import write_image_zip
from .manifest import Bursts
from .previews import DEFAULT_MAX_SIDE, Preview, encode_preview, load_preview
from .regions import Size, group_regions, resolve_regions

COLORS = {"general": "#47E5FF", "key": "#FFBD38"}


def _annotate(image: Image.Image, oriented_size: Size, records: list[dict]) -> None:
    """Project native boxes to the actual display size. Draw key boxes last."""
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

        # ImageDraw includes the right and lower edges, whereas our boxes exclude them.
        draw.rectangle((x0 - 1, y0 - 1, x1, y1), outline=dark, width=1)
        draw.rectangle((x0, y0, x1 - 1, y1 - 1), outline=color, width=min(line, x1 - x0, y1 - y0))
        name = record["region_id"]
        label = f"{tag}  {name}" if name.isascii() and name.isprintable() and len(name) <= 22 else tag
        l, t, r, b = draw.textbbox((0, 0), label, font=font)
        tw, th = r - l + 12, b - t + 10
        if tw > w or th > h:
            continue
        x = min(x0, w - tw)
        y = max(0, y0 - th)
        # Prefer the lower edge if the upper label would obscure another key detail.
        if y1 + th <= h and (y0 < th or any(
            x < right and x + tw > left and y < bottom and y + th > top
            for left, top, right, bottom in occupied
        )):
            y = y1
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
            records = resolve_regions(requests, oriented)
            _annotate(image, oriented, records)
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
