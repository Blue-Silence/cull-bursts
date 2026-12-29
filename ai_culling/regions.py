"""Shared region definitions, native-resolution masks and local pixel access."""

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

from PIL import Image, ImageOps

from .manifest import Bursts

Box = tuple[int, int, int, int]
Size = tuple[int, int]


@dataclass(frozen=True)
class RegionMasks:
    """Both masks share the pixel grid of bounds. Blocks outside the union are zero."""

    bounds: Box
    regions: list[dict]
    general_mask: Image.Image = field(repr=False)
    key_mask: Image.Image = field(repr=False)
    key_outside_general_pixels: int | None

    @property
    def has_general(self) -> bool:
        return any(r["region_type"] == "general" for r in self.regions)

    @property
    def has_key(self) -> bool:
        return any(r["region_type"] == "key" for r in self.regions)


@dataclass(frozen=True)
class RegionFrame:
    """One image window and its separate analysis masks. No encoded image required."""

    index: int
    source: str
    original_size: Size
    orientation: int
    oriented_size: Size
    pixels: Image.Image = field(repr=False)
    masks: RegionMasks


def read_region_request(path: Path) -> dict:
    request = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(request, dict) or set(request) != {"burst_id", "regions"}:
        raise ValueError("请求应为包含 burst_id 和 regions 的 JSON 对象")
    burst_id = request["burst_id"]
    if type(burst_id) is not int or burst_id < 1:
        raise ValueError("burst_id 必须是正整数")
    return request


def group_regions(
    groups: Bursts, burst_id: int, regions: list[dict]
) -> Iterator[tuple[int, str, list[dict]]]:
    """Bind the request to the current list before reading any pixels."""
    if type(burst_id) is not int or not 1 <= burst_id <= len(groups):
        raise ValueError(f"burst_id 必须是有效组号，当前清单共 {len(groups)} 组")
    if not isinstance(regions, list) or not regions:
        raise ValueError("regions 必须是非空的矩形列表")
    group = groups[burst_id - 1]
    by_frame: dict[int, dict[str, dict]] = {}
    allowed = {"frame_id", "region_id", "source", "region_type", "center", "size", "box", "preview_size"}
    for pos, region in enumerate(regions, 1):
        if not isinstance(region, dict) or region.keys() - allowed:
            raise ValueError(f"第 {pos} 个区域格式不正确或包含未知字段")
        index = region.get("frame_id")
        if type(index) is not int or not 1 <= index <= len(group):
            raise ValueError(f"第 {pos} 个区域的 frame_id 无效，第 {burst_id} 组共 {len(group)} 张")
        name = group[index - 1]
        if "source" in region and region["source"] != name:
            raise ValueError(f"第 {burst_id} 组第 {index} 张当前为 {name}，与请求的 source 不符")
        if region.get("region_type", "general") not in ("general", "key"):
            raise ValueError(f"第 {pos} 个区域的 region_type 必须是 general 或 key")
        region_id = region.get("region_id")
        if not isinstance(region_id, str) or not region_id.strip():
            raise ValueError(f"第 {pos} 个区域须提供非空字符串 region_id")
        frame = by_frame.setdefault(index, {})
        if region_id in frame:
            raise ValueError(f"第 {index} 张的 region_id 重复：{region_id}")
        frame[region_id] = region

    for index in sorted(by_frame):
        yield index, group[index - 1], list(by_frame[index].values())


def _size(value: object, key: str) -> Size:
    if not (
        isinstance(value, list) and len(value) == 2
        and all(type(n) is int and n > 0 for n in value)
    ):
        raise ValueError(f"{key} 应为两个正整数 [宽, 高]")
    return value[0], value[1]


