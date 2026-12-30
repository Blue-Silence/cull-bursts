"""Resumable, one-original-burst-at-a-time culling on local photos."""

import json
import shutil
import sys
from collections.abc import Iterable
from contextlib import redirect_stdout
from fractions import Fraction
from itertools import chain
from pathlib import Path
from uuid import uuid4

from .aesthetics import read_reviews
from .archives import new_folder, write_image_folder
from .bursts import scan_photos
from .final_groups import finalize_groups, write_final_index
from .manifest import Bursts, new_batch_id, read_batch_id, read_bursts, write_bursts
from .previews import DEFAULT_MAX_SIDE, get_burst_previews
from .region_previews import write_final_previews, write_region_previews
from .regions import group_regions, read_region_request
from .segmentation import plan_regions, write_masks
from .sharpness import score_burst
from .similarity import DEFAULT_MIN_SIMILARITY
from .subjects import DEFAULT_SUBJECT_SIMILARITY


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _save(path: Path, data: dict) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.write("\n")


def _stamp(root: Path, name: str) -> list[int]:
    photo = (root / name).resolve(strict=True)
    if not photo.is_relative_to(root) or not photo.is_file():
        raise ValueError(f"照片不在根目录内或不是文件：{name}")
    stat = photo.stat()
    return [stat.st_size, stat.st_mtime_ns]


def _check_partition(parts: Bursts, sources: list[str]) -> None:
    if list(chain.from_iterable(parts)) != sources or not all(parts):
        raise ValueError("每组只能插入空行补切，不能增删、换序或跨组移动照片")


def initialize(
    root: Path, task: Path, output: Path, *, intent: str = "", source: Path | None = None,
    max_interval: Fraction | None = None, max_frames: int | None = None, recursive: bool = False,
    min_similarity: float | None = DEFAULT_MIN_SIMILARITY,
    min_subject_similarity: float | None = DEFAULT_SUBJECT_SIMILARITY,
    preview_side: int = DEFAULT_MAX_SIDE, preview_format: str = "jpeg",
    aesthetics: Path | None = None,
) -> dict:
    root, task, output = root.resolve(strict=True), task.resolve(), output.resolve()
    if not root.is_dir():
        raise ValueError("照片根目录无效")
    if task.is_relative_to(output) or output.is_relative_to(task):
        raise ValueError("任务目录和输出目录须分开，不能互相包含")
    for path in (task, output):
        if path.exists():
            raise FileExistsError(f"{path} 已存在，请用 status 续跑或指定新目录")
    if source is None:
        if max_interval is None or max_frames is None:
            raise ValueError("请指定 --max-interval 和 --max-frames，或用 --list 导入清单")
        groups, notes = scan_photos(root, max_interval, max_frames, recursive=recursive,
                                    min_similarity=min_similarity)
        batch_id = new_batch_id()
    else:
        if recursive or max_frames is not None or max_interval is not None or min_similarity != DEFAULT_MIN_SIMILARITY:
            raise ValueError("--list 沿用原清单，不能再指定初分参数")
        groups, notes = read_bursts(source), []
        batch_id = read_batch_id(source) or new_batch_id()
    if not groups:
        raise ValueError("没有可处理的照片")
    names = dict.fromkeys(chain.from_iterable(groups))
    reviews = read_reviews(root, aesthetics)
    if aesthetics is not None and reviews.keys().isdisjoint(names):
        raise ValueError("指定的美学评分表与初始清单没有匹配的原片路径")
    config = {
        "task_id": uuid4().hex, "batch_id": batch_id, "root": str(root), "output": str(output),
        "intent": intent, "preview_side": preview_side, "format": preview_format,
        "min_subject_similarity": min_subject_similarity,
        "initial": {"list": str(source.resolve())} if source else {
            "max_interval": str(max_interval), "max_frames": max_frames,
            "min_similarity": min_similarity, "recursive": recursive,
        },
        "groups": groups, "files": {name: _stamp(root, name) for name in names},
        "reviews": {name: reviews[name] for name in names if name in reviews},
        "notes": notes,
    }
    with new_folder(task) as folder:
        write_bursts(folder / "burst_list.txt", groups, batch_id=batch_id)
        _save(folder / "task.json", config)
        _save(folder / "progress.json", {"done": []})
    return Workflow(task).status()


