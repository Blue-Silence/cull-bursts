"""Resumable, one-original-burst-at-a-time culling on local photos."""

import shutil
import sys
from collections.abc import Iterable
from contextlib import redirect_stdout
from fractions import Fraction
from itertools import accumulate, chain
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from . import selections
from .aesthetics import read_reviews
from .archives import new_folder, write_image_folder
from .bursts import scan_photos
from .final_groups import write_final_index
from .key_alignment import inherited_drift
from .manifest import Bursts, group_name, new_batch_id, read_batch_id, read_bursts, write_bursts
from .previews import DEFAULT_MAX_SIDE, get_burst_previews, review_filenames
from .region_previews import write_final_previews, write_region_previews
from .regions import group_regions, read_region_request
from .segmentation import plan_regions, write_masks
from .sharpness import score_burst
from .similarity import DEFAULT_MIN_SIMILARITY
from .subjects import DEFAULT_SUBJECT_SIMILARITY
from .workflow_drafts import read_draft
from .workflow_exports import (assign_names, check_owner, keep_boundaries, load as _load, publish_folders,
                               recover, replace_json, save as _save, task_lock)
from .workflow_keys import Located, prepare_keys
from .workflow_reference import recommend, resolve_masks, review_templates


_ANNOTATION_GUIDANCE = (
    "Agent 必须逐张打开 preview，依据本帧独立标注所有位置和边界，包括 SAM 粗框与点、"
    '裁切框、Direct 选区和排除区。多帧段有稳定特征时，首轮提交逐帧 General、Exclude 和 locate_keys: {"subject":"主体ID"}。'
    "key_reference 每段只推荐主体最锐的一张，默认用它，遮挡或姿态不合适时自行看图另选。"
    "第二轮用 locate_keys.reference_frame_id 指定实际段内帧号（从 1 开始），补 keys 和权重，仅在主参考帧标注待定位的 Key。"
    "标注与 reference_review 核对必须使用完整预览，禁止再次缩小。逐个核实模板后由 Agent 确认再启动 D。"
    "优先用 frames 按完整 source 分 general、key、exclude 填写 ID 和形状，用本帧预览坐标。"
    "保证精度后优先选参数少的形状，polygon 可用扁平坐标，排除区细画与保留结构的交界。"
    "可复用语义、特征定义、ID 和权重。"
    "组内和跨组均禁止复制、变换、插值或批量推算坐标。跨帧定位只用本地 D（locate_keys），"
    "D 可用直接匹配成功的相邻帧重试一次，仍失败时逐项看本帧独立补标。"
)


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
    aesthetics: Path | None = None, selection: bool = True,
    pick_ratio: float = selections.DEFAULT_PICK, reserve_ratio: float = selections.DEFAULT_RESERVE,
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
        "selection": selections.policy(pick_ratio, reserve_ratio) if selection else None,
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
        summary.update({k: row[k] for k in ("group_name", "final_group_id", "final_group_size",
                                              "version", "piece", "exclusion_ids", "empty_regions", "key_location", "selection") if k in row})
        summary["subject_group"] = row.get("subject_group", 1)
        for kind in ("general", "key"):
            summary[kind + "_tenengrad"] = (row[kind + "_sharpness"] or {}).get("tenengrad")
        frames.append(summary)
    summary = {"burst_id": report["burst_id"], "subject_split": report.get("subject_split"),
               "frames": frames}
    if "key_location" in report:
        summary["key_location"] = report["key_location"]
    return summary


