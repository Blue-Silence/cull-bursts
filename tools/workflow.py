"""Drive the local culling workflow. Each invocation returns one JSON result."""

import argparse
import json
import os
import sys
from pathlib import Path

from ai_culling import selections
from ai_culling.previews import DEFAULT_MAX_SIDE
from ai_culling.similarity import DEFAULT_MIN_SIMILARITY
from ai_culling.subjects import DEFAULT_SUBJECT_SIMILARITY
from ai_culling.workflow import Workflow, initialize
from tools.burst_list import _frames, _interval, _similarity


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="按初始连拍逐组审片、保存进度并导出评分照片")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="从照片目录或已有清单新建任务")
    init.add_argument("root", type=Path, help="照片根目录")
    init.add_argument("--task", required=True, type=Path, help="新任务目录，建议以 .culling 结尾")
    init.add_argument("-o", "--output", required=True, type=Path, help="最终评分照片的新目录")
    init.add_argument("--intent", default="", help="本批拍摄意图与关注部位")
    init.add_argument("--pick-ratio", type=float, default=selections.DEFAULT_PICK,
                      help="首选与备选累计比例，默认 %(default)s")
    init.add_argument("--reserve-ratio", type=float, default=selections.DEFAULT_RESERVE,
                      help="含次备选的累计比例，默认 %(default)s")
    init.add_argument("--no-selection", dest="selection", action="store_false", help="仅评分，不做组内推荐")
    init.add_argument("--list", dest="source", type=Path, help="沿用已有初分清单及其批次")
    init.add_argument("--aesthetics", type=Path, help="导入已有美学评分，默认尝试读取照片目录下的同名表")
    init.add_argument("--max-interval", type=_interval, help="初分时相邻快门最大秒数")
    init.add_argument("--max-frames", type=_frames, help="初分时每组最大张数")
    init.add_argument("-r", "--recursive", action="store_true", help="扫描照片子目录")
    scene = init.add_mutually_exclusive_group()
    scene.add_argument("--min-similarity", type=_similarity, default=DEFAULT_MIN_SIMILARITY,
                       help="初分画面相似度下限，默认 %(default).2f")
    scene.add_argument("--no-similarity", dest="min_similarity", action="store_const", const=None)
    subject = init.add_mutually_exclusive_group()
    subject.add_argument("--min-subject-similarity", type=_similarity, default=DEFAULT_SUBJECT_SIMILARITY,
                         help="本地主体补切相似度下限，默认 %(default).2f")
    subject.add_argument("--no-subject-split", dest="min_subject_similarity", action="store_const", const=None)
    init.add_argument("--preview-side", type=_frames, default=DEFAULT_MAX_SIDE,
                      help="首轮独立缩略图长边，默认 %(default)s")
    init.add_argument("--format", dest="preview_format", type=str.lower, choices=("jpeg", "png"),
                      default="jpeg", help="全尺寸评分照片格式，默认 JPEG 质量 100、4:4:4")
    status = commands.add_parser("status", help="查看进度和下一步")
    review = commands.add_parser("next", help="准备当前组，重复读取可刷新补切后的帧号")
    submit = commands.add_parser("submit", help="推荐主参考 key_reference，核对模板 reference_review 后定位、评分，按最终组准备推荐")
    publish = commands.add_parser("publish", help="校验推荐并发布或重试导出，不重新分割和评分")
    final = commands.add_parser("finalize", help="校验导出结果并汇总最新清单，不渲染照片")
    for sub in (status, review, submit, publish, final):
        sub.add_argument("task", type=Path, help="任务目录")
    review.add_argument("--group", type=_frames, help="查看指定初始组的工作文件")
    submit.add_argument("--group", type=_frames, required=True, help="next 返回的初始组号 group")
    submit.add_argument("--request", type=Path, nargs="+", dest="requests",
                        help="按分段顺序指定简写 frames 或标准 regions JSON（可含 locate_keys）或蒙版 ZIP，默认使用 next 中的路径")
    submit.add_argument("--checkpoint", type=Path, default=os.getenv("SAM31_CHECKPOINT"),
                        help="可选本地 SAM 3.1 权重，默认读取 SAM31_CHECKPOINT")
    submit.add_argument("--check", action="store_true", help="额外保存 1024 像素的评分缩略图供抽查")
    submit.add_argument("--approve-reference", nargs="+", metavar="ID",
                        help="Agent 看过原尺寸带框图并逐项确认后填写 reference_review 中的 review_id，可多段一起确认")
    submit.add_argument("--confirm-keys", action="store_true", help="逐帧独立核实原框准确后确认偏移误报，不能跳过 D 复核")
    submit.add_argument("--hold", action="store_true", help="生成抽查图，等 publish 再导出全尺寸照片")
    publish.add_argument("--group", type=_frames, required=True, help="待发布的初始组号")
    submit.add_argument("--replace", action="store_true", help="修正已提交的组，保留旧版本")
    return parser


def main(argv: list[str] | None = None) -> int:
    options = vars(_parser().parse_args(argv))
    command = options.pop("command")
    try:
        if command == "init":
            result = initialize(**options)
        else:
            workflow = Workflow(options.pop("task"))
            action = {"status": workflow.status, "next": workflow.next, "submit": workflow.submit,
                      "publish": workflow.publish, "finalize": workflow.finalize}[command]
            result = action(**options)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, AssertionError) as error:
        print(f"错误：{error or type(error).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