def _rectangle(region: dict, size: Size) -> Box:
    """Map half-open input edges to the upright source, before clipping."""
    width, height = size
    if "box" in region:
        if "center" in region or "size" in region:
            raise ValueError("box 与 center、size 不能同时使用")
        box = region["box"]
        if not (isinstance(box, list) and len(box) == 4 and all(type(x) is int for x in box)):
            raise ValueError("box 应为四个整数 [左, 上, 右, 下]")
        left, top, right, bottom = box
        if left >= right or top >= bottom:
            raise ValueError("矩形的宽和高必须大于零")
        if "preview_size" in region:
            pw, ph = _size(region["preview_size"], "preview_size")
            # A proportional preview can differ by one pixel due to rounding.
            if abs(width * ph - height * pw) > max(width, height):
                raise ValueError("preview_size 与转正后的原片比例不符，请检查方向和尺寸")
            # Round outwards with integer arithmetic, including negative edges.
            return (
                left * width // pw, top * height // ph,
                -(-right * width // pw), -(-bottom * height // ph),
            )
        return left, top, right, bottom

    if "preview_size" in region:
        raise ValueError("preview_size 只能与 box 一起指定")
    center = region.get("center")
    if not (
        isinstance(center, list) and len(center) == 2
        and all(type(v) in (int, float) and 0 <= v <= 1 for v in center)
    ):
        raise ValueError("请指定 box 或范围在 0 到 1 的 center 坐标 [x, y]")
    w, h = _size(region.get("size"), "size")
    # Nearest integer origin, breaking ties toward the right and bottom.
    # A one-pixel request at exactly 1.0 selects the last pixel.
    left = min(width - 1, (2 * Fraction(str(center[0])) * width + 1 - w) // 2)
    top = min(height - 1, (2 * Fraction(str(center[1])) * height + 1 - h) // 2)
    return left, top, left + w, top + h


def resolve_regions(regions: list[dict], size: Size) -> list[dict]:
    """Resolve one frame's rectangles without allocating a pixel buffer."""
    if not isinstance(regions, list) or not regions:
        raise ValueError("每帧至少需要一个区域")
    width, height = size
    if type(width) is not int or type(height) is not int or min(size) < 1:
        raise ValueError("原片尺寸需要两个正整数")
    records = []
    seen = set()
    for region in regions:
        region_id = region.get("region_id") if isinstance(region, dict) else None
        if not isinstance(region_id, str) or not region_id.strip() or region_id in seen:
            raise ValueError("同一帧的 region_id 必须是非空且唯一的字符串")
        seen.add(region_id)
        if region.get("region_type", "general") not in ("general", "key"):
            raise ValueError(f"区域 {region_id} 的 region_type 必须是 general 或 key")
        try:
            requested = _rectangle(region, size)
        except ValueError as error:
            raise ValueError(f"区域 {region_id}：{error}") from error
        left, top, right, bottom = requested
        clipped = max(left, 0), max(top, 0), min(right, width), min(bottom, height)
        if clipped[0] >= clipped[2] or clipped[1] >= clipped[3]:
            raise ValueError(f"区域 {region_id} 完全位于画面之外")
        records.append({
            "region_id": region_id,
            "region_type": region.get("region_type", "general"),
            "input": {k: region[k] for k in ("center", "size", "box", "preview_size") if k in region},
            "source_box": clipped,
            "clipped": requested != clipped,
        })

    return records


def build_region_masks(
    regions: list[dict], size: Size, *, padding: int = 0
) -> RegionMasks:
    """Rasterize the overall union and the key subset on a common local grid."""
    if type(padding) is not int or padding < 0:
        raise ValueError("padding 必须是非负整数")
    records = resolve_regions(regions, size)
    boxes = [record["source_box"] for record in records]
    x0 = max(0, min(b[0] for b in boxes) - padding)
    y0 = max(0, min(b[1] for b in boxes) - padding)
    x1 = min(size[0], max(b[2] for b in boxes) + padding)
    y1 = min(size[1], max(b[3] for b in boxes) + padding)
    general = Image.new("L", (x1 - x0, y1 - y0), 0)
    key = Image.new("L", general.size, 0)
    for record in records:
        left, top, right, bottom = record["source_box"]
        local = left - x0, top - y0, right - x0, bottom - y0
        record["local_box"] = local
        target = key if record["region_type"] == "key" else general
        target.paste(255, local)

    # Every key pixel also contributes to the overall union, only once.
    # Track spillover so a bad annotation can be detected without losing pixels.
    outside = 0
    if not any(r["region_type"] == "general" for r in records):
        outside = None
        general.paste(key)
    elif any(r["region_type"] == "key" for r in records):
        before = general.histogram()[255]
        general.paste(255, (0, 0, *general.size), key)
        outside = general.histogram()[255] - before
    return RegionMasks((x0, y0, x1, y1), records, general, key, outside)


def _read_frame(
    root: Path, name: str, index: int, regions: list[dict], padding: int
) -> RegionFrame:
    source = (root / name).resolve(strict=True)
    if not source.is_relative_to(root):
        raise ValueError("路径指向照片根目录之外")
    with Image.open(source, formats=["JPEG"]) as image:
        original_size = image.size
        orientation = image.getexif().get(274, 1)
        profile = image.info.get("icc_profile") if image.mode == "RGB" else None
        ImageOps.exif_transpose(image, in_place=True)
        oriented_size = image.size
        masks = build_region_masks(regions, oriented_size, padding=padding)
        # Keep the actual pixels in gaps and margins for neighborhood operations.
        pixels = image.crop(masks.bounds)
    if pixels.mode != "RGB":
        pixels = pixels.convert("RGB")
    pixels.info.clear()
    if profile:
        pixels.info["icc_profile"] = profile
    return RegionFrame(index, name, original_size, orientation, oriented_size, pixels, masks)


def get_region_frames(
    root: Path, groups: Bursts, burst_id: int, regions: list[dict], *, padding: int = 0
) -> Iterator[RegionFrame]:
    """Stream unmodified RGB windows with masks for local computation only."""
    root = root.resolve(strict=True)
    for index, name, frame_regions in group_regions(groups, burst_id, regions):
        try:
            frame = _read_frame(root, name, index, frame_regions, padding)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
            raise ValueError(f"第 {burst_id} 组第 {index} 张 {name}：{error}") from error
        yield frame
