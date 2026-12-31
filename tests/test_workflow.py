"""Run each command from disk as a separate conversation would."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image, ImageDraw, JpegImagePlugin

from ai_culling.manifest import read_batch_id, read_bursts, write_bursts
from ai_culling.score_metadata import read_score_metadata
from ai_culling.workflow import Workflow
from ai_culling.workflow_exports import replace_json
from tools.workflow import main


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "照片"
        self.root.mkdir()
        self.task = self.base / "飞行.culling"
        self.output = self.base / "review"
        self.source = self.base / "manual.txt"
        self.names = ["甲.jpg", "乙.png", "丙.jpg", "丁.jpeg"]
        for index, name in enumerate(self.names):
            image = Image.new("RGB", (720, 480), "#939393")
            ImageDraw.Draw(image).rectangle((310, 208, 390, 260), fill="white")
            exif = Image.Exif()
            exif[36867] = "2026:12:29 13:14:15"
            exif[37521] = str(index)
            image.save(self.root / name, exif=exif)

    def cli(self, command, *args, error=None):
        params = [command]
        if command == "init":
            params.extend([self.root, "--task", self.task, "-o", self.output, "--intent", "观察编号"])
        else:
            params.append(self.task)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(map(str, [*params, *args])))
        self.assertEqual(code, int(error is not None), err.getvalue() or out.getvalue())
        if error is not None:
            self.assertIn(error, err.getvalue())
            return
        return json.loads(out.getvalue())

    def start(self, groups, *args):
        write_bursts(self.source, groups, batch_id="261230-042")
        return self.cli("init", "--list", self.source, "--no-selection", *args)

    def annotate(self, plan):
        ratings = read(plan["aesthetics"])
        for i, row in enumerate(ratings["frames"]):
            row.update(aesthetic_score=80 - i, aesthetic_reason="机身完整")
        save(plan["aesthetics"], ratings)
        for part in plan["parts"]:
            request = {"burst_id": part["burst_id"], "key_weights": {"number": 2}, "regions": []}
            for frame in part["frames"]:
                item = {k: frame[k] for k in ("source", "frame_id", "preview_size")}
                request["regions"].extend([
                    dict(item, region_id="body", region_type="general", box=[180, 130, 520, 350]),
                    dict(item, region_id="number", region_type="key", box=[280, 190, 420, 280]),
                ])
            save(part["request"], request)

    def test_agent_selections_are_per_final_group_and_survive_retry(self):
        write_bursts(self.source, [self.names], batch_id="261230-042")
        self.cli("init", "--list", self.source, "--no-subject-split")
        self.annotate(self.cli("next"))
        state = self.cli("submit", "--group", 1)
        self.assertEqual(state["state"], "pending")
        self.assertEqual(self.cli("next")["selection_file"], state["selection_file"])
        [group] = read(state["selection_context"])["groups"]
        self.assertEqual(group["quota"], dict(pick=1, alt=0, reserve=1))
        self.assertEqual(group["frames"][0]["aesthetic_reason"], "机身完整")
        self.assertIn("number", group["frames"][0]["features"])
        path = Path(state["selection_file"])
        draft = read(path)
        self.cli("publish", "--group", 1, error="推荐数量")
        pick = dict(burst_id=1, frame_id=2, source="乙.png", tier="pick", reason="编号更清楚")
        reserve = dict(burst_id=1, frame_id=1, source="甲.jpg", tier="reserve", reason="构图更好")
        for field, value, error in (("source", "甲.jpg", "source"), ("frame_id", True, "整数"),
                                    ("reason", " ", "理由"), ("tier", "best", "档位")):
            save(path, dict(draft, selections=[{**pick, field: value}, reserve]))
            self.cli("publish", "--group", 1, error=error)
        save(path, dict(draft, selections=[pick, pick]))
        self.cli("publish", "--group", 1, error="重复")
        save(path, dict(draft, revision="stale", selections=[pick, reserve]))
        self.cli("publish", "--group", 1, error="版本")
        self.assertFalse(self.output.exists())
        save(path, dict(draft, selections=[reserve, pick]))
        with patch("ai_culling.workflow.score_burst", side_effect=AssertionError("re-scored")):
            with patch("ai_culling.workflow.write_final_previews", side_effect=OSError("disk full")):
                self.cli("publish", "--group", 1, error="disk full")
            self.assertEqual(self.cli("status")["selection_file"], str(path))
            result = self.cli("publish", "--group", 1)
        self.assertEqual(result["state"], "ready")
        save(path, {})
        self.cli("finalize")
        listing = self.output / "selection_list.txt"
        rows = listing.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(rows), 3)
        self.assertIn("\tpick\t乙.png\t", rows[1])
        self.assertIn("\treserve\t甲.jpg\t", rows[2])
        scores = read(self.output / "scores_0001.json")["frames"]
        manifest = read(self.output / "manifest_0001.json")["frames"]
        self.assertNotIn("selection", scores[2])
        for before, score, info in zip(state["reports"][0]["frames"], scores, manifest, strict=True):
            self.assertEqual(score["ranks"], before["ranks"])
            self.assertEqual(score.get("selection"), info.get("selection"))
            with Image.open(self.output / info["preview"]) as photo:
                packet = read_score_metadata(photo)
                self.assertEqual(packet.get("selection"), score.get("selection"))
                if score["source"] == "乙.png":
                    self.assertEqual(packet["selection"], dict(tier="pick", reason="编号更清楚"))
                    self.assertTrue(packet["summary"].startswith("Pick · 编号更清楚"))
                    self.assertIn("编号更清楚", photo.getexif()[40092].decode("utf-16le"))
        plan = self.cli("next", "--group", 1)
        Path(plan["list"]).write_text("甲.jpg\n乙.png\n\n丙.jpg\n丁.jpeg\n", encoding="utf-8")
        self.annotate(self.cli("next", "--group", 1))
        revised = self.cli("submit", "--group", 1, "--replace", "--hold")
        groups = read(revised["selection_context"])["groups"]
        self.assertEqual(len(groups), 2)
        path = revised["selection_file"]
        one = dict(reserve, tier="pick")
        save(path, dict(read(path), selections=[one, pick]))
        self.cli("publish", "--group", 1, error="推荐数量")
        save(path, dict(read(path), selections=[one, dict(pick, burst_id=2, source="丁.jpeg")]))
        self.cli("publish", "--group", 1)
        self.cli("finalize")
        text = listing.read_text(encoding="utf-8")
        self.assertNotIn("乙.png", text)
        self.assertIn("-R1-01\tpick", text)
        self.assertIn("-R1-02\tpick", text)
        self.assertTrue((self.output / manifest[1]["preview"]).is_file())

    def test_selection_ratios_and_subject_splits(self):
        write_bursts(self.source, [self.names])
        self.cli("init", "--list", self.source, "--pick-ratio", "0.8", error="比例")
        self.cli("init", "--list", self.source, "--pick-ratio", "0.5", "--reserve-ratio", "1",
                 "--min-subject-similarity", "1", "--format", "png")
        self.annotate(self.cli("next"))
        # Force a cut directly in the scoring stage to check the actual subject partition.
        from ai_culling.workflow import score_burst
        from ai_culling.workflow_exports import keep_boundaries

        def split(*args, **kwargs):
            kwargs["min_subject_similarity"] = None
            return keep_boundaries(score_burst(*args, **kwargs), {3})

        with patch("ai_culling.workflow.score_burst", side_effect=split):
            state = self.cli("submit", "--group", 1)
        [group] = read(state["selection_context"])["groups"]
        self.assertEqual(group["quota"], dict(pick=1, alt=1, reserve=1))
        path = state["selection_file"]
        answers = [dict(burst_id=1, frame_id=i, source=self.names[i-1], tier=tier, reason="编号完整")
                   for i, tier in enumerate(("pick", "alt", "reserve"), 1)]
        save(path, dict(read(path), selections=answers + [dict(answers[0], frame_id=4, source="丁.jpeg")]))
        self.cli("publish", "--group", 1, error="推荐数量")
        save(path, dict(read(path), selections=answers))
        result = self.cli("publish", "--group", 1)
        self.assertEqual(len(result["exported"]), 2)
        self.assertNotIn("selection", result["reports"][0]["frames"][3])
        self.cli("finalize")
        with Image.open(next(self.output.glob("*/丙.png"))) as photo:
            self.assertEqual(read_score_metadata(photo)["selection"]["tier"], "reserve")

    def test_original_names_collisions_across_subfolders_and_rework(self):
        names = ["A/DSC_1234.JPG", "B/DSC_1234.JPG", "DSC_1234__2.JPG", "丁.jpeg"]
        for name in names[:3]:
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes((self.root / self.names[0]).read_bytes())
        self.start([names], "--no-subject-split")
        plan = self.cli("next")
        self.assertTrue(Path(plan["parts"][0]["frames"][0]["preview"]).name.startswith("0001_"))
        self.annotate(plan)
        for args in ((), ("--replace",)):
            result = self.cli("submit", "--group", 1, *args)
            label = result["exported"][0]["group_name"]
            self.assertEqual(self.cli("finalize")["state"], "complete")
            report = read(self.output / "manifest_0001.json")
            self.assertEqual(report["filename_mode"], "source")
            expected = ["DSC_1234.JPG", "DSC_1234__3.JPG", "DSC_1234__2.JPG", "丁.jpeg"]
            self.assertEqual([f["preview"] for f in report["frames"]], [f"{label}/{n}" for n in expected])
            self.assertEqual([f["source"] for f in report["frames"]], names)
            self.assertEqual({p.name for p in (self.output / label).iterdir()}, set(expected))

    def test_finalize_existing_indexed_release_without_renaming_it(self):
        self.start([["丁.jpeg"]])
        self.annotate(self.cli("next"))
        submission = self.cli("submit", "--group", 1)
        path = Path(submission["accepted"]) / "manifest_0001.json"
        manifest = read(path)
        manifest.pop("filename_mode")
        frame = manifest["frames"][0]
        photo = self.output / frame["preview"]
        old = photo.with_name("0001_丁.jpg")
        photo.rename(old)
        frame["preview"] = old.relative_to(self.output).as_posix()
        save(path, manifest)
        self.assertEqual(self.cli("finalize")["state"], "complete")
        self.assertTrue(old.is_file())
        self.assertFalse(photo.exists())

    def test_scan_and_resume_after_agent_and_subject_splits(self):
        source_bytes = [(self.root / name).read_bytes() for name in self.names]
        start = self.cli("init", "--max-interval", "0.5", "--max-frames", 3,
                         "--min-subject-similarity", "1")
        self.assertEqual(start["total_groups"], 2)
        self.assertEqual(read_bursts(self.task / "burst_list.txt"), [self.names[:3], self.names[3:]])
        first = self.cli("next")
        self.assertEqual(first["intent"], "观察编号")
        Path(first["list"]).write_text("甲.jpg\n\n乙.png\n丙.jpg\n", encoding="utf-8")
        plan = self.cli("next")
        self.assertEqual([p["burst_id"] for p in plan["parts"]], [1, 2])
        frame = plan["parts"][1]["frames"][0]
        self.assertEqual(frame["frame_id"], 1)
        self.assertEqual(frame["preview"], first["parts"][0]["frames"][1]["preview"])
        self.annotate(plan)
        self.assertEqual(self.cli("next"), plan)
        self.cli("finalize", error="未提交")
        with patch("ai_culling.sam31.Sam31", side_effect=AssertionError("Direct loaded SAM")):
            one = self.cli("submit", "--group", 1, "--check")
        self.assertEqual(one["next_group"], 2)
        self.assertEqual(one["final_groups"], 3)
        self.assertEqual(len(list(self.output.glob("*/*.jpg"))), 3)
        self.assertFalse((self.output / "final_groups.json").exists())
        self.assertEqual(one["reports"][1]["subject_split"]["count"], 2)
        for part in one["reports"]:
            for name in part["checks"]:
                self.assertTrue((Path(one["accepted"]) / name).is_file())
        self.cli("submit", "--group", 1, error="进度")
        next_group = self.cli("next")
        self.assertEqual(next_group["group"], 2)
        self.assertEqual(next_group["parts"][0]["burst_id"], 3)
        self.assertEqual(read_bursts(Path(next_group["reviewed_list"])),
                         [self.names[:1], self.names[1:3], self.names[3:]])
        self.annotate(next_group)
        self.assertEqual(self.cli("submit", "--group", 2)["state"], "ready")
        self.assertEqual(self.cli("next")["state"], "ready")
        # Later draft edits cannot change accepted requests or ratings.
        save(plan["aesthetics"], {})
        save(plan["parts"][1]["request"], {})
        Path(plan["list"]).write_text("甲.jpg\n乙.png\n丙.jpg\n", encoding="utf-8")
        self.cli("submit", "--replace", "--group", 1, error="美学评分")
        with (patch("ai_culling.workflow.score_burst", side_effect=AssertionError("re-scored")),
              patch("ai_culling.workflow.write_final_previews", side_effect=AssertionError("rendered"))):
            result = self.cli("finalize")
            self.assertEqual(self.cli("finalize"), result)
        self.assertEqual(result["final_groups"], 4)
        self.assertEqual(self.cli("status"), result)
        self.assertTrue(self.cli("next", "--group", 2)["submitted"])
        self.assertEqual(read_bursts(self.output / "reviewed.txt"),
                         [self.names[:1], self.names[1:3], self.names[3:]])
        self.assertEqual(read_bursts(self.output / "burst_list.txt"), [[n] for n in self.names])
        self.assertEqual(read_batch_id(self.output / "burst_list.txt"), start["batch_id"])
        for i, name in enumerate(self.names, 1):
            group = self.output / f"{result['batch_id']}-{i:04d}"
            [photo] = group.iterdir()
            with Image.open(photo) as img:
                self.assertEqual(img.size, (720, 480))
                self.assertEqual(JpegImagePlugin.get_sampling(img), 0)
                data = read_score_metadata(img)
                self.assertEqual(data["group_name"], group.name)
                self.assertEqual(data["source"], name)
                self.assertEqual(data["aesthetic_reason"], "机身完整")
                self.assertEqual(data["ranks"]["general_sharpness"], {"rank": 1, "count": 1})
        self.assertEqual(source_bytes, [(self.root / name).read_bytes() for name in self.names])

    def test_bad_partition_or_partial_submission_cannot_skip_a_photo(self):
        self.start([self.names[:3]])
        plan = self.cli("next")
        for wrong in ("甲.jpg\n乙.png", "乙.png\n甲.jpg\n丙.jpg", "甲.jpg\n乙.png\n乙.png\n丙.jpg"):
            Path(plan["list"]).write_text(wrong, encoding="utf-8")
            self.cli("next", error="空行")
        Path(plan["list"]).write_text("甲.jpg\n\n乙.png\n丙.jpg", encoding="utf-8")
        plan = self.cli("next")
        self.annotate(plan)
        second = plan["parts"][1]["request"]
        good = read(second)
        for wrong, message in (({"burst_id": 1}, "burst_id"), ({"regions": good["regions"][:2]}, "缺少帧")):
            save(second, {**good, **wrong})
            self.cli("submit", "--group", 1, error=message)
        good["regions"][0]["source"] = "甲.jpg"
        save(second, good)
        self.cli("submit", "--group", 1, error="source")
        del good["regions"][0]["source"]
        save(second, good)
        self.cli("submit", "--group", 1, error="source")
        self.assertEqual(self.cli("status")["done_groups"], 0)
        self.assertFalse(list((self.task / "accepted").glob("*")))
        self.annotate(plan)
        self.assertEqual(self.cli("submit", "--group", 1)["state"], "ready")

    def test_revision_is_atomic_and_failed_export_can_retry(self):
        self.start([self.names[:2]], "--format", "png", "--no-subject-split")
        plan = self.cli("next")
        self.annotate(plan)
        first = self.cli("submit", "--group", 1)
        before = read(self.task / "progress.json")
        ratings = read(plan["aesthetics"])
        ratings["frames"][0]["aesthetic_score"] = -2
        save(plan["aesthetics"], ratings)
        self.cli("submit", "--group", 1, "--replace", error="aesthetic_score")
        self.assertEqual(read(self.task / "progress.json"), before)
        ratings["frames"][0]["aesthetic_score"] = 34
        save(plan["aesthetics"], ratings)
        with patch("ai_culling.workflow.write_final_previews", side_effect=OSError("out of space")):
            self.cli("submit", "--group", 1, "--replace", error="out of space")
        self.assertEqual(read(self.task / "progress.json"), before)
        self.assertEqual(len(list(self.output.glob("*/*.png"))), 2)
        self.assertEqual(self.cli("status")["pending_group"], 1)
        with patch("ai_culling.workflow.score_burst", side_effect=AssertionError("re-scored")):
            revised = self.cli("publish", "--group", 1)
        self.assertNotEqual(first["accepted"], revised["accepted"])
        self.assertTrue(Path(first["accepted"]).exists())
        self.assertEqual(revised["exported"][0]["group_name"], "261230-042-0001-R1")
        self.assertEqual(self.cli("status")["state"], "ready")
        self.assertEqual(self.cli("finalize")["state"], "complete")
        self.assertEqual(len(list(self.output.glob("*/*.png"))), 4)
        scores = read(self.output / "scores_0001.json")
        self.assertNotIn("subject_split", scores)
        self.assertEqual(scores["frames"][0]["aesthetic_score"], 34)

    def test_excluded_key_remains_missing_through_publish(self):
        self.start([self.names[:2]])
        plan = self.cli("next")
        self.annotate(plan)
        path = plan["parts"][0]["request"]
        request = read(path)
        request["regions"] += [dict(r, region_id="rotor", region_type="exclude")
                               for r in request["regions"] if r["region_type"] == "key"]
        save(path, request)
        held = self.cli("submit", "--group", 1, "--hold")
        expected = [{"region_id": "number", "region_type": "key"}]
        for row in held["reports"][0]["frames"]:
            self.assertEqual(row["exclusion_ids"], ["rotor"])
            self.assertEqual(row["empty_regions"], expected)
            self.assertIsNone(row["key_tenengrad"])
            self.assertIsNone(row["weighted_key_score"])
            self.assertIsNone(row["ranks"]["weighted_key_score"])
        self.cli("publish", "--group", 1)
        self.assertEqual(self.cli("finalize")["state"], "complete")
        photos = list(self.output.glob("*/*.jpg"))
        self.assertEqual(len(photos), 2)
        for photo in photos:
            with Image.open(photo) as image:
                meta = read_score_metadata(image)
                self.assertEqual(meta["empty_regions"], expected)
                self.assertIsNone(meta["weighted_key_score"])
                self.assertEqual([r["region_id"] for r in meta["region_scores"]], ["body"])

    def test_hold_check_then_publish_from_frozen_snapshot(self):
        self.start([self.names[:1], self.names[1:]])
        plan = self.cli("next")
        self.annotate(plan)
        held = self.cli("submit", "--group", 1, "--hold")
        self.assertEqual(held["state"], "pending")
        self.assertEqual(held["final_groups"], 0)
        self.assertTrue((Path(held["prepared"]) / held["reports"][0]["checks"][0]).is_file())
        self.assertFalse(self.output.exists())
        self.assertEqual(self.cli("next")["pending_group"], 1)
        self.cli("finalize", error="publish")
        self.cli("publish", "--group", 2, error="进度")
        save(plan["parts"][0]["request"], {})
        with patch("ai_culling.workflow.score_burst", side_effect=AssertionError("re-scored")):
            result = self.cli("publish", "--group", 1)
        self.assertEqual(result["next_group"], 2)
        self.assertEqual(result["exported"][0]["group_name"], "261230-042-0001")
        self.cli("publish", "--group", 1, error="进度")

    def test_rework_after_finalize_keeps_serials_and_indexes_only_current_photos(self):
        self.start([self.names[:2], self.names[2:]], "--no-subject-split")
        for i in (1, 2):
            self.annotate(self.cli("next"))
            self.cli("submit", "--group", i)
        self.cli("finalize")
        old = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.output.glob("*/*.jpg")}
        root = "261230-042-0001"
        other = "261230-042-0002"
        self.cli("submit", "--group", 1, "--replace")
        self.assertEqual(read(self.output / "workflow.json")["state"], "partial")
        self.cli("finalize")
        plan = self.cli("next", "--group", 1)
        Path(plan["list"]).write_text("甲.jpg\n\n乙.png\n", encoding="utf-8")
        self.annotate(self.cli("next", "--group", 1))
        revised = self.cli("submit", "--replace", "--group", 1)
        pieces = [root + "-R2-01", root + "-R2-02"]
        self.assertEqual([g["group_name"] for g in revised["exported"]], pieces)
        for i, name in enumerate(pieces, 1):
            [path] = (self.output / name).glob("*.jpg")
            with Image.open(path) as image:
                exif = image.getexif()
                self.assertIn(name, exif[270])
                data = read_score_metadata(image)
                self.assertEqual((data["group_name"], data["version"], data["piece"]), (name, 2, i))
            manifest = read(Path(revised["accepted"]) / f"manifest_{i:04d}.json")
            self.assertEqual(manifest["frames"][0]["group_name"], name)
        self.assertEqual(self.cli("finalize")["final_groups"], 3)
        active = read(self.output / "final_groups.json")["groups"]
        self.assertEqual([g["group_name"] for g in active], pieces + [other])
        self.assertEqual([n for g in active for n in g["sources"]], self.names)
        self.assertEqual((active[-1]["burst_id"], active[-1]["snapshot_burst_id"]), (3, 2))
        self.assertEqual(read(self.output / "scores_0003.json")["frames"][0]["group_name"], other)
        Path(plan["list"]).write_text("甲.jpg\n乙.png\n", encoding="utf-8")
        self.annotate(self.cli("next", "--group", 1))
        self.cli("submit", "--replace", "--group", 1)
        self.assertEqual(self.cli("finalize")["final_groups"], 2)
        self.assertFalse((self.output / "manifest_0003.json").exists())
        self.assertTrue(list((self.task / "summaries").glob("*/manifest_0003.json")))
        for name in [root, root + "-R1", *pieces, root + "-R3", other]:
            self.assertTrue((self.output / name).is_dir())
        for path, info in old.items():
            self.assertEqual((path.stat().st_mtime_ns, path.read_bytes()), info)

    def test_preserve_original_boundaries_even_when_rework_removes_a_cut(self):
        self.start([self.names[:3], self.names[3:]], "--no-subject-split")
        path = Path(self.cli("next")["list"])
        path.write_text("甲.jpg\n\n乙.png\n丙.jpg", encoding="utf-8")
        self.annotate(self.cli("next"))
        self.cli("submit", "--group", 1)
        path.write_text("甲.jpg\n乙.png\n\n丙.jpg", encoding="utf-8")
        self.annotate(self.cli("next", "--group", 1))
        held = self.cli("submit", "--replace", "--group", 1, "--hold")
        revised = self.cli("publish", "--group", 1)
        self.assertEqual(held["reports"][0]["subject_split"], revised["reports"][0]["subject_split"])
        self.assertEqual(held["reports"][0]["frames"][0]["ranks"],
                         revised["reports"][0]["frames"][0]["ranks"])
        self.assertEqual([g["group_name"] for g in revised["exported"]],
                         ["261230-042-0001-R1", "261230-042-0002-R1-01", "261230-042-0002-R1-02"])
        self.assertEqual(revised["reports"][0]["frames"][0]["ranks"]["aesthetic_score"]["count"], 1)
        self.annotate(self.cli("next"))
        self.assertEqual(self.cli("submit", "--group", 2)["exported"][0]["group_name"], "261230-042-0003")
        self.assertEqual(self.cli("finalize")["final_groups"], 4)

    def test_crash_after_folder_moves_recovers_whole_group_without_skipping_numbers(self):
        self.start([self.names[:1], self.names[1:3]], "--no-subject-split")
        self.annotate(self.cli("next"))
        self.cli("submit", "--group", 1)
        Path(self.cli("next")["list"]).write_text("乙.png\n\n丙.jpg", encoding="utf-8")
        self.annotate(self.cli("next"))

        def interrupted(path, data):
            if path.name == "progress.json":
                raise OSError("interrupted")
            replace_json(path, data)

        with (patch("ai_culling.workflow_exports.replace_json", side_effect=interrupted),
              patch("ai_culling.workflow_exports.recover")):
            self.cli("submit", "--group", 2, error="interrupted")
        self.assertTrue((self.task / "publishing.json").exists())
        self.assertEqual(self.cli("status")["pending_group"], 2)
        self.assertEqual([p.name for p in self.output.iterdir() if p.is_dir()], ["261230-042-0001"])
        conflict = self.output / "261230-042-0003"
        conflict.mkdir()
        sentinel = conflict / "existing"
        sentinel.write_bytes(b"keep")
        self.cli("publish", "--group", 2, error="占用")
        self.assertEqual(sentinel.read_bytes(), b"keep")
        self.assertFalse((self.output / "261230-042-0002").exists())
        conflict.rename(self.base / "existing")
        self.assertEqual(self.cli("publish", "--group", 2)["final_groups"], 3)
        self.assertEqual(self.cli("finalize")["state"], "complete")

    def test_finalize_validates_files_and_repairs_only_its_own_summary(self):
        self.start([self.names[:1]])
        self.annotate(self.cli("next"))
        self.cli("submit", "--group", 1)
        [photo] = self.output.glob("*/*.jpg")
        expected = photo.read_bytes()
        photo.write_bytes(expected[:-1])
        self.cli("finalize", error="不完整")
        photo.write_bytes(expected)
        summary = self.output / "final_groups.json"
        summary.write_bytes(b"unrelated")
        self.cli("finalize", error="占用")
        self.assertEqual(summary.read_bytes(), b"unrelated")
        summary.rename(self.base / "unrelated")
        self.cli("finalize")
        summary.write_bytes(b"corrupt")
        (self.output / "manifest_0001.json").unlink()
        self.cli("finalize")
        self.assertEqual(read(summary)["groups"][0]["sources"], self.names[:1])
        self.assertEqual(read(self.output / "manifest_0001.json")["count"], 1)

    def test_recover_after_commit_does_not_roll_back_or_rerender(self):
        self.start([self.names[:1]])
        self.annotate(self.cli("next"))
        original = Path.unlink

        def fail_cleanup(path, *args, **kwargs):
            if path == self.task / "publishing.json":
                raise PermissionError("busy")
            return original(path, *args, **kwargs)

        with patch.object(Path, "unlink", fail_cleanup):
            self.assertEqual(self.cli("submit", "--group", 1)["state"], "ready")
        self.assertTrue((self.task / "publishing.json").exists())
        with patch("ai_culling.workflow.write_final_previews", side_effect=AssertionError("rendered")):
            self.assertEqual(self.cli("status")["state"], "ready")
            self.assertFalse((self.task / "publishing.json").exists())
            self.assertEqual(self.cli("finalize")["state"], "complete")
        self.assertEqual(len(list(self.output.glob("*/*.jpg"))), 1)

    def test_upgrade_legacy_scored_then_completed_task(self):
        self.start([self.names[:1]])
        self.annotate(self.cli("next"))
        held = self.cli("submit", "--group", 1, "--hold")
        entry = read(self.task / "pending.json")
        legacy = {k: entry[k] for k in ("revision", "parts", "requests")}
        accepted = self.task / "accepted" / entry["revision"]
        accepted.parent.mkdir()
        Path(held["prepared"]).rename(accepted)
        (self.task / "pending.json").unlink()
        save(self.task / "progress.json", {"done": [legacy]})
        self.assertEqual(self.cli("status")["pending_group"], 1)
        with patch("ai_culling.workflow.score_burst", side_effect=AssertionError("re-scored")):
            self.cli("publish", "--group", 1)
            self.cli("finalize")
        [photo] = self.output.glob("*/*.jpg")
        original = photo.read_bytes()
        save(self.task / "progress.json", {"done": [legacy]})
        marker = self.output / "workflow.json"
        save(marker, {"task_id": read(marker)["task_id"], "final_groups": 1})
        self.assertEqual(self.cli("status")["state"], "complete")
        revised = self.cli("submit", "--group", 1, "--replace")
        self.assertEqual(revised["state"], "ready")
        self.assertEqual(revised["exported"][0]["group_name"], "261230-042-0001-R1")
        self.assertEqual(self.cli("finalize")["final_groups"], 1)
        self.assertEqual(photo.read_bytes(), original)

    def test_partial_summary_retry_keeps_publish_history_and_skips_render(self):
        self.start([self.names[:1]])
        self.annotate(self.cli("next"))
        self.cli("submit", "--group", 1)

        def fail_completion(path, data):
            if data.get("state") == "complete":
                raise OSError("write failure")
            replace_json(path, data)

        with patch("ai_culling.workflow.replace_json", side_effect=fail_completion):
            self.cli("finalize", error="write failure")
        self.assertEqual(self.cli("status")["state"], "ready")
        with patch("ai_culling.workflow.write_final_previews", side_effect=AssertionError("rendered")):
            self.assertEqual(self.cli("finalize")["state"], "complete")
        self.assertEqual(len(list(self.output.glob("*/*.jpg"))), 1)

    def test_independent_prompts_reuse_weights_but_never_propagate(self):
        self.start([self.names[:2], self.names[2:]])
        workflow = Workflow(self.task)
        checkpoint = self.base / "sam.pt"
        with patch("ai_culling.sam31.Sam31") as model:
            model.return_value.checkpoint = checkpoint
            model.return_value.return_value = [Image.new("1", (340, 220), 1)]
            for group in (1, 2):
                plan = workflow.next()
                self.annotate(plan)
                path = plan["parts"][0]["request"]
                request = read(path)
                first, _, second, _ = request["regions"]
                first["sam31"] = {"box": first.pop("box"), "padding": 0}
                second.pop("box")
                second["sam31"] = {"crop_box": [185, 132, 525, 352],
                                   "points": [[350, 240, 1], [220, 170, 0]]}
                save(path, request)
                result = workflow.submit(group, checkpoint=checkpoint)
                self.assertEqual(len(result["reports"][0]["frames"]), 2)
            model.assert_called_once_with(checkpoint)
            calls = model.return_value.call_args_list
            self.assertEqual([c.args[2] for c in calls], [1, 1, 1, 1])
            self.assertEqual(["points" in c.args[1] for c in calls], [False, True] * 2)
            self.assertEqual(len({c.args[0] for c in calls}), 4)
            workflow.submit(2, checkpoint=self.base / "other.pt", replace=True)
            self.assertEqual(model.call_count, 2)

    def test_optional_tracking_bundle_once_and_reuse_offline(self):
        self.start([self.names[:2]])
        plan = self.cli("next")
        self.annotate(plan)
        path = plan["parts"][0]["request"]
        request = read(path)
        first, key1, _, key2 = request["regions"]
        first["sam31"] = {"box": first.pop("box"), "padding": 0, "track_to": 2}
        request["regions"] = [first, key1, key2]
        save(path, request)
        with patch("ai_culling.sam31.Sam31", side_effect=RuntimeError("no CUDA")):
            self.cli("submit", "--group", 1, error="no CUDA")
        self.assertEqual(self.cli("status")["done_groups"], 0)
        with patch("ai_culling.sam31.Sam31") as sam:
            sam.return_value.return_value = [Image.new("1", (340, 220), 1)] * 2
            submitted = self.cli("submit", "--group", 1, "--checkpoint", self.base / "sam.pt")
            sam.assert_called_once_with(self.base / "sam.pt")
            saved = Path(submitted["accepted"]) / "regions_0001.zip"
            self.assertTrue(saved.is_file())
            self.assertEqual(self.cli("next", "--group", 1)["accepted_requests"], [str(saved)])
            self.cli("submit", "--group", 1, "--replace", "--request", saved)
            self.cli("finalize")
            self.assertEqual(sam.call_count, 1)
        scores = read(self.output / "scores_0001.json")
        self.assertEqual(scores["key_weights"], {"number": 1.0})
        self.assertEqual(len(scores["frames"]), 2)

    def test_preexisting_list_and_reviews_are_read_only_and_change_detection(self):
        table = self.base / "aesthetics.json"
        save(table, {"frames": [{"source": "甲.jpg", "aesthetic_score": 79}]})
        self.start([self.names[:2]], "--aesthetics", table, "--preview-side", 360)
        original = self.source.read_bytes()
        plan = self.cli("next")
        self.assertEqual(plan["parts"][0]["frames"][0]["preview_size"], [360, 240])
        self.assertEqual([r["aesthetic_score"] for r in read(plan["aesthetics"])["frames"]], [79, None])
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(read_batch_id(self.task / "burst_list.txt"), "261230-042")
        self.cli("init", "--list", self.source, error="已存在")
        (self.root / "甲.jpg").write_bytes(b"changed")
        self.cli("submit", "--group", 1, error="变化")
        self.assertFalse(self.output.exists())

    def test_refuse_existing_and_nested_output(self):
        self.output = self.task / "result"
        self.cli("init", error="不能互相包含")
        self.output = self.base / "existing"
        self.output.mkdir()
        self.cli("init", error="已存在")
        self.assertFalse(self.task.exists())

    def test_mismatched_ratings_or_changed_source_before_export(self):
        table = self.base / "aesthetics.json"
        save(table, {"frames": [{"source": "missing.jpg", "aesthetic_score": 79}]})
        write_bursts(self.source, [self.names[:1]])
        self.cli("init", "--list", self.source, "--aesthetics", table, error="没有匹配")
        self.cli("init", "--list", self.source)
        self.annotate(self.cli("next"))
        self.cli("submit", "--group", 1)
        (self.root / "甲.jpg").write_bytes(b"changed")
        self.cli("finalize", error="变化")
        self.assertEqual(len(list(self.output.glob("*/*.jpg"))), 1)
        self.assertFalse((self.output / "final_groups.json").exists())
        self.assertEqual(self.cli("status")["state"], "ready")
