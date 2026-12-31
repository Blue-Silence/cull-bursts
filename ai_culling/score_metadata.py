"""Human-readable EXIF and embedded XMP scores for each full-resolution JPEG or PNG review copy."""

import io
import json
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from PIL import ExifTags, Image, TiffImagePlugin, TiffTags

from .aesthetics import score_text
from .rankings import rank_text

_SCHEMA = "ai_culling_scores_v1"
_NAMESPACE = "urn:ai-culling:scores:1.0/"
_SCORES = f"{{{_NAMESPACE}}}Scores"
# Honeyview 5.38 reads UNICODE UserComment as big-endian even with a little-endian
# BOM. Match the TIFF directories to the text. XPComment always stays UTF-16LE.
_TIFF_ORDER = b"MM"


@dataclass(frozen=True)
class ScoreMetadata:
    exif: bytes  # TIFF without the JPEG Exif identifier
    xmp: bytes   # UTF-8 XML shared by JPEG APP1 and PNG iTXt


def _xmp(payload: dict) -> bytes:
    data = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        f'<rdf:Description rdf:about="" xmlns:aic="{_NAMESPACE}">'
        f'<aic:Scores>{escape(data)}</aic:Scores>'
        '</rdf:Description></rdf:RDF></x:xmpmeta>'
    ).encode("utf-8")


def read_score_metadata(image: Image.Image) -> dict:
    """Read only the project's namespaced XMP property. Comments are display text."""
    packet = image.info.get("xmp")
    if not packet:
        raise ValueError("图片中没有 XMP，请使用保留元数据的全尺寸评分图")
    try:
        root = ET.fromstring(packet)
    except (ET.ParseError, LookupError) as exc:
        raise ValueError("无法解析评分图的 XMP") from exc
    # Simple XMP text properties can also be serialized as RDF attributes.
    values = [node.text for node in root.iter(_SCORES)]
    values.extend(node.attrib[_SCORES] for node in root.iter() if _SCORES in node.attrib)
    if len(values) != 1 or not values[0]:
        raise ValueError("XMP 中需要且仅能有一项非空的 aic:Scores")
    try:
        data = json.loads(values[0])
    except json.JSONDecodeError as exc:
        raise ValueError("XMP 中的 aic:Scores 不是有效 JSON") from exc
    if not isinstance(data, dict) or data.get("schema") != _SCHEMA:
        raise ValueError("不支持的 AI Culling 评分格式")
    return data


def _camera_ifds(raw: bytes, size: tuple[int, int]):
    """Re-encode typed fields in MM order. Never reuse TIFF offsets or old previews."""
    base, ifd = ExifTags.Base, ExifTags.IFD
    raw = raw.removeprefix(b"Exif\0\0")
    stream = io.BytesIO(raw)

    def directory(group, offset, excluded):
        dest = TiffImagePlugin.ImageFileDirectory_v2(prefix=_TIFF_ORDER, group=group)
        if offset:
            src = TiffImagePlugin.ImageFileDirectory_v2(ifh=raw[:8], group=group)
            stream.seek(offset)
            src.load(stream)
            for tag in src:
                if tag not in excluded:
                    dest.tagtype[tag] = src.tagtype[tag]
                    dest[tag] = src[tag]
        return dest

    # Structural TIFF tags point at the old raster, thumbnail or separate metadata.
    storage = {273, 279, 288, 289, 324, 325, 330, 513, 514, 700, 33723, 34377, 34675}
    first = TiffImagePlugin.ImageFileDirectory_v2(ifh=raw[:8]).next if raw else 0
    exif = directory(None, first, storage | {base.ImageDescription, base.XPComment, base.UserComment})
    sub = directory(ifd.Exif, exif.get(ifd.Exif), {base.UserComment})
    gps = directory(ifd.GPSInfo, exif.get(ifd.GPSInfo), set())
    interop = directory(ifd.Interop, sub.get(ifd.Interop), set())
    for tag, dimension in zip((base.ImageWidth, base.ImageLength), size):
        if tag in exif:
            exif[tag] = dimension
    sub[base.ExifImageWidth], sub[base.ExifImageHeight] = size
    return exif, sub, gps, interop


def _exif(summary: str, description: str, image: Image.Image) -> bytes:
    exif, sub, gps, interop = _camera_ifds(image.info.get("source_exif", b""), image.size)
    exif[ExifTags.Base.Orientation] = 1
    exif.setdefault(ExifTags.Base.Software, "AI Culling")
    exif[ExifTags.Base.ImageDescription] = description.encode("ascii", "backslashreplace").decode("ascii")
    exif[ExifTags.Base.XPComment] = (summary + "\0").encode("utf-16le")
    sub.tagtype[ExifTags.Base.UserComment] = TiffTags.UNDEFINED
    sub[ExifTags.Base.UserComment] = b"UNICODE\0" + summary.encode("utf-16be")
    # Reserve fixed-width pointers before calculating offsets, including nested IFDs.
    links = [(exif, ExifTags.IFD.Exif, sub), (exif, ExifTags.IFD.GPSInfo, gps),
             (sub, ExifTags.IFD.Interop, interop)]
    for parent, tag, child in links:
        if child:
            parent.tagtype[tag] = TiffTags.LONG
            parent[tag] = 0
        elif tag in parent:
            del parent[tag]
    offset = 8 + len(exif.tobytes(8))
    for parent, tag, child in links:
        if child:
            parent[tag] = offset
            offset += len(child.tobytes(offset))
    stream = io.BytesIO()
    exif.save(stream)
    for _, _, child in links:
        if child:
            child.save(stream)
    return stream.getvalue()


