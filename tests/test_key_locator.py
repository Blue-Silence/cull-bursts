"""D-only localisation and the handoff to the reviewing agent before scoring."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image

from ai_culling.key_locator import _match, _rotation
from ai_culling.manifest import write_bursts
from ai_culling.regions import read_region_request
from ai_culling.workflow import Workflow, initialize
from ai_culling.workflow_exports import load, replace_json


class LocatorTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.root = base / "原片"
        self.root.mkdir()
        self.task = base / "任务"
        self.output = base / "结果"
        self.names = [f"直升机{i}.png" for i in range(5)]
        self.shifts = [0, 50, -36, 42, 16]
        rng = np.random.default_rng(62)
        mark, text = rng.integers(0, 255, (2, 31, 31), dtype=np.uint8)
        for i, (name, offset) in enumerate(zip(self.names, self.shifts)):
            image = np.full((300, 600), 100, np.uint8)
            image[100:131, 140+offset:171+offset] = mark
            if i != 2:
                image[150:181, 430+offset:461+offset] = text
            Image.fromarray(image).save(self.root / name)
        source = base / "list.txt"
        write_bursts(source, [self.names], batch_id="261231-018")
        initialize(self.root, self.task, self.output, source=source, min_subject_similarity=None)
        self.flow = Workflow(self.task)
        plan = self.flow.next()
        self.work = Path(plan["work"])
        self.path = Path(plan["parts"][0]["request"])

    def draft(self, sam=False):
        request = dict(burst_id=1, locate_keys=dict(subject="body", keys=["badge", "text"]),
                       key_weights={"badge": 2, "text": 1}, regions=[])
        for j, (source, dx) in enumerate(zip(self.names, self.shifts), 1):
            f = dict(source=source, frame_id=j, preview_size=[600, 300])
            box = [70+dx, 70, 510+dx, 210]
            shape = {"sam31": {"box": box, "padding": 0}} if sam else {"box": box}
            request["regions"].extend([dict(f, region_id="body", region_type="general", **shape),
                                       dict(f, region_id="rotor", region_type="exclude", box=[50, 70, 520, 80])])
            if j in (1, 5):
                x = 140+dx
                polygon = [[x,100], [x+30,100], [x+30,130], [x,130]]
                hole = [[x+4,102], [x+8,102], [x+6,106]]
                request["regions"].extend([
                    dict(f, region_id="badge", region_type="key", polygon=polygon, holes=[hole]),
                    dict(f, region_id="text", region_type="key", box=[430+dx,150,461+dx,181])])
        replace_json(self.path, request)
        return request

    def test_next_explains_agent_and_local_boundaries_on_resume(self):
        plan = Workflow(self.task).next()
        guidance = plan["annotation_guidance"]
        for term in ("Agent", "本帧独立", "SAM", "排除区", "首尾", "组内和跨组", "locate_keys"):
            self.assertIn(term, guidance)

    def test_direct_review_before_score_and_reuse(self):
        draft = self.draft()
        with patch("ai_culling.workflow.score_burst", side_effect=AssertionError("premature score")), \
             patch("ai_culling.sam31.Sam31", side_effect=AssertionError("Direct loaded SAM")):
            result = self.flow.submit(1)
        self.assertEqual(result["state"], "key_review")
        self.assertIn("本帧独立", result["action"])
        self.assertIn("禁止从其他帧", result["action"])
        self.assertNotIn("align_keys", result["action"])
        self.assertEqual(result["done_groups"], 0)
        self.assertFalse(self.flow.pending.exists())
        self.assertFalse(self.output.exists())
        info, = result["key_reviews"]
        self.assertEqual(info["method"], "D")
        self.assertEqual(info["located"], 5)
        failed, = info["review"]
        self.assertEqual((failed["frame_id"],failed["region_id"]), (3,"text"))
        self.assertTrue(Path(failed["preview"]).is_file())
        file = Path(info["review_file"])
        decisions = load(file)
        self.assertNotIn("box",decisions[0])
        self.assertNotIn("polygon",decisions[0])
        with patch("ai_culling.workflow_keys.locate_keys",side_effect=AssertionError("repeated D")):
            self.assertEqual(Workflow(self.task).submit(1,confirm_keys=True)["state"],"key_review")
            replace_json(file,[])
            with self.assertRaisesRegex(ValueError, "保留全部"):
                self.flow.submit(1)
            decisions[0]["box"] = [391,149,428,182]
            replace_json(file,decisions)
            result = Workflow(self.task).submit(1, hold=True)
        self.assertEqual(result["state"],"pending")
        report = result["reports"][0]["key_location"]
        self.assertEqual(report, {"method":"D","located":5,"reviewed":1})
        resolved = read_region_request(Path(result["prepared"]) / self.path.name)
        self.assertEqual(resolved["key_weights"],draft["key_weights"])
        items = {(r["frame_id"],r["region_id"]):r for r in resolved["regions"]}
        self.assertEqual(items[3,"text"]["box"],decisions[0]["box"])
        for i in (2,3,4):
            self.assertAlmostEqual(items[i,"badge"]["polygon"][0][0],140+self.shifts[i-1],delta=1)
            self.assertAlmostEqual(items[i,"badge"]["holes"][0][0][0],144+self.shifts[i-1],delta=1)
        self.assertEqual(load(self.path),draft)
        self.assertTrue(all(row in resolved["regions"] for row in draft["regions"]))
        self.flow.publish(1)
        self.assertEqual(Workflow(self.task).finalize()["state"],"complete")

    def test_masked_anchor_review_resumes_without_model(self):
        self.draft(sam=True)
        with patch("ai_culling.sam31.Sam31") as model:
            model.return_value.return_value = [Image.new("1",(440,140),1)]
            first = self.flow.submit(1)
            self.assertEqual(model.return_value.call_count,5)
        info, = first["key_reviews"]
        self.assertEqual(info["located"], 5)
        path = Path(info["review_file"])
        decisions = load(path)
        decisions[0]["absent"] = True
        replace_json(path,decisions)
        with patch("ai_culling.sam31.Sam31",side_effect=AssertionError("repeated SAM")), \
             patch("ai_culling.workflow_keys.locate_keys",side_effect=AssertionError("repeated D")):
            submitted = Workflow(self.task).submit(1)
        accepted = Path(submitted["accepted"])
        self.assertEqual(submitted["reports"][0]["key_location"]["reviewed"], 1)
        request = read_region_request(accepted/"regions_0001.zip")
        self.assertEqual(sum("mask" in r for r in request["regions"]),5)
        self.assertEqual(sum(r["region_id"]=="text" for r in request["regions"]),4)
        scores = load(accepted/"scores_0001.json")
        self.assertIsNone(scores["frames"][2]["weighted_key_score"])
        self.assertEqual(scores["frames"][2]["exclusion_ids"],["rotor"])
        self.assertEqual(load(accepted/"key_matches_0001.json")["decisions"], decisions)

    def test_manual_key_wins_and_draft_change_invalidates_review(self):
        draft = self.draft()
        prior = self.flow.submit(1)
        self.assertEqual(prior["state"],"key_review")
        manual = dict(frame_id=3,source=self.names[2],preview_size=[600,300],
                      region_id="text",region_type="key",box=[371,151,413,186])
        draft["regions"].append(manual)
        replace_json(self.path,draft)
        done = self.flow.submit(1)
        saved = read_region_request(Path(done["accepted"])/self.path.name)
        self.assertEqual([r for r in saved["regions"] if r["frame_id"]==3 and r["region_id"]=="text"],[manual])

    def test_no_fallback_on_visible_features_and_partial_review(self):
        self.draft()
        with patch("ai_culling.key_locator._match", return_value=(None, "试验拒绝")) as matcher:
            result = self.flow.submit(1)
        info, = result["key_reviews"]
        self.assertEqual(info["located"], 0)
        self.assertEqual(len(info["review"]), 6)
        self.assertEqual(matcher.call_count, 6)
        path = Path(info["review_file"])
        answers = load(path)
        answers[0]["union"] = [{"box": [190,100,201,131]}, {"box": [201,100,221,131]}]
        replace_json(path, answers)
        again = Workflow(self.task).submit(1, hold=True)
        self.assertEqual(len(again["key_reviews"][0]["review"]), 5)
        self.assertFalse(self.flow.pending.exists())
        self.assertFalse(self.output.exists())

    def test_missing_key_without_rule_is_intentional(self):
        draft = self.draft()
        with self.assertRaises(ValueError):
            read_region_request(self.path)
        del draft["locate_keys"]
        replace_json(self.path,draft)
        result = self.flow.submit(1)
        self.assertEqual(load(Path(result["accepted"])/self.path.name),draft)

    def test_split_segment_review_stops_entire_group(self):
        draft = self.draft()
        (self.work / "burst_list.txt").write_text(
            self.names[0] + "\n\n" + "\n".join(self.names[1:]) + "\n", encoding="utf-8")
        plan = self.flow.next()
        first = [r for r in draft["regions"] if r["frame_id"] == 1]
        replace_json(self.path, {"burst_id": 1, "regions": first})
        second = [dict(r, frame_id=r["frame_id"]-1) for r in draft["regions"] if r["frame_id"] > 1]
        second.append(dict(frame_id=1, source=self.names[1], preview_size=[600,300],
                           region_type="key", region_id="text", box=[480,150,511,181]))
        request = dict(burst_id=2, regions=second, locate_keys={"subject":"body","keys":["text"]})
        replace_json(Path(plan["parts"][1]["request"]), request)
        with patch("ai_culling.workflow.score_burst",side_effect=AssertionError("premature score")):
            result = self.flow.submit(1)
        info, = result["key_reviews"]
        row, = info["review"]
        self.assertEqual((info["burst_id"], row["frame_id"], row["source"]), (2,2,self.names[2]))
        self.assertEqual(row["preview"], plan["parts"][1]["frames"][1]["preview"])
        self.assertFalse(self.output.exists())

    def test_tiny_anchor_directly_requests_review(self):
        draft = self.draft()
        first = next(r for r in draft["regions"] if r["region_id"]=="text")
        first["box"] = [430,150,435,155]
        replace_json(self.path, draft)
        info, = self.flow.submit(1)["key_reviews"]
        self.assertEqual(info["located"],3)
        self.assertEqual([row["frame_id"] for row in info["review"]],[2,3,4])
        self.assertTrue(all("过小" in row["reason"] for row in info["review"]))

    def test_ambiguous_or_absent_subject_and_review_identity(self):
        draft = self.draft()
        body = next(r for r in draft["regions"] if r["frame_id"] == 3 and r["region_id"] == "body")
        body["box"] = [150,70,290,210]
        replace_json(self.path,draft)
        result = self.flow.submit(1)
        info, = result["key_reviews"]
        path = Path(info["review_file"])
        answers = load(path)
        self.assertEqual(len(answers),2)
        answers[0]["source"] = "other.png"
        replace_json(path,answers)
        with self.assertRaisesRegex(ValueError,"不可改变"):
            self.flow.submit(1)

    def test_multiangle_peak_and_nonunique_rejection(self):
        src = np.random.default_rng(7).integers(0,256,size=(131,131),dtype=np.uint8)
        centre = np.array([65,65])
        wh = np.array([43,43])
        matrix = cv2.getRotationMatrix2D((65,65),-12,1)
        np.testing.assert_allclose(matrix[:,:2],_rotation(12))
        rotated = cv2.warpAffine(src,matrix,(131,131))
        hit, reason = _match(rotated,src,(centre,wh),wh,9,centre)
        self.assertIsNone(reason)
        self.assertEqual(hit[1],12)
        tile = np.tile(src[:15,:15],(9,9))
        hit, reason = _match(tile,tile,(centre,wh),wh,0,centre)
        self.assertIsNone(hit)
        self.assertIn(reason,["多个相近候选","峰值贴边"])
