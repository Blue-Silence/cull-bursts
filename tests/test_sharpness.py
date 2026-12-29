import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image, ImageOps

from ai_culling.sharpness import score_burst
from tests.test_regions import area
from tools.score_sharpness import main


def reference(gray, selected):
    """Small full-frame float64 oracle without OpenCV filtering or cropped windows."""
    def correlate(image, kernel):
        pad = [(n // 2, n // 2) for n in kernel.shape]
        padded = np.pad(image, pad, mode="symmetric")
        windows = np.lib.stride_tricks.sliding_window_view(padded, kernel.shape)
        return np.einsum("ijkl,kl->ij", windows, kernel)

    gray = gray.astype(float)
    lap = correlate(gray, np.array([[0, 1, 0], [1, -4, 1], [0, 1, 0]]))
    sobel = np.array([[-1, 0, 1], [-2, 0, 2], [-1, 0, 1]])
    box = np.ones((1, 11)) / 11
    energy = 0.0
    losses = []
    for kernel, blur in ((sobel, box), (sobel.T, box.T)):
        original = np.abs(correlate(gray, kernel)[selected])
        filtered = np.abs(correlate(correlate(gray, blur), kernel)[selected])
        energy += (original ** 2).mean()
        if original.sum():
            losses.append(np.maximum(original - filtered, 0).sum() / original.sum())
    return energy, lap[selected].var(), min(losses, default=None)


class SharpnessTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.groups = [["a.jpg", "b.jpg", "missing.jpg"]]
        self.pixels = np.random.default_rng(951).integers(0, 256, (64, 96, 3), dtype=np.uint8)
        self.save("a.jpg", self.pixels)
        self.save("b.jpg", self.pixels, orientation=6)

    def save(self, name, pixels, orientation=1):
        exif = Image.Exif()
        exif[274] = orientation
        Image.fromarray(pixels).save(self.root / name, quality=99, exif=exif)

    def score(self, regions):
        return score_burst(self.root, self.groups, 1, regions)["frames"]

    def check_reference(self, score, gray, mask):
        self.assertEqual(score["pixels"], int(mask.sum()))
        expected = reference(gray, mask)
        for name, value in zip(("tenengrad", "laplacian_variance", "reblur_sharpness"), expected):
            self.assertAlmostEqual(score[name], value, places=8)

    def test_masked_results_match_whole_photo_with_gaps_overlap_clipping_and_exif(self):
        regions = [
            area("cabin", [3, 15, 23, 28], frame=2),
            area("tail", [33, 61, 75, 72], frame=2),
            area("eye", [14, 17, 26, 24], "key", frame=2),
            area("eye2", [17, 19, 26, 25], "key", frame=2),
        ]
        result, = self.score(regions)
        with Image.open(self.root / "b.jpg") as image:
            gray = cv2.cvtColor(np.asarray(ImageOps.exif_transpose(image)), cv2.COLOR_RGB2GRAY)
        self.assertEqual(gray.shape, (96, 64))
        general = np.zeros_like(gray, dtype=bool)
        key = np.zeros_like(general)
        for reg, detail in zip(regions, result["region_scores"], strict=True):
            x0, y0, x1, y1 = reg["box"]
            mask = np.zeros_like(general)
            mask[y0:y1, x0:x1] = True
            self.check_reference(detail, gray, mask)
            if reg["region_type"] == "key":
                key |= mask
            else:
                general |= mask
        self.assertTrue(result["region_scores"][1]["clipped"])
        self.assertEqual(result["key_outside_general_pixels"], (key & ~general).sum())
        self.check_reference(result["general_sharpness"], gray, general | key)
        self.check_reference(result["key_sharpness"], gray, key)

    def test_unselected_gaps_and_duplicated_boxes_do_not_create_edges(self):
        self.save("a.jpg", np.full((64, 96), 170, dtype=np.uint8))
        result, = self.score([
            area("a", [4, 5, 31, 33]), area("b", [60, 9, 73, 28]),
            area("duplicate", [4, 5, 31, 33]),
        ])
        self.assertEqual(result["general_sharpness"], {
            "pixels": 27 * 28 + 13 * 19,
            "tenengrad": 0, "laplacian_variance": 0, "reblur_sharpness": None,
        })
        self.assertIsNone(result["key_sharpness"])
        json.dumps(result, allow_nan=False)

    def test_single_axis_edge_and_missing_general(self):
        image = np.zeros((64, 96), dtype=np.uint8)
        image[:, 48:] = 220
        self.save("a.jpg", image)
        result, = self.score([area("edge", [30, 7, 63, 45], "key")])
        self.assertIsNone(result["general_sharpness"])
        self.assertIsNone(result["key_outside_general_pixels"])
        self.assertAlmostEqual(result["key_sharpness"]["reblur_sharpness"], 9 / 11)

    def test_small_region_uses_neighbors_and_is_invariant_to_other_boxes(self):
        point = area("one", [42, 34, 43, 35])
        alone, = self.score([point])
        together, = self.score([point, area("extra", [0, 0, 96, 64])])
        self.assertEqual(alone["region_scores"][0], together["region_scores"][0])
        self.assertGreater(alone["general_sharpness"]["tenengrad"], 0)

    def test_increasing_blur_reduces_all_three_measures_on_fixed_texture(self):
        scores = []
        for sigma in (0, 0.6, 1.2, 2.0):
            image = cv2.GaussianBlur(self.pixels, (0, 0), sigma) if sigma else self.pixels
            self.save("a.jpg", image)
            result, = self.score([area("main", [7, 8, 91, 56])])
            scores.append(result["general_sharpness"])
        for name in ("tenengrad", "laplacian_variance", "reblur_sharpness"):
            values = [score[name] for score in scores]
            with self.subTest(metric=name, values=values):
                self.assertTrue(all(a > b for a, b in zip(values, values[1:])))

    def test_cli_stdout_custom_order_json_no_images_or_overwrite(self):
        listing = self.root / "manual.txt"
        listing.write_text("b.jpg\na.jpg\nmissing.jpg\n", encoding="utf8")
        request = self.root / "regions.json"
        request.write_text(json.dumps({"burst_id": 1, "regions": [
            area("眼", [20, 12, 45, 55], "key", frame=2),
            area("眼", [12, 28, 40, 46], "key"),
        ]}), encoding="utf-8-sig")
        args = [str(self.root), "--list", str(listing), "--request", str(request)]
        output = self.root / "scores" / "result.json"
        before = {p: p.read_bytes() for p in self.root.iterdir()}
        with redirect_stdout(io.StringIO()) as log, redirect_stderr(io.StringIO()), \
                patch.object(Image.Image, "save", side_effect=AssertionError):
            self.assertEqual(main(args), 0)
            result = json.loads(log.getvalue())
            self.assertEqual([f["source"] for f in result["frames"]], ["b.jpg", "a.jpg"])
            self.assertEqual({p: p.read_bytes() for p in self.root.iterdir()}, before)
            self.assertEqual(main([*args, "-o", str(output)]), 0)
            data = output.read_bytes()
            self.assertEqual(result, json.loads(data))
            self.assertEqual(main([*args, "-o", str(output)]), 1)
            self.assertEqual(output.read_bytes(), data)
            self.assertEqual(main([*args, "-o", str(self.root / "other.jpg")]), 1)
            self.assertFalse((self.root / "other.jpg").exists())

    def test_stale_request_or_late_failure_leaves_no_report(self):
        with self.assertRaises(ValueError):
            self.score([dict(area("a", [0, 0, 10, 10]), source="b.jpg")])
        listing = self.root / "burst_list.txt"
        listing.write_text("a.jpg\nmissing.jpg\n", encoding="utf8")
        request = self.root / "request.json"
        request.write_text(json.dumps({"burst_id": 1, "regions": [
            area("a", [0, 0, 30, 40], frame=i) for i in (1, 2)
        ]}), encoding="utf8")
        output = self.root / "result.json"
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main([str(self.root), "--request", str(request), "-o", str(output)]), 1)
        self.assertFalse(output.exists())
