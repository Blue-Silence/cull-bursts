import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image, ImageDraw

from ai_culling.region_previews import get_region_previews, write_region_preview_zip
from ai_culling.sharpness import score_burst
from tools.get_region_previews import main as render
from tools.score_sharpness import main as score


class ScorePreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "photos"
        self.root.mkdir()
        self.groups = [["甲.jpg", "b.jpg", "c.jpg", "unrequested.jpg"]]
        (self.root / "burst_list.txt").write_text("\n".join(self.groups[0]), encoding="utf8")
        photo = Image.new("RGB", (900, 600), (61, 121, 131))
        draw = ImageDraw.Draw(photo)
        draw.line((445, 200, 445, 400), width=6, fill="white")
        photo.save(self.root / "甲.jpg")
        photo.save(self.root / "b.jpg")
        exif = Image.Exif()
        exif[274] = 6
        Image.new("RGB", (600, 900), (61, 121, 131)).save(self.root / "c.jpg", exif=exif)
        self.regions = [
            {"frame_id": n, "region_id": "body", "box": [270, 180, 630, 420]}
            for n in (3, 1, 2)
        ] + [
            {"frame_id": n, "region_id": "编号", "region_type": "key",
             "polygon": [[410, 275], [480, 275], [480, 325], [410, 325]],
             "holes": [[[415, 280], [420, 280], [420, 310], [415, 310]]]}
            for n in (1, 3)
        ]
        self.request = self.base / "request.json"
        self.request.write_text(json.dumps({"burst_id": 1, "regions": self.regions}))
        self.out = self.base / "preview.zip"
        self.args = [str(self.root), "--request", str(self.request)]

    def run_cli(self, main, *args):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = main([*self.args, *map(str, args)])
        return code, out.getvalue(), err.getvalue()

    def test_score_once_keep_json_unchanged_and_rank_only_matching_regions(self):
        with patch("tools.score_sharpness.score_burst", wraps=score_burst) as scoring:
            code, data, err = self.run_cli(score, "--previews", self.out, "--max-side", "750")
            scoring.assert_called_once()
        self.assertEqual(code, 0, err)
        expected = score_burst(self.root, self.groups, 1, self.regions)
        self.assertEqual(json.loads(data), expected)
        with ZipFile(self.out) as z:
            self.assertIsNone(z.testzip())
            meta = json.loads(z.read("manifest.json"))
            self.assertEqual((meta["metric"], meta["count"], meta["burst_size"]), ("tenengrad", 3, 4))
            frames = meta["frames"]
            for i, frame in enumerate(frames):
                self.assertEqual(frame["source"], self.groups[0][i])
                self.assertEqual(frame["preview_size"], [750, 500])
                self.assertEqual(frame["general_sharpness"], expected["frames"][i]["general_sharpness"])
                with Image.open(io.BytesIO(z.read(frame["preview"]))) as image:
                    self.assertEqual(image.size, (750, 500))
                    self.assertFalse(image.getexif())
                    self.assertTrue(all(abs(c - ref) < 4 for c, ref in
                                        zip(image.getpixel((707, 451)), (61, 121, 131))))
                boxes = [r["label_box"] for r in frame["regions"]]
                for l, t, r, b in boxes:
                    self.assertTrue(0 <= l < r <= 750 and 0 <= t < b <= 500)
                for a, b in combinations(boxes, 2):
                    self.assertTrue(a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])
            self.assertIsNone(frames[1]["key_sharpness"])
            self.assertEqual(frames[2]["orientation"], 6)
            body = [f["regions"][0]["score"] for f in frames]
            self.assertEqual([s["rank"] for s in body], [1, 1, 3])
            self.assertEqual([s["count"] for s in body], [3] * 3)
            self.assertEqual(frames[2]["regions"][1]["score"], {"rank": 2, "count": 2, "tenengrad": 0})
            self.assertEqual(len(frames[0]["regions"][1]["preview_contours"]), 2)

    def test_optional_paths_saved_results_and_overwrite_protection(self):
        report = self.base / "scores.json"
        self.assertEqual(self.run_cli(score, "--previews", "-o", report)[0], 0)
        generated = self.base / "scores.previews.zip"
        self.assertTrue(generated.exists())
        with patch("ai_culling.regions._read_frame", side_effect=AssertionError):
            self.assertEqual(self.run_cli(render, "--scores", report, "-o", self.out)[0], 0)
        with ZipFile(generated) as a, ZipFile(self.out) as b:
            for name in a.namelist():
                self.assertEqual(a.read(name), b.read(name))
        with patch("tools.score_sharpness.score_burst", side_effect=AssertionError):
            for invalid in (self.out, self.base / "photo.jpg"):
                self.assertEqual(self.run_cli(score, "--previews", invalid)[0], 1)
        self.assertEqual(self.run_cli(score, "--previews")[0], 0)
        self.assertTrue((self.base / "photos_score_previews" / "burst_0001.zip").exists())

    def test_no_stale_or_incomplete_previews(self):
        result = score_burst(self.root, self.groups, 1, self.regions)
        for key, value in [("pixels", 5), ("source_box", [0, 0, 900, 600]),
                           ("region_id", "changed"), ("region_type", "key")]:
            bad = deepcopy(result)
            bad["frames"][-1]["region_scores"][0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                write_region_preview_zip(self.out, self.root, self.groups, 1, self.regions, scores=bad)
            self.assertFalse(self.out.exists())
        bad = self.base / "wrong.json"
        for wrong in ({}, dict(result, burst_id=2), dict(result, frames=result["frames"][1:])):
            bad.write_text(json.dumps(wrong))
            self.assertEqual(self.run_cli(render, "--scores", bad, "-o", self.out)[0], 1)
            self.assertFalse(self.out.exists())

    def test_one_frame_uses_id_not_order_without_mutating_scores(self):
        regions = [r for r in self.regions if r["frame_id"] == 1]
        scores = score_burst(self.root, self.groups, 1, regions)
        original = deepcopy(scores)
        _, records = next(get_region_previews(self.root, self.groups, 1, regions[::-1], scores=scores))
        self.assertEqual(scores, original)
        for card, raw in zip(records, original["frames"][0]["region_scores"][::-1], strict=True):
            self.assertEqual(card["score"]["tenengrad"], raw["tenengrad"])
            self.assertEqual(card["score"]["count"], 1)
            self.assertEqual(card["region_id"], raw["region_id"])
