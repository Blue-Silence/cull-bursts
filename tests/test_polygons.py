import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import cv2
import numpy as np
from PIL import Image, ImageOps

from ai_culling.crops import get_burst_crops
from ai_culling.region_previews import get_region_previews, write_region_preview_zip
from ai_culling.regions import build_region_masks, get_region_frames, resolve_regions
from ai_culling.sharpness import score_burst
from tests.test_sharpness import reference


def region(name, **geometry):
    return {"frame_id": 1, "region_id": name, **geometry}


def square(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


class PolygonMasks(unittest.TestCase):
    def test_concave_polygon_winding_and_optional_closing_vertex(self):
        pts = [[1, 1], [5, 1], [5, 2], [2, 2], [2, 5], [1, 5]]
        for polygon in (pts, pts[::-1], pts + [pts[0]]):
            masks = build_region_masks([region("L", polygon=polygon)], (8, 8))
            self.assertEqual(masks.bounds, (1, 1, 6, 6))
            self.assertEqual(masks.general_mask.histogram()[255], 16)
            self.assertEqual(masks.general_mask.getpixel((3, 3)), 0)
            self.assertEqual(masks.detail_masks["L"].tobytes(), masks.general_mask.tobytes())

    def test_union_deduplicates_overlap_preserves_holes_and_is_order_independent(self):
        ring = {"polygon": square(2, 2, 10, 10), "holes": [square(4, 4, 8, 8)]}
        parts = [ring, {"box": [5, 5, 7, 7]}, {"polygon": square(9, 3, 13, 8)}, ring]
        expected = np.zeros((14, 18), dtype=np.uint8)
        expected[2:11, 2:11] = 255
        expected[4:9, 4:9] = 0
        expected[5:7, 5:7] = 255
        expected[3:9, 9:14] = 255
        for shapes in (parts, parts[::-1]):
            for requests in ([region("all", union=shapes)],
                             [region(str(i), **p) for i, p in enumerate(shapes)]):
                masks = build_region_masks(requests, (18, 14), padding=20)
                np.testing.assert_array_equal(masks.general_mask, expected)
                self.assertIsNone(masks.key_mask.getbbox())

    def test_key_fills_only_selected_pixels_in_general_hole(self):
        ring = region("tail", polygon=square(0, 0, 8, 8), holes=[square(2, 2, 6, 6)])
        key = region("hub", region_type="key", polygon=square(3, 3, 5, 5))
        masks = build_region_masks([key, ring], (12, 12))
        self.assertEqual(masks.key_outside_general_pixels, 9)
        self.assertEqual(masks.general_mask.histogram()[255], 81 - 25 + 9)
        self.assertEqual(masks.detail_masks["tail"].histogram()[255], 81 - 25)
        self.assertEqual(masks.key_mask.histogram()[255], 9)
        self.assertEqual(masks.general_mask.getpixel((2, 2)), 0)

    def test_preview_projection_and_clipping_use_the_actual_visible_pixels(self):
        # An offscreen vertex must not simply be moved onto the frame boundary.
        pts = [[-5, 1], [2, 8], [-5, 8]]
        req = region("wing", polygon=pts, preview_size=[10, 10])
        m = build_region_masks([req], (20, 20), padding=2)
        self.assertTrue(m.regions[0]["clipped"])
        self.assertEqual(m.regions[0]["source_box"], (0, 12, 5, 17))
        self.assertEqual(m.regions[0]["local_box"], (0, 2, 5, 7))
        self.assertEqual(m.detail_masks["wing"].histogram()[255], 15)
        self.assertEqual(resolve_regions([req], (20, 20))[0]["input"]["polygon"], pts)
        item = region("test", preview_size=[8, 8], polygon=square(1, 1, 5, 5))
        self.assertEqual(build_region_masks([item], (20, 20)).bounds, (3, 3, 14, 14))

    def test_all_vertices_outside_can_still_cover_or_cross_the_frame(self):
        for points, pixels in [(square(-3, -3, 20, 20), 64), (square(-2, 2, 12, 5), 32)]:
            masks = build_region_masks([region("cross", polygon=points)], (8, 8))
            self.assertTrue(masks.regions[0]["clipped"])
            self.assertEqual(masks.general_mask.histogram()[255], pixels)

    def test_invalid_requests_fail_with_region_id(self):
        p = square(0, 0, 6, 6)
        for shape in (
            {"polygon": None}, {"polygon": []}, {"polygon": [[0, 0], [3, 3]]},
            {"polygon": [[0, 0], [0, 1], [0, 3]]},
            {"polygon": [[1, 1], [6, 6], [1, 6], [5, 1]]},
            {"polygon": [[0, 0], [2, 0], [1, 0], [2, 2]]},
            {"polygon": [[True, 0], [2, 2], [1, 0]]},
            {"polygon": [[1.1, 0], [2, 2], [1, 0]]},
            {"polygon": [[0, 0], [2, 2], [1, 0], [2, 2]]},
            {"polygon": [[0, 0], [2, 2], [1, 0, 1]]},
            {"polygon": [[-1, 1], [1, -3], [-2, -2]]},
            {"polygon": square(10, 10, 12, 12)}, {"polygon": p, "holes": [p]},
            {"polygon": p, "holes": p}, {"polygon": p, "holes": None},
            {"polygon": p, "box": [0, 0, 2, 2]}, {"box": [1, 1, 3, 3], "holes": [p]},
            {"polygon": p, "center": [0, 0]}, {"polygon": p, "preview_size": [2, 7]},
            {"union": []}, {"union": [{"union": [{}]}]}, {"union": [{"polygon": p}], "polygon": p},
            {"union": [{"polygon": p, "preview_size": [8, 8]}]},
        ):
            with self.subTest(shape=shape), self.assertRaisesRegex(ValueError, "test-id"):
                build_region_masks([region("test-id", **shape)], (8, 8))


class PolygonPipeline(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.groups = [["a.jpg"]]
        photo = self.root / "a.jpg"
        exif = Image.Exif()
        exif[274] = 6
        rgb = np.random.default_rng(15).integers(0, 256, (80, 120, 3), dtype=np.uint8)
        Image.fromarray(rgb).save(photo, exif=exif, quality=98)
        with Image.open(photo) as jpg:
            self.original = np.asarray(ImageOps.exif_transpose(jpg))
        self.req = [
            region("body", polygon=square(2, 3, 33, 46), holes=[square(10, 15, 20, 26)],
                   preview_size=[40, 60]),
            region("key", region_type="key", preview_size=[40, 60], union=[
                {"polygon": [[6, 10], [15, 10], [6, 19]]},
                {"box": [7, 11, 13, 15]}, {"box": [22, 48, 28, 51]},
            ]),
        ]
        self.body = np.zeros((120, 80), dtype=bool)
        self.body[6:93, 4:67] = True
        self.body[30:53, 20:41] = False
        y, x = np.indices(self.body.shape)
        self.key = (x >= 12) & (y >= 20) & (x + y <= 50)
        self.key[22:30, 14:26] = True
        self.key[96:102, 44:56] = True

    def test_alpha_and_unmasked_source_context(self):
        crop, = get_burst_crops(self.root, self.groups, 1, self.req)
        frame, = get_region_frames(self.root, self.groups, 1, self.req)
        self.assertEqual(crop.crop_box, (4, 6, 67, 102))
        selected = (self.body | self.key)[6:102, 4:67]
        rgb = self.original[6:102, 4:67]
        np.testing.assert_array_equal(frame.pixels, rgb)
        with Image.open(io.BytesIO(crop.png)) as png:
            rgba = np.asarray(png)
            np.testing.assert_array_equal(rgba[..., 3], selected * 255)
            np.testing.assert_array_equal(rgba[selected, :3], rgb[selected])
            self.assertFalse(rgba[~selected].any())
        self.assertEqual(json.loads(json.dumps(crop.metadata()))["regions"][1]["input"]["union"],
                         self.req[1]["union"])

    def test_all_scores_use_masks_not_bounding_boxes(self):
        gray = cv2.cvtColor(self.original, cv2.COLOR_RGB2GRAY)
        frame, = score_burst(self.root, self.groups, 1, self.req)["frames"]
        self.assertEqual(frame["key_outside_general_pixels"], int((self.key & ~self.body).sum()))
        expected_masks = [self.body | self.key, self.key, self.body, self.key]
        scores = [frame["general_sharpness"], frame["key_sharpness"], *frame["region_scores"]]
        for mask, score in zip(expected_masks, scores, strict=True):
            self.assertEqual(score["pixels"], int(mask.sum()))
            actual = [score[k] for k in ("tenengrad", "laplacian_variance", "reblur_sharpness")]
            np.testing.assert_allclose(actual, reference(gray, mask), rtol=1e-10)

    def test_preview_outlines_show_hole_and_separate_components(self):
        preview, = get_region_previews(self.root, self.groups, 1, self.req, max_side=60)
        image, records = preview
        self.assertEqual(image.preview_size, (40, 60))
        self.assertEqual([len(r["preview_contours"]) for r in records], [2, 2])
        output = self.root / "preview.zip"
        write_region_preview_zip(output, self.root, self.groups, 1, self.req, max_side=60)
        with ZipFile(output) as z:
            row = json.loads(z.read("manifest.json"))["frames"][0]
            self.assertEqual(row["regions"], json.loads(json.dumps(records)))
