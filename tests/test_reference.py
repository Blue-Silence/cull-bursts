"""Two rounds of annotation must not double inference or advance the task early."""

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from PIL import Image

from ai_culling.manifest import write_bursts
from ai_culling.regions import read_region_request
from ai_culling.sharpness import score_burst
from ai_culling.workflow import Workflow, initialize
from ai_culling.workflow_drafts import read_draft
from ai_culling.workflow_exports import load, replace_json
from tests.reference_checks import submit_checked
from tools.workflow import main


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.root, self.task, self.output = base / "原片", base / "task", base / "out"
        self.root.mkdir()
        self.names = ["甲.png", "乙.png", "丙.png", "丁.png", "戊.png"]
        noise = np.random.default_rng(10).integers(0, 255, (200, 320), dtype=np.uint8)
        for i, name in enumerate(self.names):
            image = np.full_like(noise, 120)
            image[98:136, 60:100] = noise[98:136, 60:100]
            if i == 0:  # Strongest distractor, inside the excluded band only.
                image[46:78, 30:290] = noise[46:78, 30:290]
            if i == 4:
                image[96:135, 210:260] = noise[96:135, 210:260]
            Image.fromarray(image).save(self.root / name)
        listing = base / "list.txt"
        write_bursts(listing, [self.names])
        initialize(self.root, self.task, self.output, selection=False, source=listing, preview_side=160,
                   min_subject_similarity=None)
        self.flow = Workflow(self.task)
        self.plan = self.flow.next()
        self.path = Path(self.plan["parts"][0]["request"])

    def draft(self, sam=False, names=None):
        result = {}
        for name in names or self.names:
            box = [10, 20, 150, 80]
            shape = {"sam31": {"box": box, "padding": 0}} if sam else {"box": box}
            result[name] = {"general": {"body": shape}, "exclude": {"blade": {"box": [10, 20, 150, 43]}}}
        return {"frames": result, "locate_keys": {"subject": "body"}}

    def complete(self, draft, index):
        draft["locate_keys"].update(keys=["logo"], reference_frame_id=index)
        draft["key_weights"] = {"logo": 5}
        draft["frames"][self.names[index - 1]]["key"] = {"logo": {"box": [30, 49, 49, 68]}}
        replace_json(self.path, draft)

    def test_one_native_recommendation_excludes_distractors_and_can_be_overridden(self):
        draft = self.draft()
        draft["frames"][self.names[0]]["general"]["other"] = {"box": [15, 49, 60, 75]}
        replace_json(self.path, draft)
        with patch("ai_culling.workflow.score_burst", side_effect=AssertionError("premature scoring")), \
             patch("ai_culling.workflow_keys.locate_keys", side_effect=AssertionError("premature D")), \
             patch("ai_culling.sam31.Sam31", side_effect=AssertionError("Direct loaded SAM")):
            got = self.flow.submit(1, hold=True)
        self.assertEqual(got["state"], "key_reference")
        ref, = got["references"]
        self.assertEqual(ref["frame_id"], 5)
        self.assertEqual(ref["request"], str(self.path))
        self.assertEqual(ref["preview"], self.plan["parts"][0]["frames"][4]["preview"])
        self.assertEqual(ref["preview_size"], [160, 100])
        self.assertFalse(self.output.exists())
        self.assertFalse(self.flow.pending.exists())
        self.assertEqual(Workflow(self.task).status()["state"], "review")
        self.assertEqual(load(self.path), draft)
        req = read_draft(self.path, 1, self.names, self.path.parent / "thumbnails")
        selected = [r for r in req["regions"] if r["region_id"] != "other"]
        report = score_burst(self.root, [self.names], 1, selected, min_subject_similarity=None)
        self.assertEqual(ref["tenengrad"], report["frames"][4]["general_sharpness"]["tenengrad"])
        self.complete(draft, 2)
        published = submit_checked(Workflow(self.task), 1)
        info = published["reports"][0]["key_location"]
        self.assertEqual(info["reference"], {"frame_id": 2, "source": self.names[1]})
        self.assertEqual(info["recommendation"]["frame_id"], 5)
        self.assertEqual(info["located"], 4)
        self.assertEqual(Workflow(self.task).finalize()["state"], "complete")
        old = load(self.task / "progress.json")
        replace_json(self.path, self.draft())
        self.assertEqual(Workflow(self.task).submit(1, replace=True)["state"], "key_reference")
        self.assertEqual(load(self.task / "progress.json"), old)

    def test_sam_resume_change_exclusion_and_use_suggestion_without_reinference(self):
        draft = self.draft(sam=True)
        replace_json(self.path, draft)
        with patch("ai_culling.sam31.Sam31") as model:
            model.return_value.return_value = [Image.new("1", (280, 120), 1)]
            original = self.flow.submit(1)
            self.assertEqual(model.return_value.call_count, 5)
        self.assertEqual(original["references"][0]["frame_id"], 5)
        with patch("ai_culling.sam31.Sam31", side_effect=AssertionError("repeated SAM")):
            with patch("ai_culling.workflow_reference.subject_tenengrad", side_effect=AssertionError("repeat")):
                self.assertEqual(Workflow(self.task).submit(1), original)
            del draft["frames"][self.names[0]]["exclude"]
            replace_json(self.path, draft)
            changed, = Workflow(self.task).submit(1)["references"]
            self.assertEqual(changed["frame_id"], 1)
            self.complete(draft, changed["frame_id"])
            result = submit_checked(Workflow(self.task), 1, hold=True)
            self.assertEqual(result["state"], "pending")
            folder = Path(result["prepared"])
            req = read_region_request(folder / "regions_0001.zip")
            self.assertEqual(sum("mask" in r for r in req["regions"]), 5)
            self.assertEqual(req["key_weights"], {"logo": 5})
            first = result["reports"][0]["frames"][0]
            self.assertEqual(first["general_tenengrad"], changed["tenengrad"])
            self.assertTrue(first["key_location"]["is_reference"])
            Workflow(self.task).publish(1)
            self.assertEqual(Workflow(self.task).finalize()["state"], "complete")

    def test_segments_use_local_ids_and_ties_prefer_middle_then_earlier(self):
        parts = [self.names[:1], self.names[1:3], self.names[3:]]
        Path(self.plan["list"]).write_text("\n\n".join("\n".join(p) for p in parts), encoding="utf-8")
        plan = self.flow.next()
        for i, part in enumerate(plan["parts"]):
            draft = self.draft(names=parts[i])
            if not i:
                del draft["locate_keys"]
            replace_json(Path(part["request"]), draft)
        refs = self.flow.submit(1)["references"]
        self.assertEqual([(r["burst_id"], r["frame_id"]) for r in refs], [(2, 1), (3, 2)])
        self.assertEqual(refs[0]["preview"], plan["parts"][1]["frames"][0]["preview"])
        self.assertFalse(self.output.exists())

    def test_tie_and_d_review_keep_recommendation_on_resume(self):
        draft = self.draft()
        # Give all frames exactly the same effective area and texture.
        for row in draft["frames"].values():
            row["exclude"]["tail"] = {"box": [97, 46, 135, 72]}
        replace_json(self.path, draft)
        ref, = self.flow.submit(1)["references"]
        self.assertEqual(ref["frame_id"], 3)
        self.complete(draft, 3)
        with patch("ai_culling.key_locator._match", return_value=(None, "试验拒绝")):
            got = submit_checked(Workflow(self.task), 1)
        self.assertEqual(got["state"], "key_review")
        path = Path(got["key_reviews"][0]["review_file"])
        fixes = load(path)
        for r in fixes:
            r["box"] = [30, 49, 49, 68]
        replace_json(path, fixes)
        with patch("ai_culling.workflow_keys.locate_keys", side_effect=AssertionError("repeated D")):
            result = Workflow(self.task).submit(1, hold=True)
        self.assertEqual(result["reports"][0]["key_location"]["recommendation"]["frame_id"], 3)
        self.assertEqual(result["reports"][0]["key_location"]["reviewed"], 4)

    def test_new_sam_key_does_not_rerun_general_or_collide_with_mask_names(self):
        draft = self.draft(sam=True)
        replace_json(self.path, draft)
        with patch("ai_culling.sam31.Sam31") as model:
            model.return_value.return_value = [Image.new("1", (280, 120), 1)]
            self.flow.submit(1)
            self.assertEqual(model.return_value.call_count, 5)
            self.complete(draft, 5)
            draft["frames"][self.names[4]]["key"]["manual"] = {
                "sam31": {"box": [100, 45, 135, 70], "padding": 0}}
            draft["key_weights"]["manual"] = 1
            replace_json(self.path, draft)
            model.return_value.return_value = [Image.new("1", (70, 50), 1)]
            result = submit_checked(Workflow(self.task), 1, hold=True)
            self.assertEqual(model.return_value.call_count, 6)
        bundle = read_region_request(Path(result["prepared"]) / "regions_0001.zip")
        masks = [r["mask"].metadata for r in bundle["regions"] if "mask" in r]
        self.assertEqual(len({m["file"] for m in masks}), 6)
        self.assertIn([70, 50], [m["mask_size"] for m in masks])

    def test_changed_prompt_or_checkpoint_invalidates_subject_cache(self):
        draft = self.draft(sam=True)
        checkpoint = self.task / "mock.pt"
        checkpoint.write_bytes(b"first")
        replace_json(self.path, draft)
        with patch("ai_culling.sam31.Sam31") as model:
            model.return_value.return_value = [Image.new("1", (280, 120), 1)]
            for count in (5, 10, 15):
                Workflow(self.task).submit(1, checkpoint=checkpoint)
                self.assertEqual(model.return_value.call_count, count)
                if count == 5:
                    checkpoint.write_bytes(b"second")
                else:
                    draft["frames"][self.names[0]]["general"]["body"]["sam31"]["dilate_px"] = 0
                    replace_json(self.path, draft)

    def test_mixed_general_can_fall_back_to_explicit_annotations(self):
        draft = self.draft(sam=True)
        draft["frames"][self.names[0]]["general"]["body"] = {"box": [10, 20, 150, 80]}
        replace_json(self.path, draft)
        with patch("ai_culling.sam31.Sam31") as model:
            model.return_value.return_value = [Image.new("1", (280, 120), 1)]
            self.assertEqual(self.flow.submit(1)["state"], "key_reference")
            self.assertEqual(model.return_value.call_count, 4)
        del draft["locate_keys"]
        replace_json(self.path, draft)
        with patch.object(Workflow, "_segment", side_effect=AssertionError("repeated SAM")):
            result = Workflow(self.task).submit(1, hold=True)
        self.assertEqual(result["state"], "pending")
        self.assertNotIn("key_location", result["reports"][0])
        req = read_region_request(Path(result["prepared"]) / "regions_0001.zip")
        self.assertEqual(sum("mask" in r for r in req["regions"]), 4)

    def test_actual_reference_review_blocks_d_and_requires_fresh_approval_after_edit(self):
        draft = self.draft()
        replace_json(self.path, draft)
        self.assertEqual(self.flow.submit(1)["references"][0]["frame_id"], 5)
        self.complete(draft, 2)
        original = Path(self.plan["parts"][0]["frames"][1]["preview"])
        data = original.read_bytes()
        with patch("ai_culling.workflow_keys.locate_keys", side_effect=AssertionError("premature D")), \
             patch("ai_culling.workflow.score_burst", side_effect=AssertionError("premature scoring")):
            first = self.flow.submit(1, confirm_keys=True)
            self.assertEqual(first["state"], "reference_review")
            item, = first["reference_reviews"]
            self.assertEqual((item["frame_id"], item["source"], item["keys"]), (2, self.names[1], ["logo"]))
            self.assertEqual(original.read_bytes(), data)
            with Image.open(item["preview"]) as check:
                self.assertEqual(check.size, (160, 100))
                self.assertGreater(np.asarray(check)[:, :, 0].max(), 200)
                self.assertTrue(np.any(np.ptp(np.asarray(check), axis=2) > 80))
            self.assertFalse(self.flow.pending.exists())
            self.assertFalse(self.output.exists())
            with patch("ai_culling.workflow_reference.draw_template_preview", side_effect=AssertionError("redraw")):
                self.assertEqual(Workflow(self.task).submit(1), first)
            draft["frames"][self.names[1]]["key"]["logo"]["box"] = [29, 49, 50, 68]
            replace_json(self.path, draft)
            edited, = self.flow.submit(1, approve_reference=[item["review_id"]])["reference_reviews"]
            self.assertNotEqual(edited["review_id"], item["review_id"])
            self.complete(self.draft(), 5)
            changed, = self.flow.submit(1, approve_reference=[edited["review_id"]])["reference_reviews"]
            self.assertEqual(changed["frame_id"], 5)
            self.assertNotEqual(changed["review_id"], edited["review_id"])
        stream = io.StringIO()
        with redirect_stdout(stream):
            code = main(["submit", str(self.task), "--group", "1", "--hold",
                         "--approve-reference", changed["review_id"]])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stream.getvalue())["state"], "pending")

    def test_review_is_per_segment_and_any_unchecked_segment_blocks_the_group(self):
        parts = [self.names[:2], self.names[2:]]
        Path(self.plan["list"]).write_text("\n\n".join("\n".join(p) for p in parts), encoding="utf-8")
        for segment, names in zip(self.flow.next()["parts"], parts, strict=True):
            draft = self.draft(names=names)
            draft["locate_keys"].update(keys=["logo"], reference_frame_id=1)
            draft["frames"][names[0]]["key"] = {"logo": {"circle": [40, 58, 9]}}
            replace_json(Path(segment["request"]), draft)
        with patch("ai_culling.workflow_keys.locate_keys", side_effect=AssertionError("premature D")):
            first, second = self.flow.submit(1)["reference_reviews"]
            self.assertEqual([first["burst_id"], second["burst_id"]], [1, 2])
            self.assertEqual(second["source"], self.names[2])
            partial = self.flow.submit(1, approve_reference=[first["review_id"]])
            self.assertEqual(partial["reference_reviews"], [second])
            self.assertFalse(self.output.exists())
        done = Workflow(self.task).submit(1, hold=True, approve_reference=[second["review_id"]])
        self.assertEqual(done["state"], "pending")
        self.assertEqual(len(done["reports"]), 2)

    def test_declared_or_resaved_thumbnails_cannot_shrink_the_reference(self):
        self.complete(self.draft(), 1)
        request = read_draft(self.path, 1, self.names, self.path.parent / "thumbnails")
        key = next(r for r in request["regions"] if r["region_type"] == "key")
        key["preview_size"] = [80, 50]
        replace_json(self.path, request)
        with self.assertRaisesRegex(ValueError, "preview_size"):
            self.flow.submit(1)
        self.complete(self.draft(), 1)
        item, = self.flow.submit(1)["reference_reviews"]
        Image.new("RGB", (80, 50)).save(item["preview"])
        with self.assertRaisesRegex(ValueError, "尺寸"):
            self.flow.submit(1, approve_reference=[item["review_id"]])

    def test_reject_incomplete_or_empty_subject_and_unfinished_rule(self):
        for kind in ("missing", "empty", "key", "wrong"):
            draft = self.draft()
            row = draft["frames"][self.names[0]]
            if kind == "missing":
                del row["general"]
            elif kind == "empty":
                row["exclude"]["blade"]["box"] = [0, 0, 160, 100]
            elif kind == "key":
                row["key"] = {"logo": {"box": [30, 49, 49, 68]}}
            else:
                draft["locate_keys"]["subject"] = "tail"
            replace_json(self.path, draft)
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self.flow.submit(1)
        self.assertFalse(self.output.exists())
        self.assertFalse(self.flow.pending.exists())
