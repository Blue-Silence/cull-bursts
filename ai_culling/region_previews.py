"""Lightweight annotation checks and full-resolution, scored review copies."""

import json
from collections.abc import Iterator
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .archives import new_folder, write_image_folder, write_image_zip
from .manifest import Bursts, group_name
from .previews import (DEFAULT_MAX_SIDE, REVIEW_QUALITY, THUMBNAIL_QUALITY,
                       Preview, encode_preview, load_preview, review_filenames)
from .rankings import with_rankings
from .regions import Box, Size, group_regions, raster_regions, subtract_exclusions
from .score_labels import REFERENCE, RETRY, draw_scores, draw_template_labels, ranked_frames, region_color
from .score_metadata import score_metadata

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


def _display_box(box, size, oriented_size):
    w, h = size
    sw, sh = oriented_size
    left, top, right, bottom = box
    x0, y0 = min(w - 1, round(left * w / sw)), min(h - 1, round(top * h / sh))
    x1, y1 = max(x0 + 1, round(right * w / sw)), max(y0 + 1, round(bottom * h / sh))
    return x0, y0, x1, y1


def _label_subject(size, oriented_size, records, details):
    """Protect the union before exclusions, including non-scoring parts such as rotor blades."""
    subject = np.zeros(size[::-1], np.uint8)
    for record in records:
        if record["region_type"] == "exclude":
            continue
        l, t, r, b = _display_box(record["source_box"], size, oriented_size)
        area = subject[t:b, l:r]
        mask = details.get(record["region_id"])
        if mask is None:
            area.fill(1)
        else:
            if mask.size != (r - l, b - t):
                mask = mask.resize((r - l, b - t), Image.Resampling.BOX)
            area |= np.asarray(mask) != 0
    return subject


def _draw_outlines(
    image: Image.Image, oriented_size: Size, records: list[dict], details: dict[str, Image.Image],
    location: dict | None = None, *, thin: bool = False,
) -> None:
    """Project native regions to the actual display size. Draw key regions last."""
    w, h = image.size
    draw = ImageDraw.Draw(image)
    line = 1 if thin else min(6, max(1, round(max(w, h) / 560)))
    dark = "#101923"
    counters = {"general": 0, "key": 0}
    for record in sorted(records, key=lambda r: r["region_type"] == "key"):
        kind = record["region_type"]
        color = region_color(record, COLORS, location)
        counters[kind] += 1
        tag = kind[0].upper() + str(counters[kind])
        x0, y0, x1, y1 = _display_box(record["source_box"], image.size, oriented_size)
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


def draw_template_preview(image: Image.Image, templates: list[dict]) -> None:
    """Show actual Direct templates on the unscaled D input, before exclusions or propagation."""
    records, details = raster_regions(templates, image.size)
    for record in records:
        if record["clipped"]:
            raise ValueError(f"主参考模板 {record['region_id']} 超出预览边界")
    _draw_outlines(image, image.size, records, details, thin=True)
    draw_template_labels(image, records, COLORS["key"])


def _plain_labels(image: Image.Image, records: list[dict]) -> None:
    draw = ImageDraw.Draw(image)
    w, h = image.size
    line = max(1, round(max(w, h) / 560))
    font = ImageFont.load_default(size=max(11, round(max(w, h) / 88)))
    dark = "#101923"
    occupied = []
    for record in sorted(records, key=lambda r: r["region_type"] == "key"):
        kind = record["region_type"]
        color = COLORS[kind]
        tag, name = record["label"], record["region_id"]
        x0, y0, x1, y1 = record["preview_box"]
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
    max_side: int | None = None, scores: dict | None = None,
    key_weights: dict | None = None, preview_format: str = "JPEG",
) -> Iterator[tuple[Preview, list[dict]]]:
    if scores is not None:
        scores = with_rankings(scores, key_weights)
    return _render_previews(root, groups, burst_id, regions, max_side, scores, preview_format)


def _render_previews(
    root: Path, groups: Bursts, burst_id: int, regions: list[dict],
    max_side: int | None, scores: dict | None, preview_format: str, *, grouped: bool = False,
) -> Iterator[tuple[Preview, list[dict]]]:
    items = list(group_regions(groups, burst_id, regions))
    names = None
    if scores is not None:
        ranked = ranked_frames(scores, burst_id, items)
        if max_side is None:
            names = review_filenames(
                ((ranked[i]["group_name"] if grouped else "", src) for i, src, _ in items),
                preview_format,
            )
    elif max_side is None:
        max_side = DEFAULT_MAX_SIDE
    for index, name, requests in items:
        try:
            image, size, orientation = load_preview(root, name, max_side)
            oriented = size[::-1] if orientation in (5, 6, 7, 8) else size
            records, details = raster_regions(requests, oriented)
            protected = _label_subject(image.size, oriented, records, details) if scores is not None else None
            records, details = subtract_exclusions(records, details)
            location = ranked[index].get("key_location") if scores is not None else None
            _draw_outlines(image, oriented, records, details, location)
            metadata = None
            if scores is None:
                _plain_labels(image, records)
            else:
                if {r["region_id"] for r in records} != ranked[index]["region_scores"].keys():
                    raise ValueError("扣除后的有效部位与评分不符")
                for record in records:
                    name_id = record["region_id"]
                    x0, y0, x1, y1 = record["source_box"]
                    pixels = (details[name_id].histogram()[255] if name_id in details
                              else (x1 - x0) * (y1 - y0))
                    detail = ranked[index]["region_scores"][name_id]
                    if detail["pixels"] != pixels or tuple(detail["source_box"]) != record["source_box"]:
                        raise ValueError(f"区域 {name_id} 的评分像素数与预览不符")
                burst_size = len(groups[burst_id - 1])
                draw_scores(image, records, ranked[index], COLORS, len(items), burst_size, protected)
                if max_side is None:
                    metadata = score_metadata(scores, ranked[index], records, burst_size, image)
            preview = encode_preview(image, name, index, size, orientation,
                                     metadata=metadata, preview_format=preview_format,
                                     review_name=next(names) if names is not None else None)
            del image, details
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
            raise ValueError(f"第 {burst_id} 组第 {index} 张 {name}：{error}") from error
        yield preview, records


