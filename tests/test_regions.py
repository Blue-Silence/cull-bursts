import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image, ImageChops, ImageOps

from ai_culling.crops import get_burst_crops
from ai_culling.region_previews import get_region_previews
from ai_culling.regions import build_region_masks, get_region_frames, group_regions
from tests.test_crops import box, make_photo
from tools.get_region_previews import main


def area(name, rect, kind="general", frame=1):
    return dict(box(rect, frame, name), region_type=kind)


class MaskTests(unittest.TestCase):
    def test_overlapping_general_and_key_regions_count_once(self):
        regions = [
            area("key1", [1, 2, 6, 5], "key"),
            area("left", [0, 0, 7, 7]),
            area("right", [4, 0, 9, 7]),
            area("key2", [3, 3, 8, 6], "key"),
        ]
        result = build_region_masks(regions, (10, 10))
        self.assertEqual(result.bounds, (0, 0, 9, 7))
        self.assertEqual(result.general_mask.histogram()[255], 63)
        self.assertEqual(result.key_mask.histogram()[255], 24)
        self.assertEqual(result.key_outside_general_pixels, 0)
        self.assertTrue(result.has_general and result.has_key)
        self.assertEqual(len(result.regions), 4)

    def test_spillover_is_reported_and_included(self):
        regions = [area("main", [1, 2, 5, 6]), area("key", [4, 4, 10, 7], "key")]
        result = build_region_masks(regions, (9, 9))
        self.assertEqual(result.key_outside_general_pixels, 13)
        self.assertEqual(result.key_mask.histogram()[255], 15)
        self.assertEqual(result.general_mask.histogram()[255], 29)
        self.assertIsNone(ImageChops.subtract(result.key_mask, result.general_mask).getbbox())
        self.assertTrue(result.regions[1]["clipped"])

    def test_legacy_and_key_only_requests_preserve_missing_types(self):
        old = build_region_masks([box([2, 2, 8, 8])], (10, 10))
        self.assertTrue(old.has_general)
        self.assertFalse(old.has_key)
        self.assertIsNone(old.key_mask.getbbox())
        self.assertEqual(old.regions[0]["region_type"], "general")
        single = build_region_masks([area("detail", [2, 2, 8, 8], "key")], (10, 10))
        self.assertFalse(single.has_general)
        self.assertTrue(single.has_key)
        self.assertIsNone(single.key_outside_general_pixels)
        self.assertEqual(single.general_mask.tobytes(), single.key_mask.tobytes())
        self.assertIsNot(single.general_mask, single.key_mask)

    def test_padding_clips_to_frame_and_moves_only_local_coordinates(self):
        region = area("test", [2, 5, 6, 8])
        result = build_region_masks([region], (12, 9), padding=3)
        self.assertEqual(result.bounds, (0, 2, 9, 9))
        self.assertEqual(result.regions[0]["local_box"], (2, 3, 6, 6))
        self.assertEqual(result.regions[0]["source_box"], (2, 5, 6, 8))
        self.assertEqual(result.general_mask.getbbox(), (2, 3, 6, 6))
        self.assertEqual(result.general_mask.histogram()[255], 12)

    def test_invalid_type_duplicate_ids_and_bad_padding(self):
        bad = area("eye", [0, 0, 2, 2], "contour")
        with self.assertRaisesRegex(ValueError, "region_type"):
            list(group_regions([["a.jpg"]], 1, [bad]))
        with self.assertRaisesRegex(ValueError, "region_type"):
            build_region_masks([bad], (10, 10))
        good = area("a", [0, 0, 2, 2])
        for invalid in ([], [good, good], [{}], [None]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                build_region_masks(invalid, (10, 10))
        for padding in (True, -1, 1.5):
            with self.subTest(padding=padding), self.assertRaises(ValueError):
                build_region_masks([good], (10, 10), padding=padding)


class LocalFrameTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "照片"
        make_photo(self.root / "a.JPG")
        make_photo(self.root / "b.JPG", orientation=6)
        self.groups = [["a.JPG", "b.JPG", "untouched.JPG"]]
        (self.root / "burst_list.txt").write_text("\n".join(self.groups[0]), encoding="utf8")
        self.regions = [
            area("机身", [5, 5, 50, 90], frame=2),
            area("eye", [10, 10, 15, 20], "key", frame=2),
            area("机身", [5, 10, 25, 30]),
            area("tail", [45, 10, 60, 30]),
            area("eye", [8, 12, 19, 15], "key"),
        ]

    def test_local_pixels_have_context_and_need_no_encoding_or_output(self):
        before = list(self.base.rglob("*"))
        with patch.object(Image.Image, "save", side_effect=AssertionError):
            frames = list(get_region_frames(self.root, self.groups, 1, self.regions, padding=2))
        self.assertEqual([f.index for f in frames], [1, 2])
        self.assertEqual(frames[1].oriented_size, (60, 100))
        for frame in frames:
            with Image.open(self.root / frame.source) as original:
                ref = ImageOps.exif_transpose(original).crop(frame.masks.bounds)
                self.assertEqual(frame.pixels.tobytes(), ref.tobytes())
            self.assertEqual(frame.pixels.size, frame.masks.general_mask.size)
            self.assertEqual(frame.pixels.size, frame.masks.key_mask.size)
        self.assertEqual(frames[0].masks.general_mask.getpixel((30, 10)), 0)
        self.assertNotEqual(frames[0].pixels.getpixel((30, 10)), (0, 0, 0))
        self.assertEqual(before, list(self.base.rglob("*")))

    def test_optional_png_and_in_memory_geometry_match(self):
        frames = get_region_frames(self.root, self.groups, 1, self.regions)
        crops = get_burst_crops(self.root, self.groups, 1, self.regions)
        for frame, crop in zip(frames, crops, strict=True):
            self.assertEqual(frame.masks.bounds, crop.crop_box)
            self.assertEqual(frame.masks.regions, crop.regions)
            with Image.open(io.BytesIO(crop.png)) as image:
                self.assertEqual(frame.masks.general_mask.tobytes(), image.getchannel("A").tobytes())

    def test_annotation_uses_scaled_geometry_and_keeps_unicode_ids(self):
        with patch("ai_culling.regions._read_frame", side_effect=AssertionError):
            previews = list(get_region_previews(self.root, self.groups, 1, self.regions, max_side=40))
        self.assertEqual([p.preview_size for p, _ in previews], [(40, 24), (24, 40)])
        self.assertEqual(previews[1][1][0]["region_id"], "机身")
        self.assertEqual(previews[1][1][0]["label"], "G1")
        self.assertEqual(previews[1][1][1]["label"], "K1")
        self.assertEqual(previews[1][1][1]["preview_box"], (4, 4, 6, 8))

    def test_cli_index_and_overwrite_protection(self):
        path = self.base / "request.json"
        path.write_text(json.dumps({"burst_id": 1, "regions": self.regions}), encoding="utf-8-sig")
        output = self.base / "check.zip"
        args = [str(self.root), "--request", str(path), "--max-side", "80", "-o", str(output)]
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(args), 0)
            before = output.read_bytes()
            self.assertEqual(main(args), 1)
        self.assertEqual(before, output.read_bytes())
        with ZipFile(output) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(z.namelist(), ["0001_a.jpg", "0002_b.jpg", "manifest.json"])
            data = json.loads(z.read("manifest.json"))
            self.assertEqual(data["count"], 2)
            self.assertEqual(data["frames"][0]["regions"][2]["region_type"], "key")
            self.assertEqual(data["frames"][1]["oriented_size"], [60, 100])
            self.assertEqual(data["frames"][1]["preview_size"], [48, 80])
