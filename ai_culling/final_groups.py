"""Assign display names in split order for a batch or one workflow submission."""

import json
from collections.abc import Iterable
from pathlib import Path

from .manifest import Bursts, group_name, write_bursts
from .rankings import with_rankings
from .subjects import split_burst


def _checked_report(groups: Bursts, report: dict, batch_id: str) -> dict:
    if not isinstance(report, dict) or report.get("method") != "masked_sharpness_v1":
        raise ValueError("需要本项目生成的锐度评分 JSON")
    number = report.get("burst_id")
    if type(number) is not int or not 1 <= number <= len(groups):
        raise ValueError("评分报告的 burst_id 与清单不符")
    if report.get("batch_id", batch_id) != batch_id:
        raise ValueError(f"第 {number} 组的评分来自其他批次")
    source = groups[number - 1]
    rows = report.get("frames")
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"第 {number} 组缺少评分帧")
    previous = 0
    grouped = isinstance(rows[0], dict) and "subject_group" in rows[0]
    for frame in rows:
        index = frame.get("frame_id") if isinstance(frame, dict) else None
        if (type(index) is not int or not previous < index <= len(source)
                or frame.get("source") != source[index - 1]):
            raise ValueError(f"第 {number} 组的评分帧与清单顺序或路径不符")
        if ("subject_group" in frame) != grouped or type(frame.get("subject_group", 1)) is not int:
            raise ValueError(f"第 {number} 组的主体子组编号缺失或无效")
        previous = index
    # Reconstruct each cut from the frame assignments, including legacy unsplit reports.
    ranked = with_rankings(report)
    parts = ranked.get("subject_groups", []) if grouped else []
    saved_frames = [g["frame_ids"] for g in report.get("subject_groups", parts)]
    if (report.get("subject_split", {}).get("count", 1) != (len(parts) or 1)
            or saved_frames != [g["frame_ids"] for g in parts]):
        raise ValueError(f"第 {number} 组的主体补切记录不一致")
    return ranked


def finalize_groups(
    groups: Bursts, reports: Iterable[dict], batch_id: str, *,
    first_burst: int = 1, first_serial: int = 1,
) -> tuple[list[dict], dict[int, dict]]:
    """Keep request IDs intact for re-rendering. Only final_group_id is global."""
    if not groups:
        raise ValueError("不能为一份空清单编号")
    by_burst = {}
    for report in reports:
        checked = _checked_report(groups, report, batch_id)
        number = checked["burst_id"]
        if number in by_burst:
            raise ValueError(f"第 {number} 组存在多份评分，请只保留最终版本")
        by_burst[number] = checked

    # Unscored groups and unscored frames still occupy their positions in the list.
    parts = {i: split_burst(source, by_burst[i]) if i in by_burst else [source]
             for i, source in enumerate(groups, 1) if i >= first_burst}
    index = []
    for number, pieces in parts.items():
        names = []
        for piece in pieces:
            serial = len(index) + first_serial
            identity = {"final_group_id": serial, "group_name": group_name(batch_id, serial),
                        "final_group_size": len(piece)}
            index.append({**identity, "burst_id": number, "sources": piece})
            names.append(identity)
        if number in by_burst:
            report = by_burst[number]
            report["batch_id"] = batch_id
            for row in report["frames"]:
                row.update(names[row.get("subject_group", 1) - 1])
    return index, by_burst


def write_final_index(folder: Path, batch_id: str, index: list[dict], named: dict[int, dict]) -> None:
    """Write the same ordered list and reports for standalone and managed exports."""
    def save(name, data):
        with (folder / name).open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.write("\n")

    write_bursts(folder / "burst_list.txt", [g["sources"] for g in index], batch_id=batch_id)
    save("final_groups.json", {"batch_id": batch_id, "groups": index})
    for number, report in named.items():
        save(f"scores_{number:04d}.json", report)
