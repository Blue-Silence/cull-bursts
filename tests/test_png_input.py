"""Photo inputs may be mixed without changing the output format or score units."""

import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np
from PIL import Image, JpegImagePlugin

from ai_culling.aesthetics import write_template
from ai_culling.bursts import scan_photos
from ai_culling.crops import get_burst_crops
from ai_culling.manifest import read_bursts, write_bursts
from ai_culling.previews import get_burst_previews, review_filenames
from ai_culling.region_previews import get_region_previews
from ai_culling.score_metadata import read_score_metadata
from ai_culling.segmentation import plan_regions, write_masks
from ai_culling.sharpness import score_burst
from tests.test_bursts import CLOCK, HALF, run_cli
from tests.test_similarity import scene


class PngInputTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.png = self.root / "鸟.PnG"
        self.jpg = self.root / "鸟.JPG"
        exif = Image.Exif()
        exif[34665] = {36867: CLOCK, 37521: "25"}
        scene().save(self.jpg, quality=99, exif=exif)
        with Image.open(self.jpg) as image:
            self.pixels = image.copy()
        # Same displayed RGB values, different on-disk orientation and earlier shutter time.
        exif[34665] = {36867: CLOCK, 37521: "05"}
        exif[274] = 6
        rotated = self.pixels.transpose(Image.Transpose.ROTATE_90)
        rotated.save(self.png, exif=exif, icc_profile=b"png-profile")
        self.groups = [[self.png.name, self.jpg.name]]
        self.regions = [{"frame_id": i, "region_id": "body", "box": [20, 10, 310, 210]} for i in (1, 2)]

    def test_full_size_review_names_keep_native_extension_and_handle_conversions(self):
        frames = [("A", self.png.name), ("A", self.jpg.name), ("B", self.jpg.name)]
        self.assertEqual(list(review_filenames(frames, "jpeg")), ["鸟__2.jpg", "鸟.JPG", "鸟.JPG"])
        self.assertEqual(list(review_filenames(frames, "PNG")), ["鸟.PnG", "鸟__2.png", "鸟.png"])

    def test_mixed_burst_matches_rgb_samples_and_handles_repeated_stems(self):
        original = self.png.read_bytes()
        code, _, err = run_cli("generate", self.root, "--max-interval", "0.2", "--max-frames", 5)
        self.assertEqual((code, err), (0, ""))
        groups = read_bursts(self.root / "burst_list.txt")
        self.assertEqual(groups, self.groups)
        a, b = get_burst_previews(self.root, groups, 1, max_side=192)
        self.assertEqual((a.filename, b.filename), ("0001_鸟.jpg", "0002_鸟.jpg"))
        self.assertEqual((a.orientation, a.preview_size), (6, (192, 128)))
        template = self.root / "aesthetics.json"
        write_template(template, groups[0])
        data = json.loads(template.read_bytes())
        self.assertEqual(len(data["frames"]), 2)
        data["frames"][0]["aesthetic_score"] = 88
        template.write_text(json.dumps(data))
        request = dict(burst_id=1, regions=self.regions)
        scores = score_burst(self.root, groups, **request)
        left, right = scores["frames"]
        self.assertEqual((left["aesthetic_score"], right["aesthetic_score"]), (88, None))
        self.assertEqual(left["general_sharpness"], right["general_sharpness"])
        self.assertEqual(scores["subject_split"]["count"], 1)
        first = next(get_burst_crops(self.root, groups, **request))
        with Image.open(io.BytesIO(first.png)) as crop:
            self.assertEqual(crop.convert("RGB").tobytes(), self.pixels.crop((20, 10, 310, 210)).tobytes())
        for fmt in ("JPEG", "PNG"):
            review, _ = next(get_region_previews(self.root, groups, **request, scores=scores, preview_format=fmt))
            with Image.open(io.BytesIO(review.data)) as image:
                self.assertEqual((image.format, image.size), (fmt, self.pixels.size))
                self.assertEqual(image.info["icc_profile"], b"png-profile")
                self.assertEqual(image.getexif()[274], 1)
                capture = image.getexif().get_ifd(34665)
                self.assertEqual((capture[36867], capture[37521]), (CLOCK, "05"))
                self.assertEqual((capture[40962], capture[40963]), image.size)
                payload = read_score_metadata(image)
                self.assertEqual(payload["source"], self.png.name)
                if fmt == "JPEG":
                    self.assertEqual(JpegImagePlugin.get_sampling(image), 0)
        self.assertEqual(self.png.read_bytes(), original)

    def test_png_without_time_is_singleton_and_still_works_in_an_edited_list(self):
        self.pixels.save(self.png)
        groups, notes = scan_photos(self.root, HALF, 10)
        self.assertEqual(groups, [[self.jpg.name], [self.png.name]])
        self.assertTrue(any(self.png.name in s and "DateTimeOriginal" in s for s in notes))
        path = self.root / "manual.txt"
        write_bursts(path, self.groups)
        scores = score_burst(self.root, read_bursts(path), 1, self.regions)
        self.assertEqual(scores["frames"][0]["source"], self.png.name)

    def test_png_and_jpeg_can_share_a_tracking_request_without_model_weights(self):
        region = {"frame_id": 1, "region_id": "body", "sam31": {"box": [10, 10, 90, 90],
                  "padding": 0, "track_to": 2}}
        jobs, direct = plan_regions(self.root, self.groups, 1, [region])
        self.assertEqual(jobs[0].oriented_size, self.pixels.size)
        def predict(directory, prompt, count):
            self.assertEqual(count, 2)
            self.assertEqual((directory / "00000.jpg").read_bytes(), (directory / "00001.jpg").read_bytes())
            return [Image.new("1", (80, 80), 1)] * count
        write_masks(self.root / "masks.zip", self.root, 1, jobs, direct, predict)

    def test_no_silent_quantization_of_16_bit_rgb_or_gray(self):
        for shape in ((256, 384, 3), (256, 384)):
            ok, encoded = cv2.imencode(".png", np.full(shape, 12345, dtype=np.uint16))
            self.assertTrue(ok)
            self.png.write_bytes(encoded.tobytes())
            with self.assertRaisesRegex(ValueError, "16 位 PNG"):
                score_burst(self.root, self.groups, 1, self.regions)
            with self.assertRaisesRegex(ValueError, "16 位 PNG"):
                next(get_burst_previews(self.root, self.groups, 1))
