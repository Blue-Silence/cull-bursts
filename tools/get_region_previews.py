"""Export low-resolution region overlays for optional visual inspection."""

import argparse
import sys
from pathlib import Path

from ai_culling.manifest import read_bursts
from ai_culling.previews import DEFAULT_MAX_SIDE
from ai_culling.region_previews import write_region_preview_zip
from ai_culling.regions import read_region_request


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="抽查标框位置，蓝色 G 表示整体，橙色 K 表示重点")
    parser.add_argument("root", type=Path, help="照片根目录")
    parser.add_argument("--request", required=True, type=Path, help="区域定义 JSON 或本地蒙版 ZIP")
    parser.add_argument("--list", dest="source", type=Path, help="默认读取照片根目录下的 burst_list.txt")
    parser.add_argument("--max-side", type=int, default=DEFAULT_MAX_SIDE, help="预览图长边像素上限")
    parser.add_argument("-o", "--output", type=Path, help="新 ZIP 文件的路径")
    args = parser.parse_args(argv)
    if args.max_side <= 0:
        parser.error("--max-side 必须为正整数")
    try:
        root = args.root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError(f"照片根目录无效：{root}")
        request = read_region_request(args.request)
        groups = read_bursts(args.source or root / "burst_list.txt")
        burst_id = request["burst_id"]
        default = root.parent / f"{root.name}_region_previews" / f"burst_{burst_id:04d}.zip"
        output = args.output or default
        count = write_region_preview_zip(output, root, groups, **request, max_side=args.max_side)
        print(f"已生成 {output}，第 {burst_id} 组共 {count} 张标框预览")
        return 0
    except (OSError, ValueError) as error:
        print(f"错误：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