def _preview_entries(
    root: Path, groups: Bursts, burst_id: int, regions: list[dict],
    max_side: int | None, scores: dict | None, key_weights: dict | None, preview_format: str,
    *, grouped: bool = False,
) -> tuple[dict, Iterator[tuple[str, bytes, dict]]]:
    if max_side is None and scores is None:
        max_side = DEFAULT_MAX_SIDE
    if scores is not None:
        scores = with_rankings(scores, key_weights)
    items = _render_previews(root, groups, burst_id, regions, max_side, scores, preview_format,
                             grouped=grouped)
    header = {"burst_id": burst_id, "max_side": max_side, "colors": COLORS}
    if scores is not None and 1 <= burst_id <= len(groups):
        if max_side is None:
            header["filename_mode"] = "source"
        header.update(metric="tenengrad", rank_scope="requested_frames", burst_size=len(groups[burst_id - 1]),
                      key_weights=scores["key_weights"], key_maxima=scores["key_maxima"],
                      full_resolution=max_side is None, format=preview_format.upper())
        if header["format"] == "JPEG":
            header.update(jpeg_quality=REVIEW_QUALITY if max_side is None else THUMBNAIL_QUALITY,
                          jpeg_subsampling="4:4:4")
        if "reference" in scores.get("key_location", {}):
            header["colors"] = dict(COLORS, reference=REFERENCE, retry=RETRY)
        for key in ("batch_id", "subject_split", "subject_groups", "key_location"):
            if key in scores:
                header[key] = scores[key]
        if len(scores.get("subject_groups", [])) > 1:
            header["rank_scope"] = "subject_group"

    def entries():
        for i, (p, records) in enumerate(items):
            info = {**p.metadata(), "regions": records}
            if scores is not None:
                row = scores["frames"][i]
                for key in ("general_sharpness", "key_sharpness", "weighted_key_score", "ranks"):
                    info[key] = row[key]
                for key in ("subject_group", "subject_match", "aesthetic_score", "aesthetic_reason",
                             "final_group_id", "group_name", "final_group_size", "version", "piece",
                             "exclusion_ids", "empty_regions", "key_location", "selection"):
                    if key in row:
                        info[key] = row[key]
            yield p.filename, p.data, info

    return header, entries()


def write_final_previews(
    folder: Path, root: Path, groups: Bursts, burst_id: int, regions: list[dict], *,
    scores: dict, max_side: int | None = None, key_weights: dict | None = None,
    preview_format: str = "JPEG",
) -> int:
    """Route each frame after ranking the whole request, inside a staged batch folder."""
    header, entries = _preview_entries(root, groups, burst_id, regions, max_side, scores,
                                       key_weights, preview_format, grouped=True)
    batch = scores["batch_id"]
    frames = []
    for filename, data, info in entries:
        serial = info["final_group_id"]
        label = info["group_name"]
        # Saved reports may retain a legacy name. Never take a free-form path from JSON.
        version, piece = info.get("version", 0), info.get("piece", 0)
        expected = group_name(batch, serial, version, piece)
        legacy = not version and label == f"{batch}-{serial:04d}"
        if (label != expected and not legacy) or Path(filename).name != filename:
            raise ValueError("评分图组名或文件名无效")
        target = folder / label / filename
        target.parent.mkdir(exist_ok=True)
        with target.open("xb") as stream:
            stream.write(data)
        info["preview"] = target.relative_to(folder).as_posix()
        info["bytes"] = len(data)
        frames.append(info)
    with (folder / f"manifest_{burst_id:04d}.json").open("x", encoding="utf-8", newline="\n") as stream:
        json.dump({**header, "count": len(frames), "frames": frames}, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return len(frames)


def write_region_previews(
    destination: Path, root: Path, groups: Bursts, burst_id: int, regions: list[dict], *,
    max_side: int | None = None, scores: dict | None = None,
    key_weights: dict | None = None, preview_format: str = "JPEG",
) -> int:
    if not destination.suffix and scores and any("group_name" in row for row in scores["frames"]):
        with new_folder(destination) as folder:
            return write_final_previews(folder, root, groups, burst_id, regions, scores=scores,
                                        max_side=max_side, key_weights=key_weights, preview_format=preview_format)
    header, entries = _preview_entries(root, groups, burst_id, regions, max_side, scores,
                                       key_weights, preview_format)
    if scores is not None and not destination.suffix:
        return write_image_folder(destination, header, entries)
    return write_image_zip(destination, header, entries)


def write_region_preview_zip(
    destination: Path, root: Path, groups: Bursts, burst_id: int, regions: list[dict], *,
    max_side: int | None = None, scores: dict | None = None,
    key_weights: dict | None = None, preview_format: str = "JPEG",
) -> int:
    if destination.suffix.lower() != ".zip":
        raise ValueError("单组输出文件须使用 .zip 扩展名")
    return write_region_previews(destination, root, groups, burst_id, regions,
                                 max_side=max_side, scores=scores, key_weights=key_weights,
                                 preview_format=preview_format)
