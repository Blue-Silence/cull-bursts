"""Export annotation previews or full-resolution scored review copies."""

import argparse
import json
import sys
from pathlib import Path

from ai_culling.aesthetics import attach_reviews, read_reviews
from ai_culling.manifest import read_batch_id, read_bursts
from ai_culling.region_previews import write_region_previews
from ai_culling.regions import read_region_request
from tools import add_review_options


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="抽查标框位置，蓝色 G 表示整体，橙色 K 表示重点")
    parser.add_argument("root", type=Path, help="照片根目录")
    parser.add_argument("--request", required=True, type=Path, help="区域定义 JSON 或本地蒙版 ZIP")
    parser.add_argument("--scores", type=Path, help="同一请求已保存的评分 JSON，直接标注分数和部位排名")
    parser.add_argument("--aesthetics", type=Path, help="补图时用首轮美学评分 JSON 更新匹配的照片")
    parser.add_argument("--list", dest="source", type=Path, help="默认读取照片根目录下的 burst_list.txt")
    add_review_options(parser)
    parser.add_argument("-o", "--output", type=Path, help="新 ZIP 文件，带评分时也可指定无扩展名的新目录")
    args = parser.parse_args(argv)
    if args.aesthetics and not args.scores:
        parser.error("--aesthetics 须与 --scores 配合使用")
    if args.max_side is not None and args.max_side <= 0:
        parser.error("--max-side 必须为正整数")
    try:
        root = args.root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError(f"照片根目录无效：{root}")
        request = read_region_request(args.request)
        source = args.source or root / "burst_list.txt"
        groups = read_bursts(source)
        burst_id = request["burst_id"]
        scores = None
        if args.scores:
            scores = json.loads(args.scores.read_text(encoding="utf-8-sig"))
            if not isinstance(scores, dict) or scores.get("method") != "masked_sharpness_v1":
                raise ValueError("--scores 需要本项目的锐度评分 JSON")
            batch_id = read_batch_id(source)
            if batch_id and scores.get("batch_id", batch_id) != batch_id:
                raise ValueError("评分报告与清单的批次不一致")
            if args.aesthetics or not any("aesthetic_score" in row for row in scores["frames"]):
                scores = attach_reviews(scores, read_reviews(root, args.aesthetics),
                                        explicit=args.aesthetics is not None)
        suffix = "score_previews" if scores is not None else "region_previews"
        default = root.parent / f"{root.name}_{suffix}" / f"burst_{burst_id:04d}.zip"
        output = args.output or default
        count = write_region_previews(output, root, groups, **request, max_side=args.max_side,
                                      scores=scores, preview_format=args.preview_format)
        kind = "评分图" if scores is not None else "标框预览"
        print(f"已生成 {output}，第 {burst_id} 组共 {count} 张{kind}")
        return 0
    except (OSError, ValueError) as error:
        print(f"错误：{error}", file=sys.stderr)
        return 1
    except (KeyError, TypeError, AttributeError) as error:
        if not args.scores:
            raise
        print(f"评分 JSON 字段缺失或无效：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
