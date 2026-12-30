import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from ai_culling.manifest import read_bursts, write_bursts
from ai_culling.regions import RegionFrame, build_region_masks
from ai_culling.sharpness import score_burst
from ai_culling.subjects import split_subjects, subject_similarity, subject_view
from tools.score_sharpness import main


def view(photo, *regions):
    masks = build_region_masks(list(regions), photo.size, padding=6)
    return subject_view(RegionFrame(1, "test.jpg", photo.size, 1, photo.size,
                                    photo.crop(masks.bounds), masks))


class SubjectTests(unittest.TestCase):
    def test_ignore_background_holes_gaps_and_key_spill(self):
        photo = Image.fromarray(np.random.default_rng(42).integers(0, 255, (100, 200, 3), np.uint8))
        body = {"region_id": "body", "union": [
            {"polygon": [[10, 10], [40, 10], [40, 60], [10, 60]],
             "holes": [[[15, 15], [20, 15], [20, 30], [15, 30]]]},
            {"box": [60, 25, 90, 35]}]}
        tail = {"region_id": "tail", "box": [90, 20, 110, 45]}
        key = {"region_id": "spill", "region_type": "key", "box": [125, 5, 160, 45]}
        changed = photo.copy()
        for box in [(15, 15, 21, 31), (42, 15, 58, 48), (90, 45, 115, 53), (115, 5, 175, 55)]:
            changed.paste("white", box)
        a, b = view(photo, body, tail), view(changed, key, tail, body)
        np.testing.assert_array_equal(a.mask, b.mask)
        np.testing.assert_array_equal(a.gray, b.gray)
        self.assertGreater(subject_similarity(a, b)["score"], .9999)
        self.assertIsNone(view(photo, key))

    def test_uniform_scale_and_translation_preserve_shape_but_stretch_does_not(self):
        photo = Image.new("RGB", (320, 240), "gray")
        def rectangle(box):
            return view(photo, {"region_id": "body", "box": box})
        a = rectangle([10, 15, 110, 65])
        b = rectangle([80, 72, 280, 172])
        rotated = rectangle([90, 50, 140, 150])
        self.assertGreater(subject_similarity(a, b)["score"], .999)
        self.assertLess(subject_similarity(a, rotated)["shape"], .4)

    def test_all_prior_frames_strict_threshold_and_reset(self):
        rows = [{"frame_id": n} for n in (3, 4, 6, 7, 8)]
        def compare(a, b):
            return {"score": .8 if (a, b) == (4, 7) else .95}
        with patch("ai_culling.subjects.subject_similarity", side_effect=compare):
            result = split_subjects(rows, [3, 4, 6, 7, 8], .8)
        self.assertEqual(result["count"], 2)
        self.assertEqual([r["subject_group"] for r in rows], [1, 1, 1, 2, 2])
        self.assertEqual(rows[3]["subject_match"]["reference_frame_id"], 4)
        self.assertEqual(rows[-1]["subject_match"]["reference_frame_id"], 7)

    def test_missing_general_is_explicit_and_does_not_infer_from_key(self):
        rows = [{"frame_id": 8}, {"frame_id": 9}]
        result = split_subjects(rows, [object(), None], .8)
        self.assertEqual(result["missing_general"], [9])
        self.assertNotIn("subject_group", rows[0])

    def test_split_only_list_and_scores_with_original_ids_and_group_local_weights(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            names = ["a.jpg", "b.jpg", "c.jpg", "d.jpg"]
            groups = [["before.jpg"], ["head.jpg", *names, "tail.jpg"], ["after.jpg"]]
            write_bursts(root / "burst_list.txt", groups)
            regions = []
            for i, name in enumerate(names, 2):
                photo = Image.new("RGB", (240, 200), "black")
                box = (60, 30, 108, 170) if i < 4 else (35, 60, 200, 108)
                ImageDraw.Draw(photo).rectangle(box, fill="white" if i < 4 else "gray")
                if i % 2:
                    photo = photo.filter(ImageFilter.GaussianBlur(1.5))
                photo.save(root / name, quality=98)
                for kind in ("general", "key"):
                    regions.append({"frame_id": i, "region_id": kind, "region_type": kind,
                                    "box": [20, 20, 220, 180]})
            req = {"burst_id": 2, "regions": regions, "key_weights": {"key": 1}}
            path = root / "regions.json"
            path.write_text(json.dumps(req))
            dest = root / "new.txt"
            args = [str(root), "--request", str(path), "--refined-list", str(dest)]
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
                self.assertEqual(main(args), 0)
                data = json.loads(out.getvalue())
                self.assertEqual(main(args), 1)
            self.assertEqual(read_bursts(root / "burst_list.txt"), groups)
            self.assertEqual(read_bursts(dest), [groups[0], groups[1][:3], groups[1][3:], groups[2]])
            self.assertEqual([g["frame_ids"] for g in data["subject_groups"]], [[2, 3], [4, 5]])
            self.assertLess(data["frames"][2]["subject_match"]["content"], .8)
            self.assertGreater(data["frames"][2]["subject_match"]["shape"], .99)
            self.assertEqual(data["key_maxima"], {})
            with patch("ai_culling.sharpness.subject_view", side_effect=AssertionError):
                baseline = score_burst(root, groups, **req, min_subject_similarity=None)
            for row, original in zip(data["frames"], baseline["frames"], strict=True):
                for key in ("general_sharpness", "key_sharpness", "region_scores"):
                    self.assertEqual(row[key], original[key])
                for rank in row["ranks"].values():
                    self.assertEqual(rank["count"], 2)
                if row["frame_id"] in (2, 4):
                    self.assertAlmostEqual(row["weighted_key_score"], 100)
            for v in (-.01, 1.01, float("nan")):
                with self.assertRaises(ValueError):
                    score_burst(root, groups, **req, min_subject_similarity=v)
