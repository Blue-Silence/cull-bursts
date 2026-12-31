"""Shared region definitions, native-resolution masks and local pixel access."""

import io
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from PIL import Image, ImageOps

from .curves import CURVES, raster_curve
from .manifest import Bursts
from .photos import open_photo
from .polygons import normalize_rings, raster_polygon
from .rankings import normalized_weights

Box = tuple[int, int, int, int]
Size = tuple[int, int]
TEMPLATE_KEYS = {"box", "polygon"} | CURVES
SHAPE_KEYS = {"center", "size", "holes"} | TEMPLATE_KEYS
GEOMETRY_KEYS = SHAPE_KEYS | {"preview_size", "union"}
REGION_TYPES = ("general", "key", "exclude")


def _validate_type(region: dict, label: str) -> None:
    if region.get("region_type", "general") not in REGION_TYPES:
        raise ValueError(f"{label} 的 region_type 必须是 general、key 或 exclude")
    if region.get("region_type") == "exclude" and ("sam31" in region or "mask" in region):
        raise ValueError(f"{label} 的 exclude 只接受 Direct 几何")


@dataclass(frozen=True)
class RegionMasks:
    """Both masks share the pixel grid of bounds. Blocks outside the union are zero."""

    bounds: Box
    regions: list[dict]
    general_mask: Image.Image = field(repr=False)
    key_mask: Image.Image = field(repr=False)
    key_outside_general_pixels: int | None
    # Masks are local to each source_box. Plain rectangles need no extra array.
    detail_masks: dict[str, Image.Image] = field(default_factory=dict, repr=False)
    exclusion_ids: list[str] = field(default_factory=list)
    empty_regions: list[dict] = field(default_factory=list)

    @property
    def has_general(self) -> bool:
        return any(r["region_type"] == "general" for r in self.regions)

    @property
    def has_key(self) -> bool:
        return any(r["region_type"] == "key" for r in self.regions)

    def subject_mask(self) -> Image.Image | None:
        """Explicit General union, excluding any Key spill added for sharpness."""
        if not self.has_general:
            return None
        if not self.key_outside_general_pixels:
            return self.general_mask
        result = Image.new("L", self.general_mask.size)
        for record in self.regions:
            if record["region_type"] == "general":
                result.paste(255, record["local_box"], self.detail_masks.get(record["region_id"]))
        return result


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


@dataclass(frozen=True)
class _PackedMask:
    metadata: dict
    png: bytes = field(repr=False)

    def raster(self, size: Size) -> tuple[Box, bool, Image.Image]:
        if _size(self.metadata.get("oriented_size"), "oriented_size") != size:
            raise ValueError("蒙版与转正后的原片尺寸不符")
        crop, clipped, _ = _shape({"box": self.metadata.get("crop_box")}, size, None)
        if clipped:
            raise ValueError("蒙版裁切范围超出画面")
        x, y, right, bottom = crop
        expected = _size(self.metadata.get("mask_size"), "mask_size")
        with Image.open(io.BytesIO(self.png), formats=["PNG"]) as image:
            if (image.mode != "1" or image.size != expected
                    or image.width > right - x or image.height > bottom - y):
                raise ValueError("二值 PNG 蒙版格式或尺寸与索引不符")
            native = image.resize((right - x, bottom - y), Image.Resampling.NEAREST)
        bounds = native.getbbox()
        if bounds is None:
            raise ValueError("蒙版为空")
        left, top, right, bottom = bounds
        return (x + left, y + top, x + right, y + bottom), False, native.crop(bounds).convert("L")


def _validate_weights(weights: dict, regions: list[dict]) -> None:
    if not isinstance(weights, dict) or not isinstance(regions, list):
        raise ValueError("key_weights 应为对象，regions 应为列表")
    names = {r["region_id"] for r in regions if isinstance(r, dict)
             and r.get("region_type") == "key" and isinstance(r.get("region_id"), str)}
    normalized_weights(weights, names)


def _parse_request(data: str, *, workflow: bool = False) -> dict:
    return validate_request(json.loads(data), workflow=workflow)


