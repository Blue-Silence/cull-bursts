"""Score local regions, optionally saving a separate set of annotated previews."""

import argparse
import json
import sys
from pathlib import Path

from ai_culling.manifest import read_batch_id, read_bursts, write_bursts
from ai_culling.region_previews import write_region_previews
from ai_culling.regions import read_region_request
from ai_culling.sharpness import score_burst
from ai_culling.subjects import DEFAULT_SUBJECT_SIMILARITY, refined_bursts
from tools import add_review_options


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="在本地计算整体、重点和各部位的三项锐度指标")
    parser.add_argument("root", type=Path, help="照片根目录")
    parser.add_argument("--request", required=True, type=Path, help="区域定义 JSON 或本地蒙版 ZIP")
    parser.add_argument("--list", dest="source", type=Path, help="默认读取照片根目录下的 burst_list.txt")
    parser.add_argument("--aesthetics", type=Path, help="首轮美学评分 JSON，默认读取照片根目录的 aesthetics.json（如有）")
    split = parser.add_mutually_exclusive_group()
    split.add_argument("--min-subject-similarity", type=float, default=DEFAULT_SUBJECT_SIMILARITY,
                       help="主体相似度须高于该值（0 到 1，默认 %(default).2f）")
    split.add_argument("--no-subject-split", dest="min_subject_similarity", action="store_const",
                       const=None, help="跳过主体比较，按整个请求排名")
    parser.add_argument("--refined-list", type=Path, help="把本次主体补切另存为新 .txt 清单")
    parser.add_argument("-o", "--output", type=Path, help="另存为新 JSON，默认向标准输出写入 JSON")
    parser.add_argument("--previews", type=Path, nargs="?", const=True, metavar="ZIP_OR_DIR",
                        help="另存全尺寸评分图，含 EXIF 摘要和 XMP 评分，可指定 ZIP 或新目录")
    add_review_options(parser)
    args = parser.parse_args(argv)
    try:
        root = args.root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError(f"照片根目录无效：{root}")
        output = args.output
        refined = args.refined_list
        if refined is not None:
            if refined.suffix.lower() != ".txt" or refined.exists() or not refined.parent.is_dir():
                raise ValueError("请用 --refined-list 指定已有目录中的新 .txt 文件")
        if output is not None:
            if output.suffix.lower() != ".json":
                raise ValueError("锐度结果须使用 .json 扩展名")
            if output.exists():
                raise FileExistsError(f"{output} 已存在，请用 -o 指定新路径")
        request = read_region_request(args.request)
        source = args.source or root / "burst_list.txt"
        groups = read_bursts(source)
        batch_id = read_batch_id(source)
        previews = args.previews
        if previews is True:
            previews = (output.with_suffix(".previews.zip") if output else
                        root.parent / f"{root.name}_score_previews" / f"burst_{request['burst_id']:04d}.zip")
        if previews is not None:
            if previews.suffix.lower() not in ("", ".zip") or previews.exists():
                raise ValueError("请用 --previews 指定新的 .zip 文件或无扩展名的新目录")
            if args.max_side is not None and args.max_side <= 0:
                raise ValueError("--max-side 必须为正整数")
        result = score_burst(root, groups, **request, min_subject_similarity=args.min_subject_similarity,
                             aesthetics=args.aesthetics)
        if batch_id:
            result["batch_id"] = batch_id
        split_info = result.get("subject_split", {})
        if split_info.get("missing_general"):
            missing = "、".join(map(str, split_info["missing_general"]))
            print(f"第 {missing} 帧缺少整体区域，本次跳过主体补切", file=sys.stderr)
        elif split_info.get("count", 1) > 1:
            print(f"按主体分为 {split_info['count']} 个子组，分别排名", file=sys.stderr)
        data = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
        if previews is not None:
            write_region_previews(previews, root, groups, **request, max_side=args.max_side,
                                  scores=result, preview_format=args.preview_format)
            print(f"已生成评分图 {previews}", file=sys.stderr)
        if refined is not None:
            write_bursts(refined, refined_bursts(groups, result), batch_id=batch_id)
            print(f"已另存补切清单 {refined}", file=sys.stderr)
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
