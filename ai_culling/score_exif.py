"""Self-contained TIFF metadata for each full-resolution JPEG or PNG review copy."""

import io
import json
from pathlib import Path

from PIL import ExifTags, TiffImagePlugin, TiffTags

from .aesthetics import score_text
from .rankings import rank_text

# JPEG APP1 has a two-byte length field and a six-byte Exif identifier.
MAX_JPEG_TIFF_BYTES = 65533 - len(b"Exif\0\0")
# Honeyview 5.38 reads UNICODE UserComment as big-endian even with a little-endian
# BOM. Match the TIFF directories to the text. XPComment always stays UTF-16LE.
_TIFF_ORDER = b"MM"


def _comment_ifd(payload: dict, summary: str, offset: int) -> bytes:
    """Windows can show UserComment ahead of XPComment. Lead with the readable summary."""
    sub = TiffImagePlugin.ImageFileDirectory_v2(prefix=_TIFF_ORDER, group=ExifTags.IFD.Exif)
    # Pillow otherwise infers BYTE for this bytes value. EXIF requires UNDEFINED.
    sub.tagtype[ExifTags.Base.UserComment] = TiffTags.UNDEFINED

    def encode(fields: dict, ascii_only: bool) -> bytes:
        data = json.dumps(fields, ensure_ascii=ascii_only, allow_nan=False, separators=(",", ":"))
        if ascii_only:
            raw = b"ASCII\0\0\0" + data.encode("ascii")
        else:
            raw = b"UNICODE\0" + data.encode("utf-16be")
        sub[ExifTags.Base.UserComment] = raw
        return sub.tobytes(offset)

    ascii_only = summary.isascii()
    encoded = encode({"summary": summary, **payload}, ascii_only)
    if offset + len(encoded) <= MAX_JPEG_TIFF_BYTES:
        return encoded
    # Keep previously exportable JPEGs within APP1. XPComment still has the summary.
    compact = encode(payload, ascii_only)
    if not ascii_only and offset + len(compact) > MAX_JPEG_TIFF_BYTES:
        compact = min(compact, encode(payload, True), key=len)
    return compact


def score_exif(scores: dict, frame: dict, records: list[dict], burst_size: int) -> bytes:
    """Create new metadata, without inheriting camera orientation, GPS or private notes."""
    general, key = frame["general_sharpness"], frame["key_sharpness"]

    def value(score: dict | None) -> str:
        return f"{score['tenengrad']:.2f}" if score is not None else "--"

    ranks = frame["ranks"]
    weighted = frame["weighted_key_score"]
    number = f"{weighted:.2f}" if weighted is not None else "--"
    description, comment = [], []
    reason = ""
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
    for en, zh, metric, display in (
        ("Weighted Key", "加权特征", "weighted_key_score", number),
        ("General", "整体锐度", "general_sharpness", value(general)),
        ("Key", "重点锐度", "key_sharpness", value(key)),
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
    details = ["Tenengrad"]
    regions = []
    for record in records:
        name, label = record["region_id"], record["label"]
        row = frame["region_scores"][name]
        regions.append({"label": label, **row})
        rank = f" {rank_text(row)}" if row["count"] > 1 else ""
        details.append(f"{label} {' '.join(name.split())} {value(row)}{rank}")
    payload = {
        **review,
        "weighted_key_score": weighted,
        "schema": "ai_culling_scores_v1",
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
    exif = TiffImagePlugin.ImageFileDirectory_v2(prefix=_TIFF_ORDER)
    exif[ExifTags.Base.Orientation] = 1
    exif[ExifTags.Base.Software] = "AI Culling"
    text = " | ".join(description + details)
    exif[ExifTags.Base.ImageDescription] = text.encode("ascii", "backslashreplace").decode("ascii")
    exif[ExifTags.Base.XPComment] = (" | ".join(comment + details) + "\0").encode("utf-16le")
    # Keep ASCII-only reviews readable without Unicode escapes in the JSON.
    summary = comment
    if reason.isascii():
        summary = description.copy()
        if reason:
            summary.insert(1, reason)
    # Reserve the fixed-width offset before measuring IFD0 and its auxiliary data.
    exif[ExifTags.IFD.Exif] = 0
    exif[ExifTags.IFD.Exif] = 8 + len(exif.tobytes(8))
    stream = io.BytesIO()
    exif.save(stream)
    return stream.getvalue() + _comment_ifd(payload, " | ".join(summary), stream.tell())
