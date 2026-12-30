"""Self-contained TIFF metadata for each full-resolution JPEG or PNG review copy."""

import io
import json
from pathlib import Path

from PIL import ExifTags, TiffImagePlugin, TiffTags

from .aesthetics import score_text
from .rankings import rank_text


def score_exif(scores: dict, frame: dict, records: list[dict], burst_size: int) -> bytes:
    """Create new metadata, without inheriting camera orientation, GPS or private notes."""
    general, key = frame["general_sharpness"], frame["key_sharpness"]

    def value(score: dict | None) -> str:
        return f"{score['tenengrad']:.2f}" if score is not None else "--"

    ranks = frame["ranks"]
    weighted = frame["weighted_key_score"]
    number = f"{weighted:.2f}" if weighted is not None else "--"
    summary = [
        "Tenengrad",
        f"General {value(general)} {rank_text(ranks['general_sharpness'])}",
        f"Key {value(key)} {rank_text(ranks['key_sharpness'])}",
        f"Weighted Key {number} {rank_text(ranks['weighted_key_score'])}",
    ]
    if "group_name" in frame:
        summary.insert(0, f"Group {frame['group_name']}")
    elif "subject_group_count" in frame:
        summary.insert(0, f"Group {frame['subject_group']}/{frame['subject_group_count']}")
    if "aesthetic_score" in frame:
        summary.append(f"Aesthetic {score_text(frame['aesthetic_score'])} {rank_text(ranks['aesthetic_score'])}")
    regions = []
    for record in records:
        name, label = record["region_id"], record["label"]
        row = frame["region_scores"][name]
        regions.append({"label": label, **row})
        rank = f" {rank_text(row)}" if row["count"] > 1 else ""
        summary.append(f"{label} {' '.join(name.split())} {value(row)}{rank}")
    text = " | ".join(summary)
    payload = {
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
        "weighted_key_score": weighted,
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
    comment = text
    if "aesthetic_score" in frame:
        reason = frame["aesthetic_reason"]
        payload.update(aesthetic_score=frame["aesthetic_score"], aesthetic_reason=reason)
        if reason:
            comment += " | 美学理由 " + " ".join(reason.split())
    if "subject_group" in frame:
        group = scores["subject_groups"][frame["subject_group"] - 1]
        payload.update(subject_group=group["id"], subject_group_size=len(group["frame_ids"]),
                       subject_group_count=len(scores["subject_groups"]), key_maxima=group["key_maxima"],
                       subject_match=frame.get("subject_match"), subject_split=scores["subject_split"])
    data = json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    exif = TiffImagePlugin.ImageFileDirectory_v2()
    exif[ExifTags.Base.Orientation] = 1
    exif[ExifTags.Base.Software] = "AI Culling"
    exif[ExifTags.Base.ImageDescription] = text.encode("ascii", "backslashreplace").decode("ascii")
    exif[ExifTags.Base.XPComment] = (comment + "\0").encode("utf-16le")
    # Pillow otherwise infers BYTE for this bytes value. EXIF requires UNDEFINED.
    sub = TiffImagePlugin.ImageFileDirectory_v2(group=ExifTags.IFD.Exif)
    sub.tagtype[ExifTags.Base.UserComment] = TiffTags.UNDEFINED
    sub[ExifTags.Base.UserComment] = b"ASCII\0\0\0" + data.encode("ascii")
    # Reserve the fixed-width offset before measuring IFD0 and its auxiliary data.
    exif[ExifTags.IFD.Exif] = 0
    exif[ExifTags.IFD.Exif] = 8 + len(exif.tobytes(8))
    stream = io.BytesIO()
    exif.save(stream)
    sub.save(stream)
    return stream.getvalue()
