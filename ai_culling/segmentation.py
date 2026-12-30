"""Resolve optional SAM 3.1 prompts and package reusable masks, never photo pixels."""

import json
import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np
from PIL import Image, ImageOps

from .archives import new_zip
from .manifest import Bursts
from .photos import open_photo
from .regions import (
    GEOMETRY_KEYS, Box, Size, group_regions, raster_regions, preview_space, resolve_regions,
)

MAX_SIDE = 2016


@dataclass(frozen=True)
class Job:
    region_id: str
    region_type: str
    frame_id: int
    sources: list[str]
    oriented_size: Size
    crop_box: Box
    prompt: dict
    fill_hole_area: int | None = None
    dilate_px: int | None = None


def _photo(root: Path, name: str) -> Path:
    path = (root / name).resolve(strict=True)
    if not path.is_relative_to(root):
        raise ValueError("路径指向照片根目录之外")
    return path


def _oriented_size(root: Path, name: str) -> Size:
    with open_photo(_photo(root, name)) as image:
        return image.size[::-1] if image.getexif().get(274, 1) in (5, 6, 7, 8) else image.size


def _prompt(region: dict, size: Size) -> tuple[Box, dict]:
    spec = region["sam31"]
    if region.keys() & (GEOMETRY_KEYS - {"preview_size"}):
        raise ValueError("同一部位不能同时指定 Direct 形状和 sam31")
    if spec.keys() - {"box", "text", "points", "crop_box", "padding", "track_to", "fill_hole_area", "dilate_px"}:
        raise ValueError("sam31 包含未知字段")
    for key, limit in (("fill_hole_area", MAX_SIDE ** 2), ("dilate_px", 16)):
        if key in spec and (type(spec[key]) is not int or not 0 <= spec[key] <= limit):
            raise ValueError(f"{key} 应为 0 到 {limit} 之间的整数")
    if ("box" in spec) == ("points" in spec):
        raise ValueError("sam31 应指定 box 或 points 其中一项")
    if "text" in spec and ("box" not in spec or not isinstance(spec["text"], str) or not spec["text"].strip()):
        raise ValueError("sam31.text 应为非空类别文字，且须配合 box 定位主体")
    preview = preview_space(region, size) or size

    def rectangle(key: str) -> Box:
        item = {"region_id": key, "box": spec[key], "preview_size": list(preview)}
        return resolve_regions([item], size)[0]["source_box"]

    if "padding" in spec and ("crop_box" in spec or "box" not in spec):
        raise ValueError("padding 仅用于由 box 自动扩大的裁切范围")
    if "box" in spec:
        l, t, r, b = rectangle("box")
        padding = spec.get("padding", 0.2)
        if type(padding) not in (int, float) or not 0 <= padding <= 1:
            raise ValueError("padding 应为 0 到 1 之间的比例")
        dx, dy = math.ceil((r - l) * padding), math.ceil((b - t) * padding)
        crop = max(0, l - dx), max(0, t - dy), min(size[0], r + dx), min(size[1], b + dy)
    else:
        crop = (0, 0, *size)
    if "crop_box" in spec:
        crop = rectangle("crop_box")
    x, y, right, bottom = crop
    w, h = right - x, bottom - y
    if "box" in spec:
        if not (x <= l and y <= t and r <= right and b <= bottom):
            raise ValueError("crop_box 必须涵盖提示框")
        prompt = {"boxes_xywh": [[(l - x) / w, (t - y) / h, (r - l) / w, (b - t) / h]],
                  "box_labels": [1]}
        if "text" in spec:
            prompt["text_str"] = spec["text"].strip()
        return crop, prompt

    if not isinstance(spec["points"], list):
        raise ValueError("points 应为采样点列表")
    coords, labels = [], []
    for point in spec["points"]:
        if not (isinstance(point, list) and len(point) == 3
                and all(type(n) is int for n in point) and point[2] in (0, 1)
                and 0 <= point[0] < preview[0] and 0 <= point[1] < preview[1]):
            raise ValueError("采样点应为画面内的 [x, y, 1 或 0]")
        # Point coordinates refer to pixel centres. Boxes use pixel edges.
        u = ((point[0] + 0.5) * size[0] / preview[0] - x) / w
        v = ((point[1] + 0.5) * size[1] / preview[1] - y) / h
        if not (0 <= u < 1 and 0 <= v < 1):
            raise ValueError("crop_box 必须涵盖所有采样点")
        coords.append([u, v])
        labels.append(point[2])
    if 1 not in labels:
        raise ValueError("points 至少需要一个前景点")
    return crop, {"points": coords, "point_labels": labels, "obj_id": 1, "rel_coordinates": True}


