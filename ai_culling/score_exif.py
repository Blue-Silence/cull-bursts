"""Small, self-contained EXIF record for each lossless review copy."""

import io
import json
from pathlib import Path

from PIL import ExifTags, TiffImagePlugin, TiffTags


def score_exif(scores: dict, frame: dict, records: list[dict], burst_size: int) -> bytes:
    """Create new metadata, without inheriting camera orientation, GPS or private notes."""
    general, key = frame["general_sharpness"], frame["key_sharpness"]

    def value(score: dict | None) -> str:
        return f"{score['tenengrad']:.2f}" if score is not None else "--"

    summary = [f"Tenengrad | General {value(general)} | Key {value(key)}"]
    regions = []
    for record in records:
        name, label = record["region_id"], record["label"]
        row = frame["region_scores"][name]
        regions.append({"label": label, **row})
        rank = f" #{row['rank']}/{row['count']}" if row["count"] > 1 else ""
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
        "key_outside_general_pixels": frame["key_outside_general_pixels"],
        "region_scores": regions,
    }
    data = json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    exif = TiffImagePlugin.ImageFileDirectory_v2()
    exif[ExifTags.Base.Orientation] = 1
    exif[ExifTags.Base.Software] = "AI Culling"
    exif[ExifTags.Base.ImageDescription] = text.encode("ascii", "backslashreplace").decode("ascii")
    exif[ExifTags.Base.XPComment] = (text + "\0").encode("utf-16le")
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
