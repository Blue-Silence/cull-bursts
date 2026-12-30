"""Command line tools for AI culling."""

import argparse


def add_review_options(parser: argparse.ArgumentParser) -> None:
    """Keep format and size flags consistent across all three review commands."""
    parser.add_argument("--format", dest="preview_format", choices=("jpeg", "png"),
                        type=str.lower, default="jpeg",
                        help="全尺寸评分图默认 JPEG 质量 100、4:4:4，选 png 可无损保存")
    parser.add_argument("--max-side", type=int, help="改为输出不含 EXIF 和 XMP 的缩略图，指定长边像素数")