def validate_request(request: dict, *, workflow: bool = False) -> dict:
    optional = {"key_weights", "locate_keys"} if workflow else {"key_weights"}
    if not isinstance(request, dict) or set(request) - optional != {"burst_id", "regions"}:
        raise ValueError("请求应为包含 burst_id 和 regions 的 JSON 对象")
    burst_id = request["burst_id"]
    if type(burst_id) is not int or burst_id < 1:
        raise ValueError("burst_id 必须是正整数")
    if "key_weights" in request:
        _validate_weights(request["key_weights"], request["regions"])
    if isinstance(request["regions"], list):
        return {**request, "regions": [normalize_rings(r) if isinstance(r, dict) else r
                                       for r in request["regions"]]}
    return request


def read_region_request(path: Path, *, workflow: bool = False) -> dict:
    """Only read masks inside the bundle. Never extract or follow external paths."""
    if path.suffix.lower() != ".zip":
        return _parse_request(path.read_text(encoding="utf-8-sig"), workflow=workflow)
    try:
        with ZipFile(path) as archive:
            request = _parse_request(archive.read("regions.json").decode("utf-8-sig"))
            if not isinstance(request["regions"], list):
                raise ValueError("regions 应为列表")
            for region in request["regions"]:
                if not isinstance(region, dict) or "mask" not in region:
                    continue
                meta = region["mask"]
                if (not isinstance(meta, dict) or not isinstance(meta.get("file"), str)
                        or not region.get("source") or region.keys() & GEOMETRY_KEYS):
                    raise ValueError("蒙版需要独立的几何定义和原片路径")
                region["mask"] = _PackedMask(meta, archive.read(meta["file"]))
            return request
    except (BadZipFile, KeyError, RuntimeError) as error:
        raise ValueError(f"蒙版包无效或缺少文件：{error}") from error


def group_regions(
    groups: Bursts, burst_id: int, regions: list[dict], *, allow_sam31: bool = False,
    key_weights: dict | None = None,
) -> Iterator[tuple[int, str, list[dict]]]:
    """Bind the request to the current list before reading any pixels."""
    if type(burst_id) is not int or not 1 <= burst_id <= len(groups):
        raise ValueError(f"burst_id 必须是有效组号，当前清单共 {len(groups)} 组")
    if not isinstance(regions, list) or not regions:
        raise ValueError("regions 必须是非空的区域列表")
    if key_weights is not None:
        _validate_weights(key_weights, regions)
    group = groups[burst_id - 1]
    by_frame: dict[int, dict[str, dict]] = {}
    allowed = {"frame_id", "region_id", "source", "region_type"} | GEOMETRY_KEYS
    if allow_sam31:
        allowed.add("sam31")
    for pos, region in enumerate(regions, 1):
        if not isinstance(region, dict):
            raise ValueError(f"第 {pos} 个区域格式不正确或包含未知字段")
        _validate_type(region, f"第 {pos} 个区域")
        if "sam31" in region and not allow_sam31:
            raise ValueError("请先用 tools.segment_regions 分割，再传入生成的蒙版 ZIP")
        extra = region.keys() - allowed
        if extra and not (extra == {"mask"} and isinstance(region.get("mask"), _PackedMask)):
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

    for index in sorted(by_frame):
        yield index, group[index - 1], list(by_frame[index].values())


def _size(value: object, key: str) -> Size:
    if not (
        isinstance(value, list) and len(value) == 2
        and all(type(n) is int and n > 0 for n in value)
    ):
        raise ValueError(f"{key} 应为两个正整数 [宽, 高]")
    return value[0], value[1]


