"""Generate a burst list or inspect a manually edited one."""

import argparse
import re
import sys
from fractions import Fraction
from pathlib import Path

from ai_culling.bursts import scan_photos
from ai_culling.manifest import new_batch_id, read_bursts, write_bursts
from ai_culling.similarity import DEFAULT_MIN_SIMILARITY


def _interval(text: str) -> Fraction:
    if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", text):
        raise argparse.ArgumentTypeError("间隔必须是非负十进制秒数，例如 0.5")
    return Fraction(text)


def _frames(text: str) -> int:
    frames = int(text)
    if frames < 1:
        raise argparse.ArgumentTypeError("每组张数必须为正整数")
    return frames


def _similarity(text: str) -> float:
    value = float(text)
    if not 0 <= value <= 1:
        raise argparse.ArgumentTypeError("相似度阈值必须在 0 到 1 之间")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="生成或检查可手工编辑的连拍清单")
    commands = parser.add_subparsers(dest="command", required=True)
    generate = commands.add_parser("generate", help="根据拍摄时间、张数和画面相似度生成新清单")
    check = commands.add_parser("check", help="按现有清单的顺序检查文件并显示分组")
    for sub in (generate, check):
        sub.add_argument("root", type=Path, help="照片根目录")
    generate.add_argument(
        "--max-interval", type=_interval, required=True, help="相邻快门最大间隔（秒）"
    )
    generate.add_argument("--max-frames", type=_frames, required=True, help="每组最多张数")
    similarity = generate.add_mutually_exclusive_group()
    similarity.add_argument(
        "--min-similarity", type=_similarity, default=DEFAULT_MIN_SIMILARITY,
        help="新照片与组内每张照片的相似度都须高于此值（0 到 1，默认 %(default).2f）",
    )
    similarity.add_argument(
        "--no-similarity", dest="min_similarity", action="store_const", const=None,
        help="仅按快门间隔和张数分组，不解码图像像素",
    )
    generate.add_argument("-r", "--recursive", action="store_true", help="同时扫描子目录")
    generate.add_argument(
        "-o", "--output", type=Path, help="新清单，默认写入照片根目录下的 burst_list.txt"
    )
    check.add_argument(
        "--list", type=Path, dest="source", help="要检查的清单，默认读取照片根目录下的 burst_list.txt"
    )
    return parser


def _check(root: Path, source: Path) -> int:
    groups = read_bursts(source)
    missing = 0
    for number, group in enumerate(groups, start=1):
        print(f"第 {number} 组（{len(group)} 张）")
        for index, name in enumerate(group, start=1):
            file = root / name
            if not file.resolve().is_relative_to(root):
                raise ValueError(f"{name} 指向照片根目录之外")
            print(f"  {index}. {name}")
            if not file.is_file():
                print(f"找不到照片：{name}", file=sys.stderr)
                missing += 1
    print(f"共 {len(groups)} 组，{sum(map(len, groups))} 张，缺失 {missing} 张")
    return 1 if missing else 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        root = args.root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError(f"照片根目录无效：{root}")
        default = root / "burst_list.txt"
        if args.command == "check":
            return _check(root, args.source or default)

        output = args.output or default
        if output.exists():
            raise ValueError(f"{output} 已存在，请用 check 查看或指定其他 --output 路径")
        groups, notes = scan_photos(
            root, args.max_interval, args.max_frames, recursive=args.recursive,
            min_similarity=args.min_similarity,
        )
        if not groups:
            raise ValueError("没有找到 JPG、JPEG 或 PNG 照片，未生成清单。子目录需加 --recursive")
        batch_id = new_batch_id()
        write_bursts(output, groups, batch_id=batch_id)
        for note in notes:
            print(f"请复核：{note}", file=sys.stderr)
        print(f"已生成 {output}，批次 {batch_id}，共 {len(groups)} 组，{sum(map(len, groups))} 张")
        return 0
    except (OSError, ValueError) as error:
        print(f"错误：{error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