def plan_regions(
    root: Path, groups: Bursts, burst_id: int, regions: list[dict], *, key_weights: dict | None = None,
) -> tuple[list[Job], list[dict]]:
    """Validate the whole burst, including propagated IDs, before loading the model."""
    root = root.resolve(strict=True)
    jobs, direct = [], []
    used = set()
    grouped = group_regions(groups, burst_id, regions, allow_sam31=True, key_weights=key_weights)
    for index, name, items in grouped:
        if (all(item.get("region_type") == "exclude" for item in items)
                and not any(frame == index for frame, _ in used)):
            raise ValueError(f"第 {index} 张只有 exclude，需要至少一个整体或重点区域")
        size = _oriented_size(root, name)
        for item in items:
            rid = item["region_id"]
            if (index, rid) in used:
                raise ValueError(f"第 {index} 张的 region_id 与跟踪范围重复：{rid}")
            if "sam31" not in item:
                raster_regions([item], size)
                direct.append({**item, "source": name})
                continue
            spec = item["sam31"]
            if not isinstance(spec, dict):
                raise ValueError(f"区域 {rid} 的 sam31 应为对象")
            end = spec.get("track_to", index)
            group = groups[burst_id - 1]
            if type(end) is not int or not index <= end <= len(group):
                raise ValueError(f"区域 {rid} 的 track_to 应介于 {index} 和 {len(group)}")
            sources = group[index - 1:end]
            if any(_oriented_size(root, src) != size for src in sources[1:]):
                raise ValueError(f"区域 {rid} 跟踪范围内的原片转正后尺寸不一致")
            try:
                crop, prompt = _prompt(item, size)
            except ValueError as error:
                raise ValueError(f"第 {index} 张区域 {rid}：{error}") from error
            jobs.append(Job(rid, item.get("region_type", "general"), index, sources,
                            size, crop, prompt, spec.get("fill_hole_area"), spec.get("dilate_px")))
            used.update((frame, rid) for frame in range(index, end + 1))
    if not jobs:
        raise ValueError("没有 sam31 提示，Direct 请求可直接用于评分或抽查")
    return jobs, direct


def _prepare_images(root: Path, job: Job, directory: Path) -> Size:
    for offset, source in enumerate(job.sources):
        with open_photo(_photo(root, source)) as image:
            ImageOps.exif_transpose(image, in_place=True)
            if image.size != job.oriented_size:
                raise ValueError(f"{source} 的尺寸已发生变化")
            tile = image.crop(job.crop_box)
        tile.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
        tile = tile.convert("RGB")
        tile.info.clear()
        tile.save(directory / f"{offset:05d}.jpg", quality=98, subsampling=0)
    return tile.size


def _refine_mask(mask: Image.Image, job: Job) -> tuple[Image.Image, dict]:
    """Only add pixels. Work on the returned tile, before mapping to the original."""
    pixels = np.array(mask, dtype=np.uint8)
    area = cv2.countNonZero(pixels)
    limit = job.fill_hole_area if job.fill_hole_area is not None else area // 1000
    # A one-pixel rim can dominate a small feature. Leave those edges alone by default.
    radius = job.dilate_px if job.dilate_px is not None else int(area >= 256 ** 2)
    settings = {"fill_hole_area": limit, "dilate_px": radius}
    if not limit and not radius:
        return mask, settings

    # Background connected to any tile edge is exterior, even if the subject
    # crosses the crop and separates it into multiple components.
    count, labels, stats, _ = cv2.connectedComponentsWithStats(1 - pixels, connectivity=8)
    exterior = np.zeros(count, dtype=bool)
    exterior[labels[[0, -1], :]] = True
    exterior[labels[:, [0, -1]]] = True
    exterior[0] = False  # original foreground
    if limit:
        fill = ~exterior & (stats[:, cv2.CC_STAT_AREA] <= limit)
        fill[0] = False
        pixels[fill[labels]] = 1
    if radius:
        diameter = 2 * radius + 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (diameter, diameter))
        # Preserve large openings (e.g. a tail rotor) even at their edges.
        expanded = cv2.dilate(pixels, kernel)
        np.copyto(pixels, expanded, where=exterior[labels])
    return Image.fromarray(pixels.astype(bool)), settings


def write_masks(
    destination: Path, root: Path, burst_id: int, jobs: list[Job], direct: list[dict],
    predict: Callable[[Path, dict, int], Iterable[Image.Image]],
    *, key_weights: dict | None = None,
) -> int:
    """One compact binary PNG per frame and region. Discard temporary model inputs."""
    root = root.resolve(strict=True)
    regions = direct.copy()
    with new_zip(destination) as archive:
        for number, job in enumerate(jobs, 1):
            with TemporaryDirectory(prefix="sam31-") as folder:
                directory = Path(folder)
                expected = _prepare_images(root, job, directory)
                try:
                    masks = predict(directory, job.prompt, len(job.sources))
                except (RuntimeError, ValueError) as error:
                    raise ValueError(f"{job.sources[0]} 区域 {job.region_id}：{error}") from error
                for offset, (source, mask) in enumerate(zip(job.sources, masks, strict=True)):
                    index = job.frame_id + offset
                    if mask.mode != "1" or mask.size != expected or not mask.getbbox():
                        raise ValueError(f"{source} 区域 {job.region_id} 的二值蒙版为空或尺寸错误")
                    mask, settings = _refine_mask(mask, job)
                    filename = f"masks/{number:04d}_{index:04d}.png"
                    with archive.open(filename, "w") as stream:
                        mask.save(stream, "PNG")
                    regions.append({
                        "frame_id": index, "source": source, "region_id": job.region_id,
                        "region_type": job.region_type,
                        "mask": {"file": filename, "oriented_size": job.oriented_size,
                                 "crop_box": job.crop_box, "seed_frame": job.frame_id,
                                 "model": "sam3.1", "mask_size": expected, **settings},
                    })
        regions.sort(key=lambda r: r["frame_id"])
        request = {"burst_id": burst_id, "regions": regions}
        if key_weights is not None:
            request["key_weights"] = key_weights
        archive.writestr("regions.json", json.dumps(request, ensure_ascii=False, indent=2) + "\n")
    return len(regions) - len(direct)