class Workflow:
    def __init__(self, task: Path):
        self.task = task.resolve(strict=True)
        self.config = _load(self.task / "task.json")
        self.root = Path(self.config["root"])
        self.output = Path(self.config["output"])
        self.groups = self.config["groups"]
        self.batch = self.config["batch_id"]
        self.progress = self.task / "progress.json"
        self.pending = self.task / "pending.json"
        self._sam31 = None
        if (self.task / "publishing.json").exists():
            with task_lock(self.task):
                recover(self.task, self.output, self.config)
        self.done = _load(self.progress)["done"]

    def _verify(self, names: Iterable[str]) -> None:
        for name in names:
            if self.config["files"][name] != _stamp(self.root, name):
                raise ValueError(f"原片大小或修改时间已变化：{name}，请核对原片后再继续")

    def _reviewed(self, count: int) -> Bursts:
        return [part for entry in self.done[:count] for part in entry["parts"]]

    def _revisions(self):
        return [e["revision"] for e in self.done]

    def _held(self):
        if self.pending.exists():
            held = _load(self.pending)
            if held["based_on"] == self._revisions():
                return held
        return None

    def _unchanged(self):
        if _load(self.progress)["done"] != self.done:
            raise ValueError("任务进度已变化，请重新运行 status 核对")
        check_owner(self.output, self.config["task_id"])
        if any("final" in e for e in self.done) and not self.output.exists():
            raise FileNotFoundError("已发布任务的输出目录缺失，请检查路径")

    def status(self) -> dict:
        saved = check_owner(self.output, self.config["task_id"])
        held = self._held()
        unpublished = next((i for i, e in enumerate(self.done, 1) if "final" not in e), None)
        legacy = unpublished and "state" not in saved and "final_groups" in saved
        next_group = len(self.done) + 1 if len(self.done) < len(self.groups) else None
        state = "review" if next_group else "ready"
        if legacy or (saved.get("state") == "complete" and saved.get("revisions") == self._revisions()):
            state = "complete"
        if held or (unpublished and not legacy):
            state = "pending"
        result = {
            "task": str(self.task), "root": str(self.root), "output": str(self.output),
            "batch_id": self.batch, "intent": self.config["intent"],
            "total_groups": len(self.groups), "total_frames": sum(map(len, self.groups)),
            "done_groups": len(self.done), "reviewed_bursts": len(self._reviewed(len(self.done))),
            "next_group": next_group, "notes_count": len(self.config["notes"]),
            "final_groups": saved["final_groups"] if legacy else sum(len(e.get("final", [])) for e in self.done),
            "state": state,
        }
        if self.config.get("selection"):
            result["selection"] = self.config["selection"]
        if state == "pending":
            result["pending_group"] = held["group"] if held else unpublished
            if held:
                folder = self.task / "prepared" / held["revision"]
                result["prepared"] = str(folder)
                if held.get("selection"):
                    result.update(selection_file=str(folder / "selections.json"),
                                  selection_context=str(folder / "selection_context.json"),
                                  action=("Agent 按 selection_context 中每组的 quota，结合拍摄意图、美学理由和锐度数据选片。"
                                          "在 selection_file 保留 revision，向 selections 写入 burst_id、frame_id、source、"
                                          "tier (pick/alt/reserve) 和简短单行 reason，随后 publish。"))
        return result

    def _work(self, group: int) -> Path:
        return self.task / "work" / f"{group:04d}"

    def _parts(self, group: int) -> Bursts:
        parts = read_bursts(self._work(group) / "burst_list.txt")
        _check_partition(parts, self.groups[group - 1])
        return parts

    def next(self, group: int | None = None) -> dict:
        result = self.status()
        if result["state"] in ("pending", "complete") and group is None:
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
            result["exported"] = entry.get("final", [])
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
                "reviewed_list": str(reviewed), "annotation_guidance": _ANNOTATION_GUIDANCE, "parts": plan}

    def _segment(self, destination, groups, request, checkpoint):
        jobs, direct = plan_regions(self.root, groups, **request)
        with redirect_stdout(sys.stderr):
            from .sam31 import Sam31
            if self._sam31 is None or not checkpoint or self._sam31.checkpoint != checkpoint.resolve():
                self._sam31 = None
                self._sam31 = Sam31(checkpoint)
            write_masks(destination, self.root, request["burst_id"], jobs, direct, self._sam31,
                        key_weights=request.get("key_weights"))

    def _score(
        self, folder: Path, work: Path, groups: Bursts, number: int, path: Path,
        checkpoint: Path | None, check: bool, cuts: set[int], located: Located | None = None,
        draft: dict | None = None,
    ) -> tuple[str, dict]:
        suffix = path.suffix.lower()
        if suffix not in (".json", ".zip"):
            raise ValueError("每段请提供一个区域 JSON 或已分割的 ZIP")
        if located:
            saved = located.snapshot(folder, number)
        else:
            saved = folder / f"regions_{number:04d}{suffix}"
            if draft is not None:
                _save(saved, draft)
            else:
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
            saved = saved.with_suffix(".zip")
            list(group_regions(groups, **request, allow_sam31=True))
            resolve_masks(saved, work, groups[number - 1], request, checkpoint,
                          lambda dest, req: self._segment(dest, groups, req, checkpoint))
            request = read_region_request(saved)
        covered = {i for i, _, _ in group_regions(groups, **request)}
        missing = sorted(set(range(1, len(groups[number - 1]) + 1)) - covered)
        if missing:
            raise ValueError(f"第 {number} 段缺少帧 {missing} 的选区，请覆盖每张照片")
        report = score_burst(self.root, groups, **request, aesthetics=folder / "aesthetics.json",
                             min_subject_similarity=self.config["min_subject_similarity"])
        report = keep_boundaries(report, cuts)
        report["batch_id"] = self.batch
        if located:
            located.annotate(report)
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
        check: bool = False, replace: bool = False, hold: bool = False, confirm_keys: bool = False,
        approve_reference: list[str] | None = None,
    ) -> dict:
        state = self.status()
        if state["state"] == "pending" and state["pending_group"] != group:
            raise ValueError(f"请先 publish 第 {state['pending_group']} 组")
        if state["state"] == "complete" and any("final" not in e for e in self.done):
            self._import_legacy()
        if not (1 <= group <= len(self.done) if replace else group == state["next_group"]):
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
        drafts = {n: read_draft(p, n, groups[n - 1], work / "thumbnails")
                  for n, p in zip(numbers, requests, strict=True) if p.suffix.lower() == ".json"}

        def segment(destination, request):
            self._segment(destination, groups, request, checkpoint)

        # A subject-only D rule requests one template image. Stop the whole group before D or export.
        references = []
        for number, draft in drafts.items():
            rule = draft.get("locate_keys")
            if isinstance(rule, dict) and set(rule) == {"subject"}:
                reference = recommend(self.root, work, groups, draft, checkpoint, segment)
                references.append({**reference, "request": str(requests[number - numbers.start])})
        if references:
            self._verify(names)
            return {**state, "state": "key_reference", "group": group, "references": references,
                    "action": ("逐段打开推荐的完整 preview，标注主参考禁止二次缩小。默认采用该帧，关键部位遮挡、缺失或姿态不合适时"
                               "可自主查看本段其他帧另选。仅在实际主参考帧独立标注待定位的 Direct Key，"
                               "在原草稿补 key_weights、locate_keys.keys 和实际 reference_frame_id，"
                               "保留 General 与 Exclude，按原参数重新 submit。")}
        first = drafts.get(numbers.start)
        if group > 1 and not confirm_keys and first and "locate_keys" not in first:
            prior = self.done[group - 2]
            anchor = (self.task / "accepted" / prior["revision"] / prior["requests"][-1]).with_suffix(".json")
            prior_thumbs = self._work(group - 1) / "thumbnails"
            if anchor.is_file() and (prior_thumbs / "manifest.json").is_file():
                list(group_regions(groups, **first, allow_sam31=True))
                reference = read_region_request(anchor)
                drift = inherited_drift(reference, prior_thumbs, first, work / "thumbnails")
                if drift:
                    raise ValueError(
                        f"疑似沿用上一组布局且首尾帧同向偏移：{', '.join(drift)}。"
                        "请逐张打开本段缩略图，依据各帧独立复核或重标这些部位，禁止从其他帧推算坐标。"
                        "仅在逐帧确认原框准确时可加 --confirm-keys 提交。"
                    )
        # Stop the entire group before D. Legacy two-endpoint caches have no single reference.
        checks = []
        for number, draft in drafts.items():
            rule = draft.get("locate_keys")
            if isinstance(rule, dict) and "reference_frame_id" in rule:
                item = review_templates(work, groups, draft, approve_reference or [])
                if item:
                    checks.append({**item, "request": str(requests[number - numbers.start])})
        if checks:
            return {**state, "state": "reference_review", "group": group, "reference_reviews": checks,
                    "action": ("Agent 必须按原预览尺寸打开每张带框图，禁止二次缩小。按 keys 顺序逐项核对 K1、K2 等"
                               "是否覆盖目标细节，偏移或漏边时修改原草稿并重交看新图。核实无误后由 Agent 在原 submit 命令"
                               "追加 --approve-reference 后跟已核对的 review_id（空格分隔），无需用户确认。")}
        # Complete localisation across all parts before scoring or creating a pending version.
        locations, reviews = {}, []
        for number, draft in drafts.items():
            if "locate_keys" in draft:
                locations[number], review = prepare_keys(work, groups, number, draft, checkpoint, segment)
                if review:
                    reviews.append(review)
        if reviews:
            return {**state, "state": "key_review", "group": group, "key_reviews": reviews,
                    "action": ("Agent 逐项打开 review 中的 preview，依据本帧独立定位。"
                               "禁止从其他帧推算坐标或另用定位工具。"
                               "在 review_file 对应条目补 Direct 选区，确实不可见才标 absent 为 true。"
                               "保留草稿，按原参数重新 submit。")}
        revision = uuid4().hex
        prepared = self.task / "prepared" / revision
        files, reports = [], []
        prior = self._held()
        with new_folder(prepared) as folder:
            write_bursts(folder / "burst_list.txt", groups, batch_id=self.batch)
            ratings = folder / "aesthetics.json"
            shutil.copyfile(work / ratings.name, ratings)
            if set(read_reviews(self.root, ratings)) != set(names):
                raise ValueError("美学评分表须与本组原片路径逐一对应，未评可填 null")
            bases = self.done[group - 1].get("bases", []) if replace else []
            boundaries = list(accumulate(size for _, size in bases))
            start = 0
            for number, path in zip(numbers, requests, strict=True):
                stop = start + len(groups[number - 1])
                cuts = {pos - start for pos in boundaries if start < pos < stop}
                filename, summary = self._score(folder, work, groups, number, path, checkpoint, check or hold,
                                                cuts, locations.get(number), drafts.get(number))
                start = stop
                files.append(filename)
                reports.append(summary)
            choices = []
            if ratios := self.config.get("selection"):
                scores = (_load(folder / f"scores_{n:04d}.json") for n in numbers)
                choices = selections.context(scores, ratios)
                if choices:
                    _save(folder / "selection_context.json", {"intent": self.config["intent"], "groups": choices})
                    _save(folder / "selections.json", {"revision": revision, "selections": []})
            self._verify(names)
        entry = {"group": group, "revision": revision, "parts": parts, "requests": files,
                 "based_on": self._revisions(), "selection": bool(choices)}
        with task_lock(self.task):
            self._unchanged()
            if self._held() != prior:
                raise ValueError("待发布版本已变化，请重新运行 status 核对")
            replace_json(self.pending, entry)
        if hold or choices:
            return {**self.status(), "reports": reports}
        return self.publish(group, expected=revision)

    def publish(self, group: int, *, expected: str | None = None) -> dict:
        """Publish a checked snapshot or retry a failed render, without re-scoring."""
        with task_lock(self.task):
            self._unchanged()
            held = self._held()
            if self.status().get("pending_group") != group or (expected and (
                    not held or held["revision"] != expected)):
                raise ValueError("待发布组号或版本与进度不符，请先运行 status")
            if held:
                source = self.task / "prepared" / held["revision"]
            else:
                # Upgrade a previously scored but unrendered workflow one burst at a time.
                held = self.done[group - 1]
                source = self.task / "accepted" / held["revision"]
            return self._publish(group, held, source)

    def _publish(self, group, held, source):
        names = self.groups[group - 1]
        self._verify(names)
        parts = held["parts"]
        _check_partition(parts, names)
        groups = read_bursts(source / "burst_list.txt")
        if groups[-len(parts):] != parts or len(held["requests"]) != len(parts):
            raise ValueError("待发布快照与分段不一致")
        numbers = range(len(groups) - len(parts) + 1, len(groups) + 1)
        reports = [_load(source / f"scores_{n:04d}.json") for n in numbers]
        for n, report in zip(numbers, reports, strict=True):
            if report["burst_id"] != n or len(report["frames"]) != len(groups[n - 1]):
                raise ValueError(f"第 {n} 段评分报告不完整")
        old = self.done[group - 1] if group <= len(self.done) else None
        previous = old if old and "final" in old else None
        first_serial = 1 + sum(len(e["bases"]) for e in self.done[:group - 1])
        identity, named = assign_names(groups, reports, self.batch, first_serial, previous)
        answers = None
        if held.get("selection"):
            answers = _load(source / "selections.json")
            selections.attach(named, answers, held["revision"], self.config["selection"])
        revision = uuid4().hex
        accepted = self.task / "accepted" / revision
        entry = {"revision": revision, "parts": parts, "requests": held["requests"],
                 "first_burst": numbers.start, "previous": old["revision"] if old else None,
                 **identity}
        updated = self.done.copy()
        updated[group - 1:group] = [entry]
        summaries = []
        self.output.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=self.output.parent, prefix=".culling-") as tmp:
            stage = Path(tmp)
            with new_folder(accepted) as folder:
                shutil.copytree(source, folder, dirs_exist_ok=True,
                                ignore=shutil.ignore_patterns("scores_*.json", "selections.json"))
                if answers is not None:
                    _save(folder / "selections.json", answers)
                for number, filename in zip(numbers, entry["requests"], strict=True):
                    report = named[number]
                    _save(folder / f"scores_{number:04d}.json", report)
                    request = read_region_request(folder / filename)
                    if request["burst_id"] != number:
                        raise ValueError(f"第 {number} 段的请求编号与报告不符")
                    count = write_final_previews(stage, self.root, groups, **request, scores=report,
                                                 preview_format=self.config["format"])
                    if count != len(groups[number - 1]):
                        raise ValueError(f"第 {number} 段的评分照片不完整")
                    manifest = f"manifest_{number:04d}.json"
                    shutil.copyfile(stage / manifest, folder / manifest)
                    summary = _summary(report)
                    checks = folder / f"check_{number:04d}"
                    if checks.exists():
                        summary["checks"] = [str(checks.relative_to(folder) / f["preview"])
                                             for f in _load(checks / "manifest.json")["frames"]]
                    summaries.append(summary)
                _save(folder / "export.json", entry)
                self._verify(names)
                self._validate_entry(entry, folder, stage)
            self._unchanged()
            publish_folders(self.task, self.output, self.config, stage, entry, updated)
        self.done = updated
        return {**self.status(), "submitted_group": group, "accepted": str(accepted),
                "reports": summaries, "exported": entry["final"]}

    def _validate_entry(self, entry, folder, output):
        """Verify the named scores, manifest and actual files, without decoding any pixels."""
        numbers = range(entry["first_burst"], entry["first_burst"] + len(entry["parts"]))
        expected = iter((item, name) for item in entry["final"] for name in item["sources"])
        validated = []
        for number, part in zip(numbers, entry["parts"], strict=True):
            report = _load(folder / f"scores_{number:04d}.json")
            manifest = _load(folder / f"manifest_{number:04d}.json")
            if (report["burst_id"] != number or manifest["burst_id"] != number
                    or report["batch_id"] != self.batch or manifest["batch_id"] != self.batch
                    or not manifest["full_resolution"] or manifest["count"] != len(part)):
                raise ValueError(f"第 {number} 段评分或图片索引不完整")
            mode = manifest.get("filename_mode", "indexed")
            if mode not in ("source", "indexed"):
                raise ValueError("未知的评分图命名方式")
            filenames = review_filenames(
                ((row["group_name"], row["source"]) for row in report["frames"]), self.config["format"]
            )
            for i, (name, score, frame) in enumerate(zip(part, report["frames"], manifest["frames"],
                                                          strict=True), 1):
                item, source = next(expected, ({}, None))
                if (source != name or score["source"] != name or frame["source"] != name
                        or score["frame_id"] != i or frame["index"] != i
                        or score.get("key_location") != frame.get("key_location")
                        or score.get("selection") != frame.get("selection")
                        or any(score[k] != item[k] or frame[k] != item[k]
                               for k in ("group_name", "final_group_id", "final_group_size"))):
                    raise ValueError(f"评分图与分组不符：{name}")
                label = group_name(self.batch, item["final_group_id"], item.get("version", 0),
                                   item.get("piece", 0))
                filename = next(filenames)
                if mode == "indexed":  # Existing releases used the frame index and normalized suffix.
                    ext = "png" if self.config["format"].lower() == "png" else "jpg"
                    filename = f"{i:04d}_{Path(name).stem}.{ext}"
                relative = f"{label}/{filename}"
                photo = output / relative
                if (label != item["group_name"] or frame["preview"] != relative or not photo.is_file()
                        or photo.stat().st_size != frame["bytes"] or frame["bytes"] <= 0):
                    raise ValueError(f"评分照片缺失或不完整：{relative}")
            if ratios := self.config.get("selection"):
                selections.validate(report, ratios)
            validated.append((report, manifest))
        if next(expected, None):
            raise ValueError("最终清单与照片数量不符")
        return validated

    def _import_legacy(self):
        """Capture old one-shot exports as version zero before the first rework."""
        with task_lock(self.task):
            self._unchanged()
            index = _load(self.output / "final_groups.json")["groups"]
            updated = []
            start = 1
            for old in self.done:
                stop = start + len(old["parts"])
                final = [g for g in index if start <= g["burst_id"] < stop]
                revision = uuid4().hex
                entry = {**old, "revision": revision, "previous": old["revision"],
                         "first_burst": start, "version": 0, "final": final,
                         "bases": [[g["final_group_id"], len(g["sources"])] for g in final]}
                with new_folder(self.task / "accepted" / revision) as folder:
                    shutil.copytree(self.task / "accepted" / old["revision"], folder, dirs_exist_ok=True)
                    for n in range(start, stop):
                        scores = f"scores_{n:04d}.json"
                        shutil.copyfile(self.output / scores, folder / scores)
                        path = self.output / f"manifest_{n:04d}.json"
                        manifest = _load(path)
                        for f in manifest["frames"]:
                            f["bytes"] = (self.output / f["preview"]).stat().st_size
                        _save(folder / path.name, manifest)
                    _save(folder / "export.json", entry)
                    self._validate_entry(entry, folder, self.output)
                updated.append(entry)
                start = stop
            replace_json(self.progress, {"done": updated})
            self.done = updated

    def finalize(self) -> dict:
        with task_lock(self.task):
            self._unchanged()
            state = self.status()
            if state["state"] == "pending":
                raise ValueError(f"请先 publish 第 {state['pending_group']} 组")
            if state["state"] == "review":
                raise ValueError(f"尚有未提交的组，请从第 {state['next_group']} 组继续")
            if state["state"] == "complete" and "final" not in self.done[0]:
                return state
            self._verify(self.config["files"])
            index, named, manifests = [], {}, {}
            for group, (entry, names) in enumerate(zip(self.done, self.groups, strict=True), 1):
                _check_partition(entry["parts"], names)
                folder = self.task / "accepted" / entry["revision"]
                if _load(folder / "export.json") != entry:
                    raise ValueError(f"第 {group} 组的发布快照与进度不符")
                offset = len(named) + 1 - entry["first_burst"]
                for item in entry["final"]:
                    index.append({**item, "initial_group": group, "revision": entry["revision"],
                                  "snapshot_burst_id": item["burst_id"], "burst_id": item["burst_id"] + offset})
                for report, manifest in self._validate_entry(entry, folder, self.output):
                    # Earlier rework may change the reviewed-list positions. Preserve
                    # the original request IDs in the snapshot and the photo XMP.
                    number = len(named) + 1
                    for data in (report, manifest):
                        data.update(snapshot_burst_id=data["burst_id"], burst_id=number)
                    named[number], manifests[number] = report, manifest
            if len({g["group_name"] for g in index}) != len(index):
                raise ValueError("最终清单包含重复组名")
            self._write_summary(index, named, manifests)
        return self.status()

    def _write_summary(self, index, named, manifests):
        """Publish only derived metadata. The immutable version directories stay untouched."""
        marker = self.output / "workflow.json"
        old = _load(marker)
        with TemporaryDirectory(dir=self.output.parent, prefix=".culling-") as tmp:
            folder = Path(tmp)
            if self.config.get("selection"):
                selections.write_list(folder / "selection_list.txt", manifests)
            write_final_index(folder, self.batch, index, named)
            write_bursts(folder / "reviewed.txt", self._reviewed(len(self.done)), batch_id=self.batch)
            for n, data in manifests.items():
                _save(folder / f"manifest_{n:04d}.json", data)
            # Only replace files managed by this task. Archive the previous index,
            # including trailing reports when a later revision has fewer parts.
            count = old.get("reviewed_bursts", 0)
            if not count and "final_groups" in old:  # one-shot legacy export
                count = len(read_bursts(self.output / "reviewed.txt"))
            managed = {"burst_list.txt", "burst_list.batch.json", "reviewed.txt",
                       "reviewed.batch.json", "final_groups.json"} if count else set()
            if count and self.config.get("selection"):
                managed.add("selection_list.txt")
            managed.update(f"{kind}_{n:04d}.json" for n in range(1, count + 1)
                           for kind in ("scores", "manifest"))
            current = {p.name for p in folder.iterdir()}
            for name in current - managed:
                if (self.output / name).exists():
                    raise FileExistsError(f"汇总文件已被占用：{name}")
            existing = {name for name in managed if (self.output / name).is_file()}
            if (old.get("state") == "complete" and old.get("revisions") == self._revisions()
                    and current == existing and all((folder / name).read_bytes() ==
                                                    (self.output / name).read_bytes() for name in current)):
                return
            if existing:
                with new_folder(self.task / "summaries" / uuid4().hex) as archive:
                    for name in existing | {"workflow.json"}:
                        shutil.copyfile(self.output / name, archive / name)
            # Reserve the union before replacing any files so a failed finalize is retryable.
            replace_json(marker, {"task_id": self.config["task_id"], "state": "partial",
                                  "reviewed_bursts": max(count, len(named))})
            for name in current:
                (folder / name).replace(self.output / name)
            for name in existing - current:
                (self.output / name).unlink()
            replace_json(marker, {"task_id": self.config["task_id"], "state": "complete",
                                  "revisions": self._revisions(), "final_groups": len(index),
                                  "reviewed_bursts": len(named)})
