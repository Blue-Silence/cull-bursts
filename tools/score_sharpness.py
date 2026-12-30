"""Score local regions, optionally saving a separate set of annotated previews."""

import argparse
import json
import sys
from pathlib import Path

from ai_culling.manifest import read_bursts
from ai_culling.previews import DEFAULT_MAX_SIDE
from ai_culling.region_previews import write_region_preview_zip
from ai_culling.regions import read_region_request
from ai_culling.sharpness import score_burst


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="在本地计算整体、重点和各部位的三项锐度指标")
    parser.add_argument("root", type=Path, help="照片根目录")
    parser.add_argument("--request", required=True, type=Path, help="区域定义 JSON 或本地蒙版 ZIP")
    parser.add_argument("--list", dest="source", type=Path, help="默认读取照片根目录下的 burst_list.txt")
    parser.add_argument("-o", "--output", type=Path, help="另存为新 JSON，默认向标准输出写入 JSON")
    parser.add_argument("--previews", type=Path, nargs="?", const=True, metavar="ZIP",
                        help="评分后另存带分数和部位排名的缩略图 ZIP，可指定新路径")
    parser.add_argument("--max-side", type=int, default=DEFAULT_MAX_SIDE,
                        help="评分预览的长边上限，默认 1536 像素")
    args = parser.parse_args(argv)
    try:
        root = args.root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError(f"照片根目录无效：{root}")
        output = args.output
        if output is not None:
            if output.suffix.lower() != ".json":
                raise ValueError("锐度结果须使用 .json 扩展名")
            if output.exists():
                raise FileExistsError(f"{output} 已存在，请用 -o 指定新路径")
        request = read_region_request(args.request)
        groups = read_bursts(args.source or root / "burst_list.txt")
        previews = args.previews
        if previews is True:
            previews = (output.with_suffix(".previews.zip") if output else
                        root.parent / f"{root.name}_score_previews" / f"burst_{request['burst_id']:04d}.zip")
        if previews is not None:
            if previews.suffix.lower() != ".zip" or previews.exists():
                raise ValueError("请用 --previews 指定尚不存在的 .zip 文件")
            if args.max_side <= 0:
                raise ValueError("--max-side 必须为正整数")
        result = score_burst(root, groups, **request)
        data = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
        if previews is not None:
            write_region_preview_zip(previews, root, groups, **request,
                                     max_side=args.max_side, scores=result)
            print(f"已生成评分预览 {previews}", file=sys.stderr)
        if output is None:
            print(data)
        else:
            output.parent.mkdir(parents=True, exist_ok=True)
            with output.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(data + "\n")
            print(f"已生成 {output}，第 {result['burst_id']} 组共 {len(result['frames'])} 张")
        return 0
    except (OSError, ValueError) as error:
        print(f"错误：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    # Keep JSON pipes readable for non-ASCII filenames on Windows.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
