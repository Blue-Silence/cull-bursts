import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from PIL import Image, ImageOps

from ai_culling.crops import get_burst_crops, write_crop_zip
from ai_culling.manifest import read_bursts
from ai_culling.previews import get_burst_previews
from tools.get_burst_crops import main


def make_photo(path: Path, orientation=1):
    """Asymmetric pixel pattern for catching swaps, offsets, and scaling."""
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", (100, 60))
    im.putdata([(2 * x, 4 * y, (x + 3 * y) % 256) for y in range(60) for x in range(100)])
    exif = Image.Exif()
    exif[274] = orientation
    exif[315] = "test author"
    im.save(path, quality=95, exif=exif)


def box(rect, frame=1, label="眼睛"):
    return {"frame_id": frame, "region_id": label, "box": rect}


class CropTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "实拍 1"
        self.first = self.root / "子目录" / "鸟 1.JPG"
        self.second = self.root / "鸟 1.JPG"
        make_photo(self.first)
        make_photo(self.second, orientation=6)
        self.source = self.root / "burst_list.txt"
        self.source.write_text("子目录/鸟 1.JPG\n鸟 1.JPG\n\nmissing.jpg\n", encoding="utf-8")
        self.groups = read_bursts(self.source)
        self.out = self.base / "crops.zip"
        self.request = self.base / "request.json"

    def run_cli(self, data, *args):
        self.request.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8-sig")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main([str(self.root), "--request", str(self.request), *map(str, args)])
        return code, err.getvalue()

    def test_union_preserves_exact_pixels_and_clears_hidden_rgb(self):
        boxes = [(5, 10, 25, 40), (20, 24, 45, 35), (51, 3, 63, 18)]
        regions = [box(list(coords), label=str(n)) for n, coords in enumerate(boxes)]
        [result] = get_burst_crops(self.root, self.groups, 1, regions)
        self.assertEqual(result.crop_box, (5, 3, 63, 40))
        with Image.open(self.first) as source, Image.open(io.BytesIO(result.png)) as crop:
            self.assertEqual((crop.format, crop.mode, crop.size), ("PNG", "RGBA", (58, 37)))
            self.assertFalse(crop.getexif())
            for y in range(3, 40):
                for x in range(5, 63):
                    inside = any(l <= x < r and t <= y < b for l, t, r, b in boxes)
                    expected = (*source.getpixel((x, y)), 255) if inside else (0, 0, 0, 0)
                    self.assertEqual(crop.getpixel((x - 5, y - 3)), expected)
        self.assertEqual(result.regions[2]["local_box"], (46, 0, 58, 15))
        self.assertEqual(result.regions[1]["source_box"], boxes[1])

    def test_fractional_preview_edges_round_outwards(self):
        [preview] = get_burst_previews(self.root, self.groups, 1, max_side=33, count=1)
        self.assertEqual(preview.preview_size, (33, 20))
        region = dict(box([2, 1, 23, 18]), preview_size=list(preview.preview_size))
        [result] = get_burst_crops(self.root, self.groups, 1, [region])
        self.assertEqual(result.crop_box, (6, 3, 70, 54))
        self.assertEqual(result.regions[0]["input"]["preview_size"], [33, 20])
        self.assertFalse(result.regions[0]["clipped"])

    def test_exif_rotation_and_mirroring_match_upright_original(self):
        for orientation in range(1, 9):
            with self.subTest(orientation=orientation):
                make_photo(self.first, orientation=orientation)
                with Image.open(self.first) as src:
                    ref = ImageOps.exif_transpose(src)
                width, height = ref.size
                region = dict(box([1, 2, 8, 9]), preview_size=[width // 5, height // 5])
                [result] = get_burst_crops(self.root, self.groups, 1, [region])
                self.assertEqual(result.original_size, (100, 60))
                self.assertEqual(result.oriented_size, ref.size)
                self.assertEqual(result.orientation, orientation)
                self.assertEqual(result.crop_box, (5, 10, 40, 45))
                with Image.open(io.BytesIO(result.png)) as crop:
                    expected = ref.crop((5, 10, 40, 45)).convert("RGBA")
                    self.assertEqual(crop.tobytes(), expected.tobytes())

    def test_normalized_center_exact_size_and_tie_break(self):
        region = {"frame_id": 1, "region_id": "a", "center": [0.29, 0.5], "size": [9, 8]}
        [crop] = get_burst_crops(self.root, self.groups, 1, [region])
        self.assertEqual(crop.crop_box, (25, 26, 34, 34))
        self.assertEqual(crop.metadata()["crop_size"], (9, 8))

    def test_edge_clipping_and_one_pixel_box(self):
        regions = [
            {"frame_id": 1, "region_id": "a", "center": [0, 0], "size": [10, 8]},
            box([99, 59, 122, 98]),
        ]
        [result] = get_burst_crops(self.root, self.groups, 1, regions)
        self.assertEqual(result.crop_box, (0, 0, 100, 60))
        self.assertEqual(result.regions[0]["source_box"], (0, 0, 5, 4))
        self.assertEqual(result.regions[1]["source_box"], (99, 59, 100, 60))
        self.assertTrue(all(row["clipped"] for row in result.regions))
        with Image.open(io.BytesIO(result.png)) as crop:
            self.assertEqual(crop.getchannel("A").histogram()[255], 21)

    def test_last_pixel_and_wrong_preview_orientation(self):
        region = {"frame_id": 1, "region_id": "a", "center": [1, 1], "size": [1, 1]}
        [crop] = get_burst_crops(self.root, self.groups, 1, [region])
        self.assertEqual(crop.crop_box, (99, 59, 100, 60))
        wrong = dict(box([2, 1, 23, 18]), preview_size=[60, 100])
        with self.assertRaisesRegex(ValueError, "比例不符"):
            list(get_burst_crops(self.root, self.groups, 1, [wrong]))

    def test_same_id_across_frames_and_reordered_request(self):
        regions = [box([10, 20, 40, 50], 2), box([0, 0, 5, 5], 1)]
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(write_crop_zip(self.out, self.root, self.groups, 1, regions), 2)
        with ZipFile(self.out) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(z.namelist(), ["0001_鸟 1.png", "0002_鸟 1.png", "manifest.json"])
            meta = json.loads(z.read("manifest.json"))
            self.assertEqual((meta["burst_id"], meta["count"]), (1, 2))
            self.assertEqual([f["source"] for f in meta["frames"]], self.groups[0])
            for n, row in enumerate(meta["frames"], 1):
                self.assertEqual(row["index"], n)
                self.assertEqual(row["regions"][0]["region_id"], "眼睛")
                with Image.open(io.BytesIO(z.read(row["crop"]))) as image:
                    self.assertEqual(list(image.size), row["crop_size"])
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_custom_list_selects_only_requested_frame(self):
        custom = self.base / "手改.txt"
        custom.write_text("skip.jpg\n\nmissing.jpg\n鸟 1.JPG\n", encoding="utf-8")
        region = dict(box([1, 1, 2, 2], 2), source="鸟 1.JPG")
        code, err = self.run_cli({"burst_id": 2, "regions": [region]}, "--list", custom)
        self.assertEqual((code, err), (0, ""))
        output = self.base / "实拍 1_crops" / "burst_0002.zip"
        with ZipFile(output) as z:
            self.assertEqual(z.namelist(), ["0002_鸟 1.png", "manifest.json"])

    def test_changed_source_rejected(self):
        region = dict(box([1, 1, 10, 20]), source="wrong.JPG")
        code, err = self.run_cli({"burst_id": 1, "regions": [region]}, "-o", self.out)
        self.assertEqual(code, 1)
        self.assertIn("source", err)
        self.assertFalse(self.out.exists())

    def test_invalid_boxes_types_and_ids(self):
        valid = box([0, 0, 1, 1])
        for regions in (
            [], None, [None], [valid, valid], [dict(valid, frame_id=0)],
            [dict(valid, frame_id=True)], [dict(valid, region_id="")],
            [dict(valid, polygon=[])], [dict(valid, preview_size=[1, 0])],
            [dict(valid, center=[0.5, 0.5])], [box([0, 0, 0, 5])], [box([2, 5, 6, 3])],
            [box([1.1, 0, 2, 4])], [box([102, 4, 120, 8])], [box([2, 3, 4])],
            [{"frame_id": 1, "region_id": "x", "center": [0, 1.2], "size": [1, 1]}],
            [{"frame_id": 1, "region_id": "x", "center": [0, 0], "size": [0, 1]}],
            [{"frame_id": 1, "region_id": "x", "center": [float("nan"), 0], "size": [2, 2]}],
        ):
            with self.subTest(regions=regions), self.assertRaises(ValueError):
                list(get_burst_crops(self.root, self.groups, 1, regions))

    def test_failed_second_frame_leaves_no_archive(self):
        self.second.write_bytes(b"not a jpeg")
        data = {"burst_id": 1, "regions": [box([0, 0, 4, 4]), box([1, 1, 6, 6], 2)]}
        code, err = self.run_cli(data, "-o", self.out)
        self.assertEqual(code, 1)
        self.assertIn("第 2 张", err)
        self.assertFalse(self.out.exists())

    def test_protect_files_and_reject_paths_outside_root(self):
        regions = [box([0, 0, 1, 1])]
        self.out.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            write_crop_zip(self.out, self.root, self.groups, 1, regions)
        self.assertEqual(self.out.read_bytes(), b"keep")
        wrong = self.base / "wrong.jpg"
        with self.assertRaises(ValueError):
            write_crop_zip(wrong, self.root, self.groups, 1, regions)
        self.assertFalse(wrong.exists())
        make_photo(self.base / "outside.jpg")
        with self.assertRaisesRegex(ValueError, "根目录之外"):
            list(get_burst_crops(self.root, [["../outside.jpg"]], 1, regions))

    def test_bad_request_and_missing_file(self):
        for request in (None, {}, {"burst_id": False, "regions": []},
                        {"burst_id": 3, "regions": [box([0, 0, 1, 1])]},
                        {"burst_id": 2, "regions": [box([0, 0, 1, 1])]}):
            with self.subTest(request=request):
                code, err = self.run_cli(request, "-o", self.out)
                self.assertEqual(code, 1)
                self.assertTrue(err)
                self.assertFalse(self.out.exists())
