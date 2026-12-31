"""Exercise local alignment with deterministic synthetic marks and workflow drafts."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

from ai_culling.key_alignment import align_keys, inherited_drift
from ai_culling.manifest import write_bursts
from ai_culling.workflow import Workflow, initialize
from tools.align_keys import main


class KeyAlignmentTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "photos"
        self.root.mkdir()
        self.task = self.base / "run"
        self.output = self.base / "review"
        rng = np.random.default_rng(832)
        self.marks = [(60, 80), (185, 60), (315, 105), (475, 160)]
        patterns = [rng.integers(0, 255, (32, 32), dtype=np.uint8) for _ in self.marks]
        names = ["anchor.png", "left.png", "right.png"]
        for name, shift in zip(names, (0, 17, 23)):
            pixels = np.full((320, 640), 111, np.uint8)
            for i, ((x, y), pattern) in enumerate(zip(self.marks, patterns)):
                if i == 3:
                    x += shift
                pixels[y:y+32, x:x+32] = pattern
            Image.fromarray(pixels).save(self.root / name)
        source = self.base / "list.txt"
        write_bursts(source, [names[:1], names[1:]], batch_id="261231-018")
        initialize(self.root, self.task, self.output, selection=False, source=source, min_subject_similarity=None)
        self.flow = Workflow(self.task)
        self.old = self.draft(self.flow.next())
        self.flow.submit(1)
        self.new = self.draft(self.flow.next())
        self.reference = json.loads(self.old.read_bytes())
        self.request = json.loads(self.new.read_bytes())

    def draft(self, plan):
        part = plan["parts"][0]
        draft = {"burst_id": part["burst_id"], "regions": [], "key_weights": {}}
        for frame in part["frames"]:
            fields = {k: frame[k] for k in ("source", "frame_id", "preview_size")}
            draft["regions"].append(dict(fields, region_type="general", region_id="body",
                                         box=[10, 10, 620, 300]))
            for key, (x, y) in zip(("cockpit", "door", "badge", "tail"), self.marks):
                draft["key_weights"][key] = 1
                shape = {"box": [x, y, x + 32, y + 32]}
                if key == "tail":
                    shape = {"polygon": [[x, y], [x+31, y], [x+31, y+31], [x, y+31]],
                             "holes": [[[x+5, y+5], [x+8, y+5], [x+6, y+9]]]}
                draft["regions"].append(dict(fields, region_type="key", region_id=key, **shape))
            draft["regions"].append(dict(fields, region_type="exclude", region_id="rotor",
                                         box=[25, 20, 430, 39]))
        request = Path(part["request"])
        request.write_text(json.dumps(draft), encoding="utf-8")
        return request

    def align(self, keys):
        return align_keys(self.request, self.new.parent / "thumbnails",
                          self.reference, self.old.parent / "thumbnails", 1, keys)

    def test_drift_prompts_independent_annotation_before_scoring(self):
        with self.assertRaisesRegex(ValueError, "偏移：tail") as error:
            self.flow.submit(2)
        self.assertIn("逐张打开本段缩略图", str(error.exception))
        self.assertNotIn("align_keys", str(error.exception))
        self.assertNotIn(str(self.old.parent), str(error.exception))
        self.assertEqual(len(self.flow.done), 1)
        self.assertFalse(self.flow.pending.exists())
        self.assertEqual(json.loads(self.new.read_bytes()), self.request)
        # Independent annotations of the two visible marks in this fixture.
        revised = deepcopy(self.request)
        for item in revised["regions"]:
            if item["region_id"] == "tail":
                item.pop("polygon")
                item.pop("holes")
                item["box"] = {1: [492, 160, 524, 192], 2: [498, 160, 530, 192]}[item["frame_id"]]
        self.new.write_text(json.dumps(revised), encoding="utf-8")
        self.flow.submit(2)
        self.assertEqual(self.flow.finalize()["state"], "complete")

    def test_offline_alignment_does_not_edit_workflow_input(self):
        revised = self.new.parent / "aligned.json"
        args = [str(self.new), "--frame", "1", "--reference", str(self.old), "--keys", "tail"]
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(args), 0)
            self.assertFalse(revised.exists())
            self.assertEqual(main([*args, "-o", str(revised)]), 0)
            self.assertEqual(main([*args, "-o", str(revised)]), 1)
        result = json.loads(revised.read_bytes())
        self.assertEqual(json.loads(self.new.read_bytes()), self.request)
        self.assertEqual(result["key_weights"], self.request["key_weights"])
        for new, old in zip(result["regions"], self.request["regions"]):
            if new["region_id"] == "tail":
                delta = 17 if new["frame_id"] == 1 else 23
                self.assertEqual(new["polygon"][0], [475 + delta, 160])
                self.assertEqual(new["holes"][0][0], [480 + delta, 165])
            else:
                self.assertEqual(new, old)
        self.assertEqual(len(self.flow.done), 1)

    def test_confirm_unchanged_and_ignore_unrelated_layout(self):
        changed = deepcopy(self.request)
        changed["regions"][1]["box"] = [24, 127, 60, 165]
        self.assertFalse(inherited_drift(self.reference, self.old.parent / "thumbnails",
                                         changed, self.new.parent / "thumbnails"))
        self.flow.submit(2, confirm_keys=True)
        self.assertEqual(len(self.flow.done), 2)

    def test_ambiguous_or_missing_patch_is_not_moved(self):
        folder = self.new.parent / "thumbnails"
        for path in folder.glob("*.jpg"):
            with Image.open(path) as im:
                im.load()
                if path.name.startswith("0001"):
                    im.paste(im.crop((492, 160, 524, 192)), (456, 160))
                else:
                    im.paste((111, 111, 111), (400, 100, 600, 250))
                im.save(path, quality=98)
        draft, report = self.align(["tail"])
        self.assertEqual(draft, self.request)
        self.assertEqual(len(report["review"]), 2)
        self.assertFalse(report["adjusted"])

    def test_scale_change_and_local_motion_keep_frame_specific_shape(self):
        folder = self.new.parent / "thumbnails"
        # Simulate a zoom change. The body transform predicts a smaller mark,
        # but its actual center is 18 px further right and 4 px higher.
        with Image.open(next((self.old.parent / "thumbnails").glob("*.jpg"))) as anchor:
            stamp = anchor.crop((475, 160, 507, 192)).resize((28, 28))
        for path in folder.glob("*.jpg"):
            image = Image.new("RGB", (640, 320), (111, 111, 111))
            image.paste(stamp, (428, 138))
            image.save(path, quality=98)
        for item in self.request["regions"]:
            if item["region_id"] == "tail":
                item["polygon"] = [[410, 142], [437, 142], [437, 169], [410, 169]]
                item.pop("holes")
        draft, report = self.align(["tail"])
        self.assertEqual(len(report["adjusted"]), 2)
        self.assertEqual(draft["regions"][4]["polygon"],
                         [[428, 138], [455, 138], [455, 165], [428, 165]])

    def test_box_from_verified_frame_without_cascading_or_moving_sam(self):
        for item in self.request["regions"]:
            if item["region_type"] == "general":
                item["sam31"] = {"box": item.pop("box")}
            if item["region_id"] == "badge" and item["frame_id"] == 2:
                item["box"] = [329, 105, 361, 137]
        folder = self.new.parent / "thumbnails"
        draft, report = align_keys(self.request, folder, self.request, folder, 1, ["badge"])
        self.assertEqual(report["adjusted"][0]["dx"], -14)
        self.assertEqual(draft["regions"][9]["box"], [315, 105, 347, 137])
        self.assertEqual(draft["regions"][6], self.request["regions"][6])
        self.assertEqual(draft["regions"][:6], self.request["regions"][:6])