def score_metadata(scores: dict, frame: dict, records: list[dict], burst_size: int,
                   image: Image.Image) -> ScoreMetadata:
    """Keep capture data alongside fresh review comments and the score packet."""
    general, key = frame["general_sharpness"], frame["key_sharpness"]

    def value(score: dict | None) -> str:
        return f"{score['tenengrad']:.2f}" if score is not None else "--"

    ranks = frame["ranks"]
    weighted = frame["weighted_key_score"]
    number = f"{weighted:.2f}" if weighted is not None else "--"
    description, comment = [], []
    review = {}
    if "aesthetic_score" in frame:
        score = frame["aesthetic_score"]
        review = {"aesthetic_score": score, "aesthetic_reason": frame["aesthetic_reason"]}
        reason = " ".join(frame["aesthetic_reason"].split())
        result = f"{score_text(score)} {rank_text(ranks['aesthetic_score'])}" if score is not None else "--"
        description.append(f"Aesthetic {result}")
        comment.append(f"美学 {result}" if score is not None else "美学待评")
        if reason:
            comment.append(reason)
    if "selection" in frame:
        choice = review["selection"] = frame["selection"]
        tier = choice["tier"].title()
        comment.insert(0, f"{tier} · {choice['reason']}")
        description.insert(0, tier)
    for en, zh, metric, display in (
        ("General", "整体锐度", "general_sharpness", value(general)),
        ("Key", "重点锐度", "key_sharpness", value(key)),
        ("Weighted Key", "加权特征", "weighted_key_score", number),
    ):
        result = f"{display} {rank_text(ranks[metric])}" if ranks[metric] else display
        description.append(f"{en} {result}")
        comment.append(f"{zh} {result}")
    if "group_name" in frame:
        description.append(f"Group {frame['group_name']}")
        comment.append(f"组号 {frame['group_name']}")
    elif "subject_group_count" in frame:
        group_number = f"{frame['subject_group']}/{frame['subject_group_count']}"
        description.append(f"Group {group_number}")
        comment.append(f"分组 {group_number}")
    if "key_location" in frame:
        # Export filenames only, just as for the original photo.
        def basename(origin):
            return {**origin, "source": Path(origin["source"]).name}

        location = frame["key_location"]
        ref = basename(location["reference"])
        via = {k: basename(v) for k, v in location["via"].items()}
        review["key_location"] = {**location, "reference": ref, "via": via}
        label = f"#{ref['frame_id']} {ref['source']}"
        comment.append(("主参考（本张） " if location["is_reference"] else "主参考 ") + label)
        description.append(("Reference (self) " if location["is_reference"] else "Reference ") + label)
        if via:
            neighbor = next(iter(via.values()))
            line = f"#{neighbor['frame_id']} {neighbor['source']} ({', '.join(via)})"
            comment.append("邻帧重试 " + line)
            description.append("Retry via " + line)
    summary = "\n".join(comment)
    details = ["Tenengrad"]
    regions = []
    for record in records:
        name, label = record["region_id"], record["label"]
        row = frame["region_scores"][name]
        regions.append({"label": label, **row})
        rank = f" {rank_text(row)}" if row["count"] > 1 else ""
        details.append(f"{label} {' '.join(name.split())} {value(row)}{rank}")
    payload = {
        "summary": summary,
        **review,
        "weighted_key_score": weighted,
        "schema": _SCHEMA,
        "method": scores["method"],
        "metric": "tenengrad",
        "burst_id": scores["burst_id"],
        "burst_size": burst_size,
        "scored_count": len(scores["frames"]),
        "frame_id": frame["frame_id"],
        "source": Path(frame["source"]).name,
        "general_sharpness": general,
        "key_sharpness": key,
        "ranks": ranks,
        "key_weights": scores["key_weights"],
        "key_maxima": scores["key_maxima"],
        "key_outside_general_pixels": frame["key_outside_general_pixels"],
        "region_scores": regions,
    }
    if "exclusion_ids" in frame:
        payload.update(exclusion_ids=frame["exclusion_ids"], empty_regions=frame["empty_regions"])
    if "group_name" in frame:
        payload.update(batch_id=scores["batch_id"], group_name=frame["group_name"],
                       final_group_id=frame["final_group_id"], final_group_size=frame["final_group_size"],
                       final_scored_count=frame["final_scored_count"])
        for field in ("version", "piece"):
            if field in frame:
                payload[field] = frame[field]
    if "subject_group" in frame:
        group = scores["subject_groups"][frame["subject_group"] - 1]
        payload.update(subject_group=group["id"], subject_group_size=len(group["frame_ids"]),
                       subject_group_count=len(scores["subject_groups"]), key_maxima=group["key_maxima"],
                       subject_match=frame.get("subject_match"), subject_split=scores["subject_split"])
    return ScoreMetadata(_exif(summary, " | ".join(description + details), image), _xmp(payload))
