"""Crop multiple regions per frame from the original JPEGs in a burst."""

import argparse
import json
import sys
from pathlib import Path

from ai_culling.crops import write_crop_zip
from ai_culling.manifest import read_bursts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从全分辨率 JPEG 提取多个矩形，每帧一张透明 PNG")
    parser.add_argument("root", type=Path, help="照片根目录")
    parser.add_argument("--request", required=True, type=Path, help="包含 burst_id 和 regions 的 JSON 请求")
    parser.add_argument("--list", dest="source", type=Path, help="默认读取根目录下的 burst_list.txt")
    parser.add_argument("-o", "--output", type=Path, help="新 ZIP，默认放在照片根目录旁的 <目录名>_crops")
    args = parser.parse_args(argv)
    try:
        root = args.root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError(f"照片根目录无效：{root}")
        request = json.loads(args.request.read_text(encoding="utf-8-sig"))
        if not isinstance(request, dict) or set(request) != {"burst_id", "regions"}:
            raise ValueError("请求应为包含 burst_id 和 regions 的 JSON 对象")
        burst_id = request["burst_id"]
        if type(burst_id) is not int or burst_id < 1:
            raise ValueError("burst_id 必须是正整数")
        groups = read_bursts(args.source or root / "burst_list.txt")
        default = root.parent / f"{root.name}_crops" / f"burst_{burst_id:04d}.zip"
        output = args.output or default
        count = write_crop_zip(output, root, groups, burst_id, request["regions"])
        print(f"已生成 {output}，第 {burst_id} 组共 {count} 张 PNG，{len(request['regions'])} 个区域")
        return 0
    except (OSError, ValueError) as error:
        print(f"错误：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
