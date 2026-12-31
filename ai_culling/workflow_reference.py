"""One native-resolution subject recommendation per D segment, before drawing Keys."""

import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from .archives import new_folder, new_zip
from .key_locator import validate_rule
from .region_previews import draw_template_preview
from .regions import group_regions, read_region_request
from .sharpness import subject_tenengrad
from .workflow_exports import load, replace_json, save


def checkpoint_id(checkpoint):
    if not checkpoint:
        return None
    identity = [str(checkpoint.resolve())]
    if checkpoint.is_file():
        stat = checkpoint.stat()
        identity.extend((stat.st_size, stat.st_mtime_ns))
    return identity


def cache_digest(*values):
    data = json.dumps(values, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()[:24]


def _general_prompts(request):
    return [r for r in request["regions"] if "sam31" in r and r.get("region_type", "general") == "general"]


def _mask_cache(work, names, request, checkpoint):
    prompts = _general_prompts(request)
    if not prompts:
        return None
    key = cache_digest("SAM-general-1", names, prompts, checkpoint_id(checkpoint))
    return work / f"subjects_{request['burst_id']:04d}_{key}"


def reference_file(work, names, request, checkpoint):
    rule = request["locate_keys"]
    regions = [r for r in request["regions"] if r.get("region_type") != "key"]
    weights = checkpoint_id(checkpoint) if _general_prompts(request) else None
    key = cache_digest("reference-1", names, rule["subject"], regions, weights)
    return work / f"reference_{request['burst_id']:04d}_{key}" / "best.json"


def recommend(root, work, groups, request, checkpoint, segment):
    number = request["burst_id"]
    names = groups[number - 1]
    subject = request["locate_keys"]["subject"]
    if len(names) < 2 or not isinstance(subject, str) or not subject.strip():
        raise ValueError("主参考推荐需要至少两帧和有效的 subject")
    grouped = list(group_regions(groups, number, request["regions"], allow_sam31=True))
    if len(grouped) != len(names):
        raise ValueError("推荐主参考前须逐帧提供同名 General")
    for _, name, items in grouped:
        if any(not r.get("source") or r.get("region_type") == "key" for r in items):
            raise ValueError("首轮每个区域须有 source，只提交 General 和 Exclude。已有 Key 请补全定位规则")
        if not any(r.get("region_type", "general") == "general" and r["region_id"] == subject
                   for r in items):
            raise ValueError(f"{name} 缺少同名 General 主体 {subject}")
    cache = _mask_cache(work, names, request, checkpoint)
    if cache and not cache.exists():
        with new_folder(cache) as folder:
            segment(folder / "masks.zip", dict(burst_id=number, regions=_general_prompts(request)))
    path = reference_file(work, names, request, checkpoint)
    if not path.exists():
        regions = [r for r in request["regions"] if "sam31" not in r]
        if cache:
            regions.extend(read_region_request(cache / "masks.zip")["regions"])
        selected = [r for r in regions if r["region_id"] == subject or r.get("region_type") == "exclude"]
        rows = subject_tenengrad(root, groups, number, selected)
        if [r["source"] for r in rows] != names:
            raise ValueError("主参考预评分未覆盖本段所有照片")
        middle = (len(names) + 1) / 2
        best = min(rows, key=lambda r: (-r["tenengrad"], abs(r["frame_id"] - middle), r["frame_id"]))
        with new_folder(path.parent) as folder:
            save(folder / path.name, dict(subject=subject, **best))
    best = load(path)
    if names[best["frame_id"] - 1] != best["source"]:
        raise ValueError("主参考与当前缩略图清单不符")
    preview, size = _thumbnail(work, best["source"])
    return dict(burst_id=number, **best, preview=str(preview), preview_size=size)


def _thumbnail(work, source):
    frames = load(work / "thumbnails" / "manifest.json")["frames"]
    matches = [f for f in frames if f["source"] == source]
    if len(matches) != 1:
        raise ValueError("主参考与当前缩略图清单不符")
    image = matches[0]
    preview = (work / "thumbnails" / image["preview"]).resolve(strict=True)
    if preview.parent != (work / "thumbnails").resolve():
        raise ValueError("缩略图路径越界")
    return preview, image["preview_size"]


def review_templates(work, groups, request, approvals):
    """Bind visual sign-off to the actual reference image and the geometry D will propagate."""
    draft = request.copy()
    rule = draft.pop("locate_keys")
    number = draft["burst_id"]
    names = groups[number - 1]
    list(group_regions(groups, **draft, allow_sam31=True))
    validate_rule(draft, names, rule)
    ref = rule["reference_frame_id"]
    source = names[ref - 1]
    preview, size = _thumbnail(work, source)
    selected = {r["region_id"]: r for r in draft["regions"] if r["frame_id"] == ref}
    templates = [selected[k] for k in rule["keys"]]
    if any(r.get("source") != source or r.get("preview_size") != size for r in templates):
        raise ValueError("主参考模板的 source 和 preview_size 必须与本段实际预览一致")
    data = preview.read_bytes()
    identity = cache_digest("template-1", str(work), number, names, rule, templates, size,
                            hashlib.sha256(data).hexdigest())
    folder = work / f"template_{number:04d}_{identity}"
    path = folder / "reference.jpg"
    receipt = folder / "approved.json"
    if not folder.exists():
        with new_folder(folder) as stage:
            with Image.open(io.BytesIO(data)) as original:
                if list(original.size) != size:
                    raise ValueError("主参考预览尺寸被更改，请核对原始缩略图")
                image = original.convert("RGB")
            draw_template_preview(image, templates)
            image.save(stage / path.name, quality=97, subsampling=0)
    elif receipt.exists() and load(receipt)["review_id"] == identity:
        return None
    else:
        with Image.open(path) as check:
            if list(check.size) != size:
                raise ValueError(f"主参考核对图尺寸已变化，请恢复原尺寸文件：{path}")
        if identity in approvals:
            replace_json(receipt, dict(review_id=identity, frame_id=ref, source=source))
            return None
    return dict(burst_id=number, frame_id=ref, source=source, preview=str(path), preview_size=size,
                keys=rule["keys"], review_id=identity)


def resolve_masks(destination, work, names, request, checkpoint, segment):
    """Reuse only prompted General masks. Always take Direct geometry and weights from this draft."""
    cache = _mask_cache(work, names, request, checkpoint)
    if not cache or not cache.exists():
        segment(destination, request)
        return
    regions = [r for r in request["regions"] if "sam31" not in r]
    regions.extend(read_region_request(cache / "masks.zip")["regions"])
    keys = [r for r in request["regions"] if "sam31" in r and r.get("region_type") == "key"]
    if keys:
        with TemporaryDirectory(dir=destination.parent) as tmp:
            path = Path(tmp) / "keys.zip"
            segment(path, dict(burst_id=request["burst_id"], regions=keys))
            regions.extend(read_region_request(path)["regions"])
    regions.sort(key=lambda r: r["frame_id"])
    with new_zip(destination) as archive:
        for pos, region in enumerate(regions, 1):
            if "mask" in region:
                packed = region["mask"]
                filename = f"masks/{pos:04d}_{region['frame_id']:04d}.png"
                archive.writestr(filename, packed.png)
                region["mask"] = {**packed.metadata, "file": filename}
        resolved = {**request, "regions": regions}
        archive.writestr("regions.json", json.dumps(resolved, ensure_ascii=False, allow_nan=False))
