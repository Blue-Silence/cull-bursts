import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFilter

from ai_culling.bursts import scan_jpegs
from ai_culling.manifest import read_bursts
from ai_culling.similarity import blurred_thumbnail, composition_similarity
from tests.test_bursts import CLOCK, HALF, run_cli


def scene(offset=0):
    """A repeatable composition with fine detail, shifted in thumbnail pixels."""
    image = Image.new("RGB", (384, 256), "#30383e")
    draw = ImageDraw.Draw(image)
    for x, y, w, h in [(14, 30, 6, 16), (41, 11, 15, 7), (66, 25, 9, 23)]:
        left = 4 * (x + offset)
        right = left + 4 * w
        draw.rectangle((left, 4 * y, right, 4 * (y + h)), fill="#fafafa")
        for i in range(left, right, 4):
            draw.line((i, 4 * y, i, 4 * (y + h)), fill="black")
    return image


class SimilarityTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.args = ("generate", self.root, "--max-interval", "0.5", "--max-frames", 20)
        self.output = self.root / "burst_list.txt"

    def save(self, name, sub, image, orientation=1):
        exif = Image.Exif()
        exif[34665] = {36867: CLOCK, 37521: sub}
        exif[274] = orientation
        path = self.root / name
        image.save(path, quality=95, exif=exif)
        return path

    def test_gradual_pan_stays_together_until_frame_limit(self):
        files = [self.save(f"{i}.jpg", f"{i:02}", scene(offset=i * 3)) for i in range(4)]
        a, b, c, d = map(blurred_thumbnail, files)
        for left, right in [(a, b), (b, c), (c, d)]:
            self.assertGreater(composition_similarity(left, right), .80)
        self.assertLess(composition_similarity(a, c), .80)
        with patch("ai_culling.similarity.blurred_thumbnail", wraps=blurred_thumbnail) as load:
            code, _, err = run_cli(*self.args, "--max-frames", 3)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(load.call_count, 4)
        self.assertEqual(read_bursts(self.output), [["0.jpg", "1.jpg", "2.jpg"], ["3.jpg"]])
        off = self.root / "off.txt"
        with patch("ai_culling.similarity.blurred_thumbnail", side_effect=AssertionError):
            self.assertEqual(run_cli(*self.args, "--no-similarity", "-o", off)[0], 0)
            self.assertEqual(run_cli("check", self.root)[0], 0)
        self.assertEqual(read_bursts(off), [[f"{i}.jpg" for i in range(4)]])

    def test_default_keeps_subtle_change_for_review_and_stricter_opt_in_splits(self):
        a = self.save("a.jpg", "00", scene())
        b = self.save("b.jpg", "01", scene(5))
        similarity = composition_similarity(blurred_thumbnail(a), blurred_thumbnail(b))
        self.assertTrue(.80 < similarity < .90)
        self.assertEqual(run_cli(*self.args)[0], 0)
        self.assertEqual(read_bursts(self.output), [[a.name, b.name]])
        strict = self.root / "strict.txt"
        self.assertEqual(run_cli(*self.args, "--min-similarity", ".90", "-o", strict)[0], 0)
        self.assertEqual(read_bursts(strict), [[a.name], [b.name]])

    def test_only_adjacent_pairs_and_reject_exact_threshold(self):
        for i in range(4):
            self.save(f"{i}.jpg", f"{i:02}", Image.new("L", (96, 64), 20 * i))

        pairs = []

        def score(a, b):
            pair = round(a[0, 0]), round(b[0, 0])
            pairs.append(pair)
            return .80 if pair == (20, 40) else .96

        with patch("ai_culling.similarity.composition_similarity", side_effect=score):
            self.assertEqual(run_cli(*self.args)[0], 0)
            self.assertEqual(pairs, [(0, 20), (20, 40), (40, 60)])
            self.assertEqual(read_bursts(self.output), [["0.jpg", "1.jpg"], ["2.jpg", "3.jpg"]])
            relaxed = self.root / "relaxed.txt"
            self.assertEqual(run_cli(*self.args, "--min-similarity", ".79", "-o", relaxed)[0], 0)
            self.assertEqual(len(read_bursts(relaxed)), 1)

    def test_exif_orientation_defocus_and_small_motion(self):
        a = self.save("甲.jpg", "00", scene())
        b = self.save("乙.jpg", "01", scene(2).filter(ImageFilter.GaussianBlur(3)))
        c = self.save("丙.jpg", "02", scene().transpose(Image.Transpose.ROTATE_90), orientation=6)
        self.assertEqual(blurred_thumbnail(a).shape, (64, 96))
        self.assertGreater(composition_similarity(blurred_thumbnail(a), blurred_thumbnail(c)), .99)
        groups, notes = scan_jpegs(self.root, HALF, 3)
        self.assertEqual((groups, notes), ([[a.name, b.name, c.name]], []))

    def test_flat_frames_do_not_match_arbitrary_content(self):
        dark = self.save("a.jpg", "00", Image.new("RGB", (240, 160), "black"))
        bright = self.save("b.jpg", "01", Image.new("RGB", (240, 160), "white"))
        photo = self.save("c.jpg", "02", scene())
        groups, notes = scan_jpegs(self.root, HALF, 3)
        self.assertEqual((groups, notes), ([[dark.name], [bright.name], [photo.name]], []))

    def test_decode_batch_boundaries_do_not_split_a_burst(self):
        names = [f"{i:02}.jpg" for i in range(22)]
        for i, name in enumerate(names):
            self.save(name, f"{i:02}", scene())
        groups, notes = scan_jpegs(self.root, HALF, 20)
        self.assertEqual((groups, notes), ([names[:20], names[20:]], []))
        self.assertEqual(scan_jpegs(self.root, HALF, 20, min_similarity=1)[0],
                         [[name] for name in names])

    def test_forced_boundaries_do_not_decode_pixels(self):
        self.save("a.jpg", "00", scene())
        self.save("b.jpg", "51", scene())
        with patch("ai_culling.similarity.blurred_thumbnail", side_effect=AssertionError):
            self.assertEqual(len(scan_jpegs(self.root, HALF, 3)[0]), 2)
            self.assertEqual(len(scan_jpegs(self.root, 1, 1)[0]), 2)

    def test_corrupt_pixels_stay_in_order_as_singleton_with_one_warning(self):
        for i in range(4):
            self.save(f"{i}.jpg", f"{i:02}", scene())
        bad = self.root / "1.jpg"
        data = bad.read_bytes()
        bad.write_bytes(data[:len(data) // 2])
        groups, notes = scan_jpegs(self.root, HALF, 5)
        self.assertEqual(groups, [["0.jpg"], ["1.jpg"], ["2.jpg", "3.jpg"]])
        self.assertEqual(len(notes), 1)
        self.assertIn("1.jpg", notes[0])
        self.assertIn("缩略图", notes[0])

    def test_invalid_thresholds_and_conflicting_flags(self):
        for value in ("-0.1", "1.01", "inf", "NaN", "bad"):
            with self.subTest(value=value), self.assertRaises(SystemExit) as result:
                run_cli(*self.args, "--min-similarity", value)
            self.assertEqual(result.exception.code, 2)
        with self.assertRaises(SystemExit):
            run_cli(*self.args, "--min-similarity", ".85", "--no-similarity")
        with self.assertRaises(ValueError):
            scan_jpegs(self.root, HALF, 20, min_similarity=float("nan"))
        self.assertFalse(self.output.exists())
