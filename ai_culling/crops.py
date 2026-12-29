"""Render a union of regions in the upright, full-resolution JPEG pixel grid."""

import io
from collections.abc import Iterator
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

from PIL import Image, ImageOps

from .archives import write_image_zip
from .manifest import Bursts

Box = tuple[int, int, int, int]
Size = tuple[int, int]


@dataclass(frozen=True)
class Crop:
    index: int
    source: str
    original_size: Size
    orientation: int
    oriented_size: Size
    crop_box: Box
    regions: list[dict]
    png: bytes = field(repr=False)

    @property
    def filename(self) -> str:
        return f"{self.index:04d}_{Path(self.source).stem}.png"

    def metadata(self) -> dict:
        left, top, right, bottom = self.crop_box
        return {
            "index": self.index,
            "source": self.source,
            "crop": self.filename,
            "original_size": self.original_size,
            "orientation": self.orientation,
            "oriented_size": self.oriented_size,
            "crop_box": self.crop_box,
            "crop_size": (right - left, bottom - top),
            "regions": self.regions,
        }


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


def _region_mask(regions: list[dict], size: Size) -> tuple[Box, Image.Image, list[dict]]:
    """Rasterize only the enclosing rectangle. The image compositor is shape-independent."""
    width, height = size
    records = []
    for region in regions:
        region_id = region["region_id"]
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
            "input": {k: region[k] for k in ("center", "size", "box", "preview_size") if k in region},
            "source_box": clipped,
            "clipped": requested != clipped,
        })

    boxes = [record["source_box"] for record in records]
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
    mask = Image.new("L", (x1 - x0, y1 - y0), 0)
    for record in records:
        left, top, right, bottom = record["source_box"]
        local = left - x0, top - y0, right - x0, bottom - y0
        record["local_box"] = local
        mask.paste(255, local)
    return (x0, y0, x1, y1), mask, records


def _render(root: Path, name: str, index: int, regions: list[dict]) -> Crop:
    source = (root / name).resolve(strict=True)
    if not source.is_relative_to(root):
        raise ValueError("路径指向照片根目录之外")
    with Image.open(source, formats=["JPEG"]) as image:
        original_size = image.size
        orientation = image.getexif().get(274, 1)
        profile = image.info.get("icc_profile") if image.mode == "RGB" else None
        # Decode at native resolution; rotate/mirror axes exactly as for previews.
        ImageOps.exif_transpose(image, in_place=True)
        oriented_size = image.size
        bounds, mask, records = _region_mask(regions, oriented_size)
        pixels = image.crop(bounds)

    # Use a fresh transparent canvas so even hidden RGB bytes reveal no background.
    canvas = Image.new("RGBA", mask.size)
    if pixels.mode != "RGB":
        pixels = pixels.convert("RGB")
    canvas.paste(pixels, (0, 0), mask)
    data = io.BytesIO()
    canvas.save(data, "PNG", icc_profile=profile)
    return Crop(index, name, original_size, orientation, oriented_size, bounds, records, data.getvalue())


def get_burst_crops(
    root: Path, groups: Bursts, burst_id: int, regions: list[dict]
) -> Iterator[Crop]:
    """Yield one PNG per requested frame, in manifest order. IDs start at one."""
    if type(burst_id) is not int or not 1 <= burst_id <= len(groups):
        raise ValueError(f"burst_id 必须是有效组号，当前清单共 {len(groups)} 组")
    if not isinstance(regions, list) or not regions:
        raise ValueError("regions 必须是非空的矩形列表")
    group = groups[burst_id - 1]
    by_frame: dict[int, dict[str, dict]] = {}
    allowed = {"frame_id", "region_id", "source", "center", "size", "box", "preview_size"}
    for pos, region in enumerate(regions, 1):
        if not isinstance(region, dict) or region.keys() - allowed:
            raise ValueError(f"第 {pos} 个区域格式不正确或包含未知字段")
        index = region.get("frame_id")
        if type(index) is not int or not 1 <= index <= len(group):
            raise ValueError(f"第 {pos} 个区域的 frame_id 无效，第 {burst_id} 组共 {len(group)} 张")
        name = group[index - 1]
        if "source" in region and region["source"] != name:
            raise ValueError(f"第 {burst_id} 组第 {index} 张当前为 {name}，与请求的 source 不符")
        region_id = region.get("region_id")
        if not isinstance(region_id, str) or not region_id.strip():
            raise ValueError(f"第 {pos} 个区域须提供非空字符串 region_id")
        frame = by_frame.setdefault(index, {})
        if region_id in frame:
            raise ValueError(f"第 {index} 张的 region_id 重复：{region_id}")
        frame[region_id] = region

    root = root.resolve(strict=True)
    for index in sorted(by_frame):
        name = group[index - 1]
        try:
            crop = _render(root, name, index, list(by_frame[index].values()))
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
            raise ValueError(f"第 {burst_id} 组第 {index} 张 {name}：{error}") from error
        yield crop


def write_crop_zip(
    destination: Path, root: Path, groups: Bursts, burst_id: int, regions: list[dict]
) -> int:
    crops = get_burst_crops(root, groups, burst_id, regions)
    header = {"burst_id": burst_id, "box_format": "xyxy_half_open", "space": "oriented_pixels"}
    return write_image_zip(destination, header, ((c.filename, c.png, c.metadata()) for c in crops))
