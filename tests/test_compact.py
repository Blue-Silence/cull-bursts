import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from PIL import Image

from ai_culling.manifest import write_bursts
from ai_culling.regions import build_region_masks, read_region_request
from ai_culling.workflow import Workflow, initialize
from ai_culling.workflow_drafts import read_draft
from ai_culling.workflow_exports import load, replace_json
from ai_culling.workflow_keys import _corrections
from tests.reference_checks import submit_checked


class CompactTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        root = base / "原片"
        self.names = ["甲/同名.png", "乙/同名.png", "乙/另一张.png"]
        image = Image.fromarray(np.random.default_rng(6).integers(0, 255, (200,400), dtype=np.uint8))
        for name in self.names:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            image.save(root / name)
        listing = base / "list.txt"
        write_bursts(listing,[self.names])
        self.task = base / "task"
        self.output = base / "output"
        initialize(root, self.task, self.output, selection=False, source=listing, preview_side=200, min_subject_similarity=None)
        self.flow = Workflow(self.task)
        self.plan = self.flow.next()
        self.path = Path(self.plan["parts"][0]["request"])
        self.thumbs = Path(self.plan["work"]) / "thumbnails"
        self.large = {"general":{"body":{"box":[10,10,190,90]}}}
        self.flat = [96,35,126,35,126,65,96,65]
        self.hole = [102,44,108,44,108,48,102,48]

    def parse(self, draft):
        replace_json(self.path, draft)
        return read_draft(self.path,1,self.names,self.thumbs)

    def test_flat_holes_union_and_review_expand_to_pairs(self):
        p = {"polygon":self.flat,"holes":[self.hole]}
        full = {"polygon":[[96,35],[126,35],[126,65],[96,65]],
                "holes":[[[102,44],[108,44],[108,48],[102,48]]]}
        row = dict(source=self.names[1], frame_id=2, region_id="k",preview_size=[200,100])
        answer = dict(row,union=[p, {"circle":[106,47,2]}])
        draft = dict(burst_id=1,regions=[answer])
        replace_json(self.path, draft)
        normalized = read_region_request(self.path)
        self.assertEqual(normalized["regions"][0]["union"][0],full)
        additions, remaining = _corrections([row],[answer])
        self.assertFalse(remaining)
        self.assertEqual(additions[0]["union"][0],full)
        a = build_region_masks([answer],(400,200))
        b = build_region_masks(normalized["regions"],(400,200))
        self.assertEqual(a.bounds,b.bounds)
        self.assertEqual(a.general_mask.tobytes(),b.general_mask.tobytes())

    def test_direct_split_uses_source_and_segment_local_frame_id(self):
        a,b,c = self.names
        Path(self.plan["list"]).write_text(f"{a}\n\n{b}\n{c}\n",encoding="utf-8")
        first,second = self.flow.next()["parts"]
        replace_json(Path(first["request"]), {"frames":{a:self.large}})
        compact = {"frames":{c:self.large,b:dict(self.large, key={"pin":{"ellipse":[105,45,10,8,30]}},
                                                   exclude={"line":{"stroke":[20,20,180,30,7]}})}}
        replace_json(Path(second["request"]), compact)
        result = self.flow.submit(1,hold=True)
        folder = Path(result["prepared"])
        self.assertEqual(load(Path(second["request"])),compact)
        req = load(folder / "regions_0002.json")
        self.assertEqual(req["burst_id"],2)
        self.assertNotIn("frames",req)
        self.assertEqual([(r["source"],r["frame_id"]) for r in req["regions"]],[(b,1)]*3+[(c,2)])
        self.assertTrue(all(r["preview_size"]==[200,100] for r in req["regions"]))
        Workflow(self.task).publish(1)
        self.assertEqual(Workflow(self.task).finalize()["state"],"complete")

    def test_compact_sam_and_d_cache_equivalent_to_expanded_draft(self):
        frames = {s:{"general":{"body":{"sam31":{"box":[10,10,190,90],"padding":0}}},
                     "exclude":{"rotor":{"stroke":[18,16,123,17,3]}}} for s in self.names}
        frames[self.names[1]]["key"] = {"logo":{"polygon":self.flat,"holes":[self.hole]}}
        compact = {"frames":frames,"key_weights":{"logo":1},
                   "locate_keys":{"subject":"body","keys":["logo"],"reference_frame_id":2}}
        expanded = self.parse(compact)
        with patch("ai_culling.sam31.Sam31") as sam:
            sam.return_value.return_value = [Image.new("1",(360,160),1)]
            result = submit_checked(self.flow, 1, hold=True)
            self.assertEqual(sam.return_value.call_count,3)
        self.assertEqual(result["state"], "pending")
        self.assertEqual(result["reports"][0]["key_location"]["located"],2)
        replace_json(self.path,expanded)
        with patch("ai_culling.workflow_keys.locate_keys",side_effect=AssertionError("repeated D")), \
             patch.object(self.flow,"_segment",side_effect=AssertionError("repeated SAM")):
            result = self.flow.submit(1)
        bundle = read_region_request(Path(result["accepted"])/"regions_0001.zip")
        self.assertEqual(sum("mask" in r for r in bundle["regions"]),3)
        self.assertEqual(sum("holes" in r for r in bundle["regions"]),3)
        self.assertEqual(sum("stroke" in r for r in bundle["regions"]),3)

    def test_bad_identity_and_conflicting_fields_are_rejected(self):
        a,b,c = self.names
        frames = dict.fromkeys(self.names, self.large)
        for bad in ({"frames":frames,"regions":[]}, {"frames":frames,"burst_id":2},
                    {"frames":{a:self.large,b:self.large}},
                    {"frames":{**frames,"同名.png":self.large}},
                    {"frames":{**frames,c:{"keys":{}}}},
                    {"frames":{**frames,a:dict(self.large,key={"body":{"circle":[1,1,1]}})}},
                    {"frames":{**frames,a:{"general":{"body":{"box":[1,1,4,4],"source":b}}}}},
                    {"frames":{**frames,b:{"general":{"body":{"preview_size":[2,2]}}}}}):
            with self.subTest(draft=bad), self.assertRaises(ValueError):
                self.parse(bad)
        for repeated in ('{"frames":{"x":{},"x":{}}}', '{"frames":{"x":{"key":{"id":{},"id":{}}}}}'):
            self.path.write_text(repeated,encoding="utf-8")
            with self.assertRaisesRegex(ValueError,"重复"):
                self.flow.submit(1)
        self.assertFalse(self.output.exists())

    def test_malformed_flat_coordinates_do_not_reach_scoring(self):
        for coords in ([1,2,3,4], [1,2,3,4,5,6,7], [1,2,3,4,5,True], [1,2,[3,4],5,6,7]):
            with self.subTest(coords=coords), self.assertRaisesRegex(ValueError,"扁平"):
                self.parse({"frames":dict.fromkeys(self.names,{"general":{"t":{"polygon":coords}}})})