def _rectangle(region: dict, size: Size, preview: Size | None) -> Box:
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
        if preview is not None:
            pw, ph = preview
            # Round outwards with integer arithmetic, including negative edges.
            return (
                left * width // pw, top * height // ph,
                -(-right * width // pw), -(-bottom * height // ph),
            )
        return left, top, right, bottom

    if preview is not None:
        raise ValueError("center 和 size 使用原片尺寸，不能与 preview_size 一起指定")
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


def _shape(shape: dict, size: Size, preview: Size | None) -> tuple[Box, bool, Image.Image | None]:
    curves = shape.keys() & CURVES
    if curves:
        if len(shape.keys() & SHAPE_KEYS) != 1:
            raise ValueError("圆、椭圆或线段不能和其他形状参数同时指定，请用 union")
        kind = curves.pop()
        return raster_curve(kind, shape[kind], size, preview or size)
    if "polygon" in shape:
        if shape.keys() & {"center", "size", "box"}:
            raise ValueError("polygon 不能与矩形参数同时使用")
        return raster_polygon(shape["polygon"], shape.get("holes", []), size, preview or size)
    if "holes" in shape:
        raise ValueError("holes 必须与 polygon 一起指定")
    requested = _rectangle(shape, size, preview)
    left, top, right, bottom = requested
    box = max(left, 0), max(top, 0), min(right, size[0]), min(bottom, size[1])
    if box[0] >= box[2] or box[1] >= box[3]:
        raise ValueError("矩形完全位于画面之外")
    return box, requested != box, None


def _bounds(boxes: list[Box]) -> Box:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def _local(box: Box, x: int, y: int) -> Box:
    return box[0] - x, box[1] - y, box[2] - x, box[3] - y


def preview_space(region: dict, size: Size) -> Size | None:
    preview = None
    if "preview_size" in region:
        preview = _size(region["preview_size"], "preview_size")
        # A proportional preview can differ by one pixel due to rounding.
        if abs(size[0] * preview[1] - size[1] * preview[0]) > max(size):
            raise ValueError("preview_size 与转正后的原片比例不符，请检查方向和尺寸")
    return preview


def _geometry(region: dict, size: Size) -> tuple[Box, bool, Image.Image | None]:
    if "sam31" in region:
        raise ValueError("请先用 tools.segment_regions 生成蒙版")
    if "mask" in region:
        if not isinstance(region["mask"], _PackedMask) or region.keys() & GEOMETRY_KEYS:
            raise ValueError("蒙版必须单独从蒙版包读取")
        return region["mask"].raster(size)
    preview = preview_space(region, size)
    if "union" not in region:
        return _shape(region, size, preview)
    parts = region["union"]
    if region.keys() & SHAPE_KEYS or not isinstance(parts, list) or not parts:
        raise ValueError("union 应单独指定为非空形状列表")
    if any(not isinstance(p, dict) or p.keys() - SHAPE_KEYS for p in parts):
        raise ValueError("union 内只接受单个 Direct 形状，preview_size 在外层指定")
    draws = [_shape(p, size, preview) for p in parts]
    box = _bounds([b for b, _, _ in draws])
    mask = Image.new("L", (box[2] - box[0], box[3] - box[1]))
    for bounds, _, part in draws:
        mask.paste(255, _local(bounds, box[0], box[1]), part)
    return box, any(clipped for _, clipped, _ in draws), mask


def raster_regions(
    regions: list[dict], size: Size
) -> tuple[list[dict], dict[str, Image.Image]]:
    """Keep box-local masks separate from the JSON-serializable metadata."""
    if not isinstance(regions, list) or not regions:
        raise ValueError("每帧至少需要一个区域")
    width, height = size
    if type(width) is not int or type(height) is not int or min(size) < 1:
        raise ValueError("原片尺寸需要两个正整数")
    records = []
    detail_masks = {}
    seen = set()
    for region in regions:
        region_id = region.get("region_id") if isinstance(region, dict) else None
        if not isinstance(region_id, str) or not region_id.strip() or region_id in seen:
            raise ValueError("同一帧的 region_id 必须是非空且唯一的字符串")
        seen.add(region_id)
        _validate_type(region, f"区域 {region_id}")
        try:
            box, clipped, mask = _geometry(region, size)
        except ValueError as error:
            raise ValueError(f"区域 {region_id}：{error}") from error
        if mask is not None:
            detail_masks[region_id] = mask
        records.append({
            "region_id": region_id,
            "region_type": region.get("region_type", "general"),
            "input": ({"mask": region["mask"].metadata} if "mask" in region else
                      {k: v for k, v in region.items() if k in GEOMETRY_KEYS}),
            "source_box": box,
            "clipped": clipped,
        })

    return records, detail_masks


def prepare_regions(
    regions: list[dict], size: Size
) -> tuple[list[dict], dict[str, Image.Image]]:
    """Subtract the same Direct exclusions from every native region before any pooling."""
    return subtract_exclusions(*raster_regions(regions, size))


def subtract_exclusions(records, details):
    """Consume rasterized records after any display-only use of the intact subject."""
    cuts = [r for r in records if r["region_type"] == "exclude"]
    if not cuts:
        return records, details

    # (G | K) - E == (G - E) | (K - E). Work inside each positive region
    # so a large exclusion never expands the photo window or changes the source.
    kept, masks = [], {}
    for record in records:
        if record["region_type"] == "exclude":
            continue
        name = record["region_id"]
        x, y, right, bottom = record["source_box"]
        mask = details.get(name)
        for cut in cuts:
            l, t, r, b = cut["source_box"]
            if l >= right or t >= bottom or r <= x or b <= y:
                continue
            if mask is None:
                mask = Image.new("L", (right - x, bottom - y), 255)
            mask.paste(0, _local(cut["source_box"], x, y), details.get(cut["region_id"]))
        if mask is not None:
            bounds = mask.getbbox()
            if bounds is None:
                continue
            if bounds != (0, 0, *mask.size):
                l, t, r, b = bounds
                record["source_box"] = (x + l, y + t, x + r, y + b)
                mask = mask.crop(bounds)
            masks[name] = mask
        kept.append(record)
    if not kept:
        raise ValueError("扣除 exclude 后没有有效选区，请检查排除范围")
    return kept, masks


def resolve_regions(regions: list[dict], size: Size) -> list[dict]:
    """Resolve one frame's geometry and return only its serializable records."""
    return prepare_regions(regions, size)[0]


def build_region_masks(
    regions: list[dict], size: Size, *, padding: int = 0
) -> RegionMasks:
    """Rasterize the overall union and the key subset on a common local grid."""
    if type(padding) is not int or padding < 0:
        raise ValueError("padding 必须是非负整数")
    records, details = prepare_regions(regions, size)
    left, top, right, bottom = _bounds([record["source_box"] for record in records])
    x0, y0 = max(0, left - padding), max(0, top - padding)
    x1, y1 = min(size[0], right + padding), min(size[1], bottom + padding)
    general = Image.new("L", (x1 - x0, y1 - y0), 0)
    key = Image.new("L", general.size, 0)
    for record in records:
        local = _local(record["source_box"], x0, y0)
        record["local_box"] = local
        target = key if record["region_type"] == "key" else general
        target.paste(255, local, details.get(record["region_id"]))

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
    active = {r["region_id"] for r in records}
    exclusions = [r["region_id"] for r in regions if r.get("region_type") == "exclude"]
    empty = [{"region_id": r["region_id"], "region_type": r.get("region_type", "general")}
             for r in regions if r["region_id"] not in active and r.get("region_type") != "exclude"]
    return RegionMasks((x0, y0, x1, y1), records, general, key, outside, details, exclusions, empty)


def _read_frame(
    root: Path, name: str, index: int, regions: list[dict], padding: int
) -> RegionFrame:
    source = (root / name).resolve(strict=True)
    if not source.is_relative_to(root):
        raise ValueError("路径指向照片根目录之外")
    with open_photo(source) as image:
        original_size = image.size
        orientation = image.getexif().get(274, 1)
        profile = image.info.get("icc_profile") if image.mode in ("RGB", "RGBA") else None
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
    root: Path, groups: Bursts, burst_id: int, regions: list[dict], *, padding: int = 0,
    key_weights: dict | None = None,
) -> Iterator[RegionFrame]:
    """Stream unmodified RGB windows with masks for local computation only."""
    root = root.resolve(strict=True)
    for index, name, frame_regions in group_regions(groups, burst_id, regions, key_weights=key_weights):
        try:
            frame = _read_frame(root, name, index, frame_regions, padding)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
            raise ValueError(f"第 {burst_id} 组第 {index} 张 {name}：{error}") from error
        yield frame
