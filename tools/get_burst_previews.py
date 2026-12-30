"""Export one burst, one page, or a complete list of independent preview ZIPs."""

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory

from ai_culling.aesthetics import DEFAULT_FILE, write_template
from ai_culling.manifest import Bursts, read_bursts
from ai_culling.previews import DEFAULT_MAX_SIDE, write_preview_zip


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("请输入正整数")
    return number


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="按已编辑的连拍清单打包独立 JPEG 缩略图")
    parser.add_argument("root", type=Path, help="照片根目录")
    parser.add_argument("--list", type=Path, dest="source", help="指定清单，默认为根目录下的 burst_list.txt")
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--burst-id", type=_positive, help="组号，从 1 开始")
    choice.add_argument("--all", action="store_true", help="按组批量导出，每组一个 ZIP")
    parser.add_argument(
        "--max-side", type=_positive, default=DEFAULT_MAX_SIDE,
        help=f"预览长边上限，默认 {DEFAULT_MAX_SIDE} 像素，不放大小图",
    )
    parser.add_argument("--start", type=_positive, help="从组内第几张开始，默认 1")
    parser.add_argument("--count", type=_positive, help="最多取几张，默认取到组末")
    parser.add_argument("--aesthetics-template", type=Path, nargs="?", const=True, metavar="JSON",
                        help="另存本次缩略图的美学评分表，默认在照片根目录新建 aesthetics.json")
    parser.add_argument("-o", "--output", type=Path, help="单组指定新 ZIP 文件，全部组指定新目录")
    return parser


def _export_all(root: Path, groups: Bursts, max_side: int, folder: Path) -> None:
    if folder.exists():
        raise FileExistsError(f"{folder} 已存在，请用 -o 指定新目录")
    folder.parent.mkdir(parents=True, exist_ok=True)
    # Keep staging out of the watched photo workspace. On Windows, a reader
    # holding any new ZIP open can prevent renaming an entire directory.
    with TemporaryDirectory(prefix="burst_previews_") as staging:
        pending = Path(staging)

        def export_one(burst_id: int) -> int:
            path = pending / f"burst_{burst_id:04d}.zip"
            return write_preview_zip(path, root, groups, burst_id, max_side=max_side)

        with ThreadPoolExecutor(max_workers=4) as pool:
            counts = pool.map(export_one, range(1, len(groups) + 1))
            for number, count in enumerate(counts, 1):
                print(f"[{number}/{len(groups)}] 第 {number} 组，{count} 张", flush=True)
        # Only start copying once every photo has been decoded successfully.
        copytree(pending, folder)


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.all and (args.start is not None or args.count is not None):
        parser.error("--start 和 --count 只能用于单组")
    try:
        root = args.root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError(f"照片根目录无效：{root}")
        groups = read_bursts(args.source or root / "burst_list.txt")
        if not groups:
            raise ValueError("清单中没有照片")
        template = args.aesthetics_template
        if template is True:
            template = root / DEFAULT_FILE
        if template is not None:
            if template.suffix.lower() != ".json" or template.exists() or template == args.output:
                raise ValueError("请用 --aesthetics-template 指定新的 .json 文件")
        default = root.parent / f"{root.name}_previews"
        if args.all:
            folder = args.output or default
            _export_all(root, groups, args.max_side, folder)
            print(f"已生成 {folder}，共 {len(groups)} 组、{sum(map(len, groups))} 张")
        else:
            start = args.start or 1
            suffix = ""
            if args.start or args.count:
                suffix = f"_from{start:04d}" + (f"_n{args.count}" if args.count else "")
            output = args.output or default / f"burst_{args.burst_id:04d}{suffix}.zip"
            count = write_preview_zip(
                output, root, groups, args.burst_id,
                max_side=args.max_side, start=start, count=args.count,
            )
            print(f"已生成 {output}，第 {args.burst_id} 组第 {start}–{start + count - 1} 张")
        if template is not None:
            names = ((name for group in groups for name in group) if args.all else
                     groups[args.burst_id - 1][start - 1:start - 1 + count])
            write_template(template, names)
            print(f"已生成美学评分表 {template}")
        return 0
    except (OSError, ValueError) as error:
        print(f"错误：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
