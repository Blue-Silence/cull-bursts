"""Refine selected Direct key positions using existing, upright workflow thumbnails."""

import argparse
import json
import sys
from pathlib import Path

from ai_culling.key_alignment import align_keys
from ai_culling.regions import read_region_request


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="离线实验工具，省略 -o 时只诊断。Agent 选片禁止用该工具生成坐标或补标 D 失败项。")
    parser.add_argument("request", type=Path, help="当前段标注草稿 JSON")
    parser.add_argument("--frame", type=int, required=True, help="参考请求中的 frame_id，从 1 开始")
    parser.add_argument("--keys", nargs="+", required=True, help="需要校准的 region_id")
    parser.add_argument("--reference", type=Path, help="参考 JSON，默认为当前段草稿")
    parser.add_argument("--thumbnails", type=Path, help="当前缩略图目录，默认取请求旁的 thumbnails")
    parser.add_argument("--reference-thumbnails", type=Path, help="参考缩略图目录，默认取参考请求旁的 thumbnails")
    parser.add_argument("-o", "--output", type=Path, help="另存到新的 JSON，不覆盖现有文件")
    opts = parser.parse_args(argv)
    try:
        reference = opts.reference or opts.request
        if any(path.suffix.lower() != ".json" for path in (reference, opts.request, opts.output) if path):
            raise ValueError("只接受 JSON 草稿，不能改写蒙版 ZIP 或原片")
        thumbnails = opts.thumbnails or opts.request.parent / "thumbnails"
        ref_thumbs = opts.reference_thumbnails or (
            reference.parent / "thumbnails" if opts.reference else thumbnails)
        draft, report = align_keys(read_region_request(opts.request), thumbnails,
                                   read_region_request(reference), ref_thumbs, opts.frame, opts.keys)
        if opts.output:
            data = json.dumps(draft, ensure_ascii=False, allow_nan=False, indent=2)
            with opts.output.open("x", encoding="utf-8") as stream:
                stream.write(data + "\n")
            report["output"] = str(opts.output)
        print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
        return 0
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"校准失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
