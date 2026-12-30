"""Immutable workflow versions and recoverable publication of sibling photo folders."""

import json
import os
import shutil
from collections import Counter
from contextlib import contextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .archives import new_folder
from .final_groups import finalize_groups
from .manifest import group_name
from .rankings import with_rankings


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path: Path, data: dict) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write("\n")


def replace_json(path: Path, data: dict) -> None:
    temp = path.with_name(f".{path.name}-{uuid4().hex}.tmp")
    try:
        save(temp, data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def keep_boundaries(report: dict, cuts: set[int]) -> dict:
    """Respect original serials before computing review thumbnails or publishing."""
    if not cuts:
        return report
    frames = report["frames"]
    number = 1
    previous = None
    for position, row in enumerate(frames):
        current = row.get("subject_group", 1)
        if position and (current != previous or position in cuts):
            number += 1
        previous = current
        row["subject_group"] = number
    split = report.setdefault("subject_split", {})
    if number > split.get("count", 1):
        split["preserved_boundaries"] = True
    split["count"] = number
    return with_rankings(report)


def assign_names(groups, reports, batch, first_serial, previous):
    """Root serials refer to permanent ranges of input positions, even for repeated paths."""
    version = previous["version"] + 1 if previous else 0
    index, named = finalize_groups(groups, reports, batch, first_burst=reports[0]["burst_id"],
                                   first_serial=first_serial)
    bases = previous["bases"] if previous else [
        [item["final_group_id"], item["final_group_size"]] for item in index
    ]
    roots = iter(bases)
    remaining = 0
    for item in index:
        if not remaining:
            serial, remaining = next(roots)
        remaining -= item["final_group_size"]
        if remaining < 0:
            raise ValueError("返工分段不能跨越原有最终组边界")
        item["final_group_id"] = serial
    counts = Counter(item["final_group_id"] for item in index)
    seen = Counter()
    rows = iter(row for report in named.values() for row in report["frames"])
    for item in index:
        serial = item["final_group_id"]
        seen[serial] += 1
        piece = seen[serial] if counts[serial] > 1 else 0
        identity = dict(group_name=group_name(batch, serial, version, piece), version=version,
                        piece=piece, final_group_id=serial, final_group_size=len(item["sources"]))
        item.update(identity)
        for source in item["sources"]:
            row = next(rows, None)
            if row is None or row["source"] != source:
                raise ValueError("评分帧与最终分组不一致")
            row.update(identity)
    return {"version": version, "bases": bases, "final": index}, named


@contextmanager
def task_lock(task: Path):
    """Use an OS lock so a killed process cannot leave a permanent lock behind."""
    with (task / ".publish.lock").open("a+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ValueError("任务正在发布，请稍后重试") from error
        yield


def check_owner(output, task_id):
    if not output.exists():
        return {}
    marker = output / "workflow.json"
    saved = load(marker) if marker.is_file() else {}
    if saved.get("task_id") != task_id:
        raise FileExistsError(f"输出路径已被其他文件或任务占用：{output}")
    return saved


def recover(task, output, config):
    """The progress swap is the commit point. Roll back only our unpublished directories."""
    journal = task / "publishing.json"
    if not journal.exists():
        return
    plan = load(journal)
    if plan["task_id"] != config["task_id"]:
        raise ValueError("发布记录与任务不符")
    marker = check_owner(output, config["task_id"])
    committed = any(e["revision"] == plan["revision"] for e in load(task / "progress.json")["done"])
    if not committed:
        for item in plan["folders"]:
            name = group_name(config["batch_id"], item["serial"], item["version"], item["piece"])
            target = output / name
            if target.exists() and target.stat().st_ino == item["inode"]:
                # Only a staged, not-yet-committed folder can be moved here.
                with TemporaryDirectory(dir=output.parent, prefix=".culling-") as tmp:
                    target.rename(Path(tmp) / name)
        if plan.get("old_marker") and marker != plan["old_marker"]:
            replace_json(output / "workflow.json", plan["old_marker"])
    journal.unlink()


def publish_folders(task, output, config, stage, entry, updated):
    """Publish only complete directories. Never replace another version's photos."""
    task_id = config["task_id"]
    if not output.exists():
        with new_folder(output) as folder:
            save(folder / "workflow.json", {"task_id": task_id, "state": "partial"})
    marker = check_owner(output, task_id)
    folders = []
    for item in entry["final"]:
        name = item["group_name"]
        if (output / name).exists():
            raise FileExistsError(f"组名已被占用：{name}")
        folders.append(dict(serial=item["final_group_id"], version=item["version"],
                            piece=item["piece"], inode=(stage / name).stat().st_ino))
    journal = task / "publishing.json"
    plan = {"task_id": task_id, "revision": entry["revision"], "folders": folders}
    if marker.get("state") == "complete" or "state" not in marker:
        plan["old_marker"] = marker
    replace_json(journal, plan)
    try:
        for item, info in zip(entry["final"], folders, strict=True):
            source = stage / item["group_name"]
            dest = output / source.name
            try:
                source.rename(dest)
            except PermissionError as error:
                if getattr(error, "winerror", None) not in (5, 32) or dest.exists():
                    raise
                # A Windows process may still hold a newly encoded file open.
                retry = shutil.copytree(source, stage / ("retry-" + source.name))
                info["inode"] = retry.stat().st_ino
                replace_json(journal, plan)
                retry.rename(dest)
        if "old_marker" in plan:
            replace_json(output / "workflow.json", {**marker, "state": "partial"})
        replace_json(task / "progress.json", {"done": updated})
    except BaseException:
        recover(task, output, config)
        raise
    # A committed transaction stays successful even if a scanner briefly locks
    # these files. Recovery also recognizes a committed revision and stale pending.
    with suppress(OSError):
        journal.unlink(missing_ok=True)
        (task / "pending.json").unlink(missing_ok=True)