def _summary(report: dict) -> dict:
    frames = []
    for row in report["frames"]:
        summary = {key: row[key] for key in ("frame_id", "source", "aesthetic_score",
                                             "weighted_key_score", "ranks")}
        summary["subject_group"] = row.get("subject_group", 1)
        for kind in ("general", "key"):
            summary[kind + "_tenengrad"] = (row[kind + "_sharpness"] or {}).get("tenengrad")
        frames.append(summary)
    return {"burst_id": report["burst_id"], "subject_split": report.get("subject_split"),
            "frames": frames}


class Workflow:
    def __init__(self, task: Path):
        self.task = task.resolve(strict=True)
        self.config = _load(self.task / "task.json")
        self.root = Path(self.config["root"])
        self.output = Path(self.config["output"])
        self.groups = self.config["groups"]
        self.batch = self.config["batch_id"]
        self.progress = self.task / "progress.json"
        self.done = _load(self.progress)["done"]
        self._sam31 = None

    def _verify(self, names: Iterable[str]) -> None:
        for name in names:
            if self.config["files"][name] != _stamp(self.root, name):
                raise ValueError(f"原片大小或修改时间已变化：{name}，请核对原片后再继续")

    def _reviewed(self, count: int) -> Bursts:
        return [part for entry in self.done[:count] for part in entry["parts"]]

    def status(self) -> dict:
        pending = len(self.done) < len(self.groups)
        state = "review" if pending else "ready"
        result = {
            "task": str(self.task), "root": str(self.root), "output": str(self.output),
            "batch_id": self.batch, "intent": self.config["intent"],
            "total_groups": len(self.groups), "total_frames": sum(map(len, self.groups)),
            "done_groups": len(self.done), "reviewed_bursts": len(self._reviewed(len(self.done))),
            "next_group": len(self.done) + 1 if pending else None,
            "notes_count": len(self.config["notes"]),
        }
        if self.output.exists():
            marker = self.output / "workflow.json"
            saved = _load(marker) if marker.is_file() else {}
            if saved.get("task_id") != self.config["task_id"]:
                raise FileExistsError(f"输出路径已被其他文件或任务占用：{self.output}")
            state = "complete"
            result["final_groups"] = saved["final_groups"]
        return {**result, "state": state}

    def _work(self, group: int) -> Path:
        return self.task / "work" / f"{group:04d}"

    def _parts(self, group: int) -> Bursts:
        parts = read_bursts(self._work(group) / "burst_list.txt")
        _check_partition(parts, self.groups[group - 1])
        if group < len(self.done) and len(parts) != len(self.done[group - 1]["parts"]):
            raise ValueError("后续组已提交，不能改变此前的分段数量，否则会使后续 burst_id 错位")
        return parts

    def next(self, group: int | None = None) -> dict:
        result = self.status()
        if result["state"] == "complete":
            return result
        if group is None:
            group = result["next_group"]
            if group is None:
                return result
        if not 1 <= group <= min(len(self.groups), len(self.done) + 1):
            raise ValueError("只能查看当前组或已提交的组")
        names = self.groups[group - 1]
        self._verify(names)
        work = self._work(group)
        if not work.exists():
            with new_folder(work) as folder:
                write_bursts(folder / "burst_list.txt", [names])
                blank = {"aesthetic_score": None, "aesthetic_reason": ""}
                _save(folder / "aesthetics.json", {"frames": [
                    {"source": name, **self.config["reviews"].get(name, blank)}
                    for name in dict.fromkeys(names)
                ]})
                previews = get_burst_previews(self.root, self.groups, group,
                                              max_side=self.config["preview_side"])
                write_image_folder(folder / "thumbnails", {"group": group},
                                   ((p.filename, p.data, p.metadata()) for p in previews))

        # Remap frame IDs after the agent inserts boundaries, keeping the same preview files.
        parts = self._parts(group)
        thumbnails = work / "thumbnails"
        images = iter(_load(thumbnails / "manifest.json")["frames"])
        previous = self._reviewed(group - 1)
        # Other tools, e.g. a separate SAM environment, need the same global burst IDs.
        reviewed = work / "reviewed.txt"
        if not reviewed.exists() or read_bursts(reviewed) != previous + parts:
            draft = work / f".reviewed-{uuid4().hex}.txt"
            write_bursts(draft, previous + parts)
            draft.replace(reviewed)
        if group <= len(self.done):
            entry = self.done[group - 1]
            accepted = self.task / "accepted" / entry["revision"]
            result["accepted"] = str(accepted)
            result["accepted_requests"] = [str(accepted / name) for name in entry["requests"]]
        plan = []
        for number, part in enumerate(parts, len(previous) + 1):
            frames = []
            for i, name in enumerate(part, 1):
                image = next(images, None)
                if not image or image["source"] != name:
                    raise ValueError("缩略图索引与清单不符")
                frames.append({"frame_id": i, "source": name, "preview_size": image["preview_size"],
                               "preview": str(thumbnails / image["preview"])})
            plan.append({"burst_id": number, "request": str(work / f"regions_{number:04d}.json"),
                         "frames": frames})
        return {**result, "group": group, "submitted": group <= len(self.done), "work": str(work),
                "list": str(work / "burst_list.txt"), "aesthetics": str(work / "aesthetics.json"),
                "reviewed_list": str(reviewed), "parts": plan}

    def _score(
        self, folder: Path, groups: Bursts, number: int, path: Path,
        checkpoint: Path | None, check: bool,
    ) -> tuple[str, dict]:
        suffix = path.suffix.lower()
        if suffix not in (".json", ".zip"):
            raise ValueError("每段请提供一个区域 JSON 或已分割的 ZIP")
        saved = folder / f"regions_{number:04d}{suffix}"
        shutil.copyfile(path, saved)
        request = read_region_request(saved)
        if request["burst_id"] != number:
            raise ValueError(f"{path.name} 的 burst_id 应为 {number}，请按 next 返回的分段顺序提交")
        regions = request["regions"]
        if not isinstance(regions, list) or any(not isinstance(r, dict) or not r.get("source") for r in regions):
            raise ValueError("工作流要求每个区域填写 next 给出的原片相对路径 source")
        if any("sam31" in r for r in regions):
            if suffix != ".json":
                raise ValueError("含 sam31 提示的请求请使用 JSON")
            jobs, direct = plan_regions(self.root, groups, **request)
            saved = saved.with_suffix(".zip")
            with redirect_stdout(sys.stderr):
                from .sam31 import Sam31
                # Reuse only model weights across submissions in this process.
                # Each prompt gets fresh inference state in Sam31.__call__.
                if self._sam31 is None or not checkpoint or self._sam31.checkpoint != checkpoint.resolve():
                    self._sam31 = None
                    self._sam31 = Sam31(checkpoint)
                write_masks(saved, self.root, number, jobs, direct, self._sam31,
                            key_weights=request.get("key_weights"))
            request = read_region_request(saved)
        covered = {i for i, _, _ in group_regions(groups, **request)}
        missing = sorted(set(range(1, len(groups[number - 1]) + 1)) - covered)
        if missing:
            raise ValueError(f"第 {number} 段缺少帧 {missing} 的选区，请覆盖每张照片")
        report = score_burst(self.root, groups, **request, aesthetics=folder / "aesthetics.json",
                             min_subject_similarity=self.config["min_subject_similarity"])
        report["batch_id"] = self.batch
        _save(folder / f"scores_{number:04d}.json", report)
        summary = _summary(report)
        if check:
            checks = folder / f"check_{number:04d}"
            write_region_previews(checks, self.root, groups, **request, scores=report, max_side=1024)
            summary["checks"] = [str(checks.relative_to(folder) / f["preview"])
                                 for f in _load(checks / "manifest.json")["frames"]]
        return saved.name, summary

    def submit(
        self, group: int, *, requests: list[Path] | None = None, checkpoint: Path | None = None,
        check: bool = False, replace: bool = False,
    ) -> dict:
        state = self.status()
        if state["state"] == "complete":
            raise ValueError("任务已经导出，不能修改已发布的评分")
        valid_group = 1 <= group <= len(self.done) if replace else group == state["next_group"]
        if not valid_group:
            raise ValueError("组号与进度不符，请先运行 next，修改已提交组须明确指定 --replace")
        work = self._work(group)
        if not work.is_dir():
            raise ValueError("请先运行 next 生成本组缩略图和工作文件")
        names = self.groups[group - 1]
        self._verify(names)
        parts = self._parts(group)
        previous = self._reviewed(group - 1)
        groups = previous + parts
        numbers = range(len(previous) + 1, len(groups) + 1)
        if requests is None:
            requests = [work / f"regions_{number:04d}.json" for number in numbers]
        if len(requests) != len(parts):
            raise ValueError("每一段需要单独一份区域请求，请按 next 返回的顺序提交")
        revision = uuid4().hex
        accepted = self.task / "accepted" / revision
        files, reports = [], []
        with new_folder(accepted) as folder:
            write_bursts(folder / "burst_list.txt", groups, batch_id=self.batch)
            ratings = folder / "aesthetics.json"
            shutil.copyfile(work / ratings.name, ratings)
            if set(read_reviews(self.root, ratings)) != set(names):
                raise ValueError("美学评分表须与本组原片路径逐一对应，未评可填 null")
            for number, path in zip(numbers, requests, strict=True):
                filename, summary = self._score(folder, groups, number, path, checkpoint, check)
                files.append(filename)
                reports.append(summary)
            self._verify(names)

        # Publish the revision first. A failure before replace() leaves prior progress intact.
        updated = self.done.copy()
        entry = {"revision": revision, "parts": parts, "requests": files}
        if replace:
            updated[group - 1] = entry
        else:
            updated.append(entry)
        temporary = self.task / f".progress-{revision}.tmp"
        _save(temporary, {"done": updated})
        if _load(self.progress)["done"] != self.done or self.output.exists():
            raise ValueError("任务进度已变化，请重新运行 status 核对")
        temporary.replace(self.progress)
        self.done = updated
        return {**self.status(), "submitted_group": group, "accepted": str(accepted),
                "reports": reports}

    def finalize(self) -> dict:
        state = self.status()
        if state["state"] == "complete":
            return state
        if state["state"] != "ready":
            raise ValueError(f"尚有未提交的组，请从第 {state['next_group']} 组继续")
        self._verify(self.config["files"])
        groups = self._reviewed(len(self.done))
        reports, requests = [], []
        for entry, names in zip(self.done, self.groups, strict=True):
            _check_partition(entry["parts"], names)
            folder = self.task / "accepted" / entry["revision"]
            for _, filename in zip(entry["parts"], entry["requests"], strict=True):
                number = len(reports) + 1
                report = _load(folder / f"scores_{number:04d}.json")
                if report["burst_id"] != number or len(report["frames"]) != len(groups[number - 1]):
                    raise ValueError(f"第 {number} 段评分报告不完整")
                reports.append(report)
                requests.append(folder / filename)
        index, named = finalize_groups(groups, reports, self.batch)
        with new_folder(self.output) as folder:
            write_final_index(folder, self.batch, index, named)
            write_bursts(folder / "reviewed.txt", groups, batch_id=self.batch)
            for number, path in enumerate(requests, 1):
                request = read_region_request(path)
                if request["burst_id"] != number:
                    raise ValueError(f"第 {number} 段的请求编号与报告不符")
                count = write_final_previews(folder, self.root, groups, **request, scores=named[number],
                                             preview_format=self.config["format"])
                if count != len(groups[number - 1]):
                    raise ValueError(f"第 {number} 段的评分照片不完整")
            self._verify(self.config["files"])
            if _load(self.progress)["done"] != self.done:
                raise ValueError("导出期间任务进度已变化，请重新运行 finalize")
            _save(folder / "workflow.json", {"task_id": self.config["task_id"],
                                              "final_groups": len(index)})
        return self.status()
