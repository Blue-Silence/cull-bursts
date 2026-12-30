"""Number the entire reviewed list, optionally rendering saved scores in one pass."""

import argparse
import json
import sys
from pathlib import Path

from ai_culling.archives import new_folder
from ai_culling.final_groups import finalize_groups
from ai_culling.manifest import new_batch_id, read_batch_id, read_bursts, write_bursts
from ai_culling.region_previews import write_final_previews
from ai_culling.regions import read_region_request
from tools import add_review_options


def _save(path: Path, data: dict) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write("\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="汇总主体补切，按整批最终顺序编号并保存评分结果")
    parser.add_argument("root", type=Path, help="照片根目录")
    parser.add_argument("--list", type=Path, dest="source", help="GPT 复核后、主体补切前的清单")
    parser.add_argument("--scores", type=Path, nargs="+", required=True, help="各组最终评分 JSON，未提供的组沿用原分界")
    parser.add_argument("--previews", type=Path, nargs="+", metavar="REQUEST",
                        help="原区域请求 JSON 或蒙版 ZIP，可传多个。每个最终组单独保存评分图")
    add_review_options(parser)
    parser.add_argument("-o", "--output", required=True, type=Path, help="新的结果目录")
    args = parser.parse_args(argv)
    try:
        root = args.root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError(f"照片根目录无效：{root}")
        if args.max_side is not None and (not args.previews or args.max_side <= 0):
            raise ValueError("--max-side 需与 --previews 同用，且必须为正整数")
        source = args.source or root / "burst_list.txt"
        groups = read_bursts(source)
        reports = [json.loads(p.read_text(encoding="utf-8-sig")) for p in args.scores]
        saved_id = next((r["batch_id"] for r in reports if isinstance(r, dict) and "batch_id" in r), None)
        batch_id = read_batch_id(source) or saved_id or new_batch_id()
        index, named = finalize_groups(groups, reports, batch_id)
        with new_folder(args.output) as folder:
            write_bursts(folder / "burst_list.txt", [g["sources"] for g in index], batch_id=batch_id)
            _save(folder / "final_groups.json", {"batch_id": batch_id, "groups": index})
            for number, report in named.items():
                _save(folder / f"scores_{number:04d}.json", report)
            for path in args.previews or []:
                request = read_region_request(path)
                number = request["burst_id"]
                if type(number) is not int or number not in named:
                    raise ValueError(f"{path} 缺少对应组的评分")
                write_final_previews(folder, root, groups, **request, max_side=args.max_side,
                                     scores=named[number], preview_format=args.preview_format)
        print(f"批次 {batch_id}，{len(groups)} 组补切后共 {len(index)} 组，结果保存在 {args.output}")
        if len(groups) > len(named):
            print(f"其中 {len(groups) - len(named)} 个输入组未提供评分，沿用清单分界", file=sys.stderr)
        return 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"错误：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
