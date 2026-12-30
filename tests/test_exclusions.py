"""Frame-level subtraction is shared by scoring, comparisons, checks and exports."""

import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import ExifTags, Image

from ai_culling.crops import get_burst_crops
from ai_culling.region_previews import get_region_previews
from ai_culling.regions import build_region_masks, read_region_request
from ai_culling.segmentation import plan_regions, write_masks
from ai_culling.sharpness import score_burst


def item(name, kind="general", **shape):
    return dict(frame_id=1, source="a.png", region_id=name, region_type=kind, **shape)


class ExclusionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.size = (120, 80)
        self.groups = [["a.png", "b.png"]]
        self.rgb = np.random.default_rng(17).integers(0, 256, (80, 120, 3), dtype=np.uint8)
        for name in self.groups[0]:
            Image.fromarray(self.rgb).save(self.root / name)
        self.body = item("body", box=[20, 10, 90, 70])
        self.eye = item("eye", "key", box=[70, 20, 100, 40])
        self.cut = item("movement", "exclude", box=[60, 0, 120, 30])

    def test_overlap_spill_clipping_and_order(self):
        regions = [self.cut, self.eye, self.body, item("overlap", box=[50, 5, 80, 20]),
                   item("other", "exclude", preview_size=[60, 40], box=[-5, 0, 15, 40])]
        g = np.zeros((80, 120), bool)
        g[10:70, 20:90] = g[5:20, 50:80] = True
        k = np.zeros_like(g)
        k[20:40, 70:100] = True
        for mask in (g, k):
            mask[:30, 60:] = mask[:, :30] = False
        for order in (regions, list(reversed(regions))):
            m = build_region_masks(order, self.size)
            self.assertEqual(m.bounds, (30, 5, 100, 70))
            self.assertEqual(m.key_outside_general_pixels, 100)
            np.testing.assert_array_equal(np.asarray(m.subject_mask()) > 0, g[5:70, 30:100])
            np.testing.assert_array_equal(np.asarray(m.key_mask) > 0, k[5:70, 30:100])
            np.testing.assert_array_equal(np.asarray(m.general_mask) > 0, (g | k)[5:70, 30:100])
        crop = next(get_burst_crops(self.root, self.groups, 1, regions))
        with Image.open(io.BytesIO(crop.png)) as im:
            a = np.asarray(im)
            np.testing.assert_array_equal(a[:, :, 3] > 0, (g | k)[5:70, 30:100])
            valid = a[:, :, 3] > 0
            self.assertFalse(a[~valid].any())
            np.testing.assert_array_equal(a[valid, :3], self.rgb[5:70, 30:100][valid])

    def test_subject_split_ignores_excluded_movement_and_spilling_key(self):
        blade = item("blade", box=[0, 0, 120, 26])
        rows = [self.body, blade, self.eye, dict(self.body, frame_id=2, source="b.png")]
        before = score_burst(self.root, self.groups, 1, rows)
        self.assertEqual(before["subject_split"]["count"], 2)
        cut = item("rotor", "exclude", box=blade["box"])
        rows.extend([cut, dict(cut, frame_id=2, source="b.png")])
        after = score_burst(self.root, self.groups, 1, rows)
        self.assertEqual(after["subject_split"]["count"], 1)
        self.assertAlmostEqual(after["frames"][1]["subject_match"]["score"], 1)
        self.assertEqual(after["frames"][0]["key_outside_general_pixels"], 140)

    def test_union_and_local_holes_in_exclusion(self):
        cut = item("rotors", "exclude", union=[
            {"polygon": [[0, 0], [110, 0], [110, 30], [0, 30]],
             "holes": [[[32, 14], [48, 14], [48, 25], [32, 25]]]},
            {"box": [40, 10, 50, 20]},
        ])
        m = build_region_masks([self.body, cut], self.size)
        self.assertEqual(m.bounds, (20, 14, 90, 70))
        self.assertEqual(m.general_mask.getpixel((14, 1)), 255)
        self.assertEqual(m.general_mask.getpixel((21, 1)), 0)
        self.assertEqual(m.general_mask.getpixel((32, 16)), 0)
        self.assertEqual(m.general_mask.getpixel((32, 17)), 255)

    def test_all_keys_missing_preserves_weights_across_reranking_and_exif(self):
        cut = dict(self.cut, box=[70, 20, 100, 40])
        records = [self.body, self.eye, cut, item("label", "key", box=[32, 26, 42, 44])]
        rows = [dict(r, frame_id=i, source=name) for i, name in enumerate(self.groups[0], 1)
                for r in records]
        weights = {"eye": 3, "label": 1}
        report = score_burst(self.root, self.groups, 1, rows, key_weights=weights)
        self.assertEqual(report["key_weights"], {"eye": 0.75, "label": 0.25})
        for f in report["frames"]:
            self.assertEqual(f["empty_regions"], [{"region_id": "eye", "region_type": "key"}])
            self.assertEqual(f["key_sharpness"]["pixels"], 180)
            self.assertIsNone(f["weighted_key_score"])
            self.assertIsNone(f["ranks"]["weighted_key_score"])
        for preview, records in get_region_previews(self.root, self.groups, 1, rows, scores=report):
            self.assertEqual([r["region_id"] for r in records], ["body", "label"])
            with Image.open(io.BytesIO(preview.data)) as photo:
                raw = photo.getexif().get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.UserComment]
                exif = json.loads(raw[8:])
                self.assertEqual(exif["exclusion_ids"], ["movement"])
                self.assertEqual(exif["empty_regions"], report["frames"][0]["empty_regions"])
                self.assertIsNone(exif["weighted_key_score"])

    def test_missing_key_only_on_one_frame_and_no_spurious_zero(self):
        regions = [self.body, self.eye, dict(self.cut, box=[70, 0, 120, 60])]
        regions += [dict(r, frame_id=2, source="b.png") for r in [self.body, self.eye]]
        a, b = score_burst(self.root, self.groups, 1, regions)["frames"]
        self.assertIsNone(a["key_sharpness"])
        self.assertIsNone(a["weighted_key_score"])
        self.assertEqual(b["weighted_key_score"], 100)
        self.assertEqual(b["ranks"]["weighted_key_score"], {"rank": 1, "count": 1})

    def test_invalid_or_fully_removed_selection(self):
        prompt = item("body", sam31={"box": [20, 10, 90, 70]})
        lone_cut = dict(self.cut, frame_id=2, source="b.png")
        with self.assertRaisesRegex(ValueError, "只有 exclude"):
            plan_regions(self.root, self.groups, 1, [prompt, lone_cut])
        prompt["sam31"]["track_to"] = 2
        jobs, direct = plan_regions(self.root, self.groups, 1, [prompt, lone_cut])
        self.assertEqual((len(jobs), direct), (1, [lone_cut]))
        for rows in [[self.cut], [self.body, dict(self.cut, box=[0, 0, 120, 80])],
                     [self.body, dict(self.cut, sam31={"box": [0, 0, 120, 20]})]]:
            with self.assertRaisesRegex(ValueError, "exclude"):
                score_burst(self.root, self.groups, 1, rows)

    def test_sam_zip_keeps_whole_mask_and_applies_exclusion_last(self):
        body = item("airframe", sam31={"text": " helicopter ", "box": [20, 10, 90, 70],
                                      "padding": 0, "dilate_px": 2, "fill_hole_area": 50})
        jobs, direct = plan_regions(self.root, self.groups, 1, [body, self.eye, self.cut])
        self.assertEqual(jobs[0].prompt["text_str"], "helicopter")
        self.assertEqual(jobs[0].crop_box, (20, 10, 90, 70))
        mask = Image.new("1", (70, 60), 1)
        mask.putpixel((50, 15), 0)
        bundle = self.root / "masks.zip"
        write_masks(bundle, self.root, 1, jobs, direct, lambda *_: [mask])
        req = read_region_request(bundle)
        sam = next(r["mask"] for r in req["regions"] if "mask" in r)
        with Image.open(io.BytesIO(sam.png)) as image:
            self.assertTrue(image.getpixel((50, 15)))
        score = score_burst(self.root, self.groups, **req)["frames"][0]
        self.assertEqual(score["key_sharpness"]["pixels"], 300)
        self.assertEqual(score["general_sharpness"]["pixels"], 3700)
        self.assertEqual({r["region_id"]: r["pixels"] for r in score["region_scores"]},
                         {"airframe": 3600, "eye": 300})
        # No synthetic step edge from zeroing excluded original pixels.
        expected = [item("body", union=[{"box": [20, 10, 60, 30]}, {"box": [20, 30, 90, 70]}]),
                    dict(self.eye, box=[70, 30, 100, 40])]
        base = score_burst(self.root, self.groups, 1, expected)["frames"][0]
        self.assertEqual(base["general_sharpness"], score["general_sharpness"])
        self.assertEqual(base["key_sharpness"], score["key_sharpness"])
