"""Print an AI Culling review copy's embedded scores as JSON."""

import argparse
import json
import sys
from pathlib import Path

from PIL import Image

from ai_culling.score_metadata import read_score_metadata


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="读取 JPEG 或 PNG 评分副本中嵌入的 XMP 评分")
    parser.add_argument("photo", type=Path, help="全尺寸评分图路径")
    args = parser.parse_args(argv)
    try:
        with Image.open(args.photo, formats=("JPEG", "PNG")) as image:
            record = read_score_metadata(image)
        print(json.dumps(record, ensure_ascii=False, allow_nan=False, indent=2))
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        print(f"读取评分失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
