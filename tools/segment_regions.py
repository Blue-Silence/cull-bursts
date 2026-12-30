"""Turn a mixed Direct / SAM 3.1 request into an offline region bundle."""

import argparse
import json
import os
import sys
from contextlib import redirect_stdout
from dataclasses import asdict
from pathlib import Path

from ai_culling.manifest import read_bursts
from ai_culling.regions import read_region_request
from ai_culling.segmentation import plan_regions, write_masks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="用本地 Meta SAM 3.1 逐张独立分割选区，显式指定 track_to 才跟踪")
    parser.add_argument("root", type=Path, help="照片根目录")
    parser.add_argument("--request", required=True, type=Path, help="含 sam31 提示的区域 JSON")
    parser.add_argument("--list", dest="source", type=Path, help="默认读取照片根目录下的 burst_list.txt")
    parser.add_argument("--checkpoint", type=Path, default=os.getenv("SAM31_CHECKPOINT"),
                        help="官方 sam3.1_multiplex.pt，默认读取 SAM31_CHECKPOINT")
    output = parser.add_mutually_exclusive_group(required=True)
    output.add_argument("--plan", action="store_true", help="仅检查提示、坐标和跟踪范围，不加载模型")
    output.add_argument("-o", "--output", type=Path, help="新建本地蒙版 ZIP，供评分和抽查复用")
    args = parser.parse_args(argv)
    try:
        root = args.root.resolve(strict=True)
        if args.request.suffix.lower() != ".json":
            raise ValueError("分割输入应为 JSON 请求")
        request = read_region_request(args.request)
        groups = read_bursts(args.source or root / "burst_list.txt")
        burst_id = request["burst_id"]
        jobs, direct = plan_regions(root, groups, **request)
        if args.plan:
            print(json.dumps({"burst_id": burst_id, "direct_count": len(direct),
                              "jobs": [asdict(job) for job in jobs]}, ensure_ascii=False, indent=2))
            return 0
        if args.output.suffix.lower() != ".zip" or args.output.exists():
            raise ValueError("请用 -o 指定尚不存在的 .zip 文件")
        with redirect_stdout(sys.stderr):
            from ai_culling.sam31 import Sam31
            predict = Sam31(args.checkpoint)
            count = write_masks(args.output, root, burst_id, jobs, direct, predict,
                                key_weights=request.get("key_weights"))
        print(f"已生成 {args.output}，第 {burst_id} 组共 {count} 个 SAM 3.1 蒙版、{len(direct)} 个 Direct 区域")
        return 0
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, AssertionError) as error:
        print(f"错误：{error or type(error).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
