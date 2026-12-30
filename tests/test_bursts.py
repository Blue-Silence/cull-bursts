import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image, JpegImagePlugin

from ai_culling.bursts import Capture, group_captures, read_capture, scan_jpegs
from ai_culling.manifest import read_bursts, write_bursts
from tools.burst_list import main

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "burst_list.example.txt"
HALF = Fraction(1, 2)
CLOCK = "2026:12:29 23:59:59"
NEXT = "2026:12:30 00:00:00"


def jpeg(path: Path, date=CLOCK, sub="00", *, nested=True):
    """Synthetic headers, no personal photos. Standard numeric tags test the reader."""
    fields = {}
    if date is not None:
        fields[36867] = date
    if sub is not None:
        fields[37521] = sub
    exif = Image.Exif()
    if nested and fields:
        exif[34665] = fields
    else:
        exif.update(fields)
    path.parent.mkdir(exist_ok=True, parents=True)
    Image.new("RGB", (8, 8)).save(path, exif=exif)


def run_cli(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(map(str, args)))
    return code, out.getvalue(), err.getvalue()


class GroupTests(unittest.TestCase):
    def test_empty_and_single(self):
        self.assertEqual(group_captures([], HALF, 3), [])
        photo = Capture("one.jpg", Fraction(0), 2)
        self.assertEqual(group_captures([photo], HALF, 1), [["one.jpg"]])

    def test_sort_then_compare_neighbors_including_equality(self):
        photos = [Capture(f"{n}.jpg", Fraction(n, 10), 1) for n in (11, 5, 0, 16, 21)]
        self.assertEqual(
            group_captures(photos, HALF, 3),
            [["0.jpg", "5.jpg"], ["11.jpg", "16.jpg", "21.jpg"]],
        )

    def test_both_limits_start_only_one_group(self):
        photos = [Capture(str(n), Fraction(n, 100), 2) for n in (0, 1, 52, 53)]
        self.assertEqual(group_captures(photos, HALF, 2), [["0", "1"], ["52", "53"]])
        self.assertEqual(len(group_captures(photos, HALF, 1)), 4)

    def test_zero_interval_and_stable_ties(self):
        photos = [Capture(n, Fraction(t), 2) for n, t in [("B", 0), ("c", 1), ("a", 0)]]
        for order in (photos, photos[::-1]):
            self.assertEqual(group_captures(order, Fraction(0), 4), [["a", "B"], ["c"]])


class FolderTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.root = self.base / "照片 01"
        self.root.mkdir()
        self.output = self.root / "burst_list.txt"
        self.generate = ("generate", self.root, "--max-interval", "0.5", "--max-frames", "3")

    def test_example_end_to_end_and_manual_split(self):
        for i, sub in enumerate(("00", "05", "55", "60", "65", "30"), 1):
            jpeg(self.root / f"DSC_{i:04}.JPG", CLOCK if i < 6 else NEXT, sub)
        originals = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.iterdir()}
        with patch.object(JpegImagePlugin.JpegImageFile, "load", side_effect=AssertionError):
            code, _, err = run_cli(*self.generate, "--no-similarity")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.output.read_bytes(), EXAMPLE.read_bytes().replace(b"\r\n", b"\n"))
        self.assertEqual(list(map(len, read_bursts(self.output))), [3, 2, 1])

        edited = self.output.read_bytes().replace(b"0002.JPG\n", b"0002.JPG\n\n")
        self.output.write_bytes(edited)
        self.assertEqual(list(map(len, read_bursts(self.output))), [2, 1, 2, 1])
        self.assertEqual(run_cli("check", self.root)[0], 0)
        self.assertEqual(run_cli(*self.generate)[0], 1)
        self.assertEqual(self.output.read_bytes(), edited)
        self.assertEqual(originals, {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in originals})

    def test_subsecond_width_padding_and_flat_ifd(self):
        jpeg(self.root / "a.JPG", sub="05 ")
        jpeg(self.root / "b.jpeg", sub="005", nested=False)
        a = read_capture(self.root / "a.JPG", self.root)
        b = read_capture(self.root / "b.jpeg", self.root)
        self.assertEqual(a.seconds - b.seconds, Fraction("0.045"))
        self.assertEqual((a.digits, b.digits), (2, 3))

    def test_subsecond_precision_across_midnight(self):
        jpeg(self.root / "z.JPG", CLOCK, "95000001")
        jpeg(self.root / "a.JPG", NEXT, "00000001")
        jpeg(self.root / "b.JPG", NEXT, "05000002")
        groups, notes = scan_jpegs(self.root, Fraction("0.05"), 8)
        self.assertEqual(groups, [["z.JPG", "a.JPG"], ["b.JPG"]])
        self.assertFalse(notes)

    def test_whole_seconds_ties_and_coarse_precision_report_files(self):
        jpeg(self.root / "b.jpg", sub=None)
        jpeg(self.root / "A.JPG", sub="oops")
        jpeg(self.root / "C.jpg", sub="1")
        groups, notes = scan_jpegs(self.root, Fraction("0.05"), 8)
        self.assertEqual(groups, [["A.JPG", "b.jpg"], ["C.jpg"]])
        for name in ("A.JPG", "b.jpg", "C.jpg"):
            self.assertTrue(any(note.startswith(name) for note in notes))
        self.assertTrue(any("时间相同" in note for note in notes))

    def test_missing_and_invalid_dates_and_unreadable_jpeg(self):
        jpeg(self.root / "a.jpg", None, None)
        jpeg(self.root / "b.jpg", "2026:02:30 13:00:00")
        (self.root / "c.JPG").write_bytes(b"not a JPEG")
        jpeg(self.root / "z.jpg")
        code, _, err = run_cli(*self.generate)
        self.assertEqual(code, 0)
        self.assertEqual(read_bursts(self.output), [["z.jpg"], ["a.jpg"], ["b.jpg"], ["c.JPG"]])
        for name in ("a.jpg", "b.jpg", "c.JPG"):
            self.assertIn(name, err)

    def test_export_date_is_not_a_shutter_time(self):
        exif = Image.Exif()
        exif[306] = CLOCK  # DateTime (last change)
        exif[34665] = {36868: CLOCK}  # DateTimeDigitized
        Image.new("RGB", (8, 8)).save(self.root / "export.jpg", exif=exif)
        jpeg(self.root / "other.jpg")
        groups, notes = scan_jpegs(self.root, HALF, 5)
        self.assertEqual(groups, [["other.jpg"], ["export.jpg"]])
        self.assertIn("DateTimeOriginal", notes[0])

    def test_only_supported_photos_and_explicit_recursion(self):
        for name in ("a.NEF", "a.xmp", "b.tiff"):
            (self.root / name).write_bytes(b"ignored")
        jpeg(self.root / "郊外 连拍" / "白 鸟.JpEg")
        self.assertEqual(run_cli(*self.generate)[0], 1)
        self.assertFalse(self.output.exists())
        other = self.base / "手动 清单.txt"
        self.assertEqual(run_cli(*self.generate, "-r", "-o", other)[0], 0)
        self.assertEqual(other.read_bytes(), "郊外 连拍/白 鸟.JpEg\n".encode())
        self.assertEqual(run_cli("check", self.root, "--list", other)[0], 0)
        self.assertFalse(self.output.exists())

    def test_empty_and_missing_directories(self):
        self.assertEqual(run_cli(*self.generate)[0], 1)
        self.assertFalse(self.output.exists())
        self.assertEqual(run_cli("check", self.base / "absent")[0], 1)

    def test_check_preserves_merge_reorder_and_exclusion(self):
        for name in ("a.JPG", "b.JPG", "c.JPG", "d.JPG"):
            jpeg(self.root / name)
        edited = "\ufeff\r\n   \r\nd.JPG\r\nb.JPG\r\n\r\n\r\na.JPG\r\n\r\n"
        self.output.write_bytes(edited.encode())
        with patch("tools.burst_list.scan_photos", side_effect=AssertionError):
            code, out, err = run_cli("check", self.root)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(read_bursts(self.output), [["d.JPG", "b.JPG"], ["a.JPG"]])
        self.assertLess(out.index("d.JPG"), out.index("b.JPG"))
        self.assertNotIn("c.JPG", out)
        self.assertEqual(self.output.read_bytes(), edited.encode())

    def test_check_missing_file_and_windows_separators(self):
        self.output.write_bytes("组 1\\找不到.JPG".encode())
        code, _, err = run_cli("check", self.root)
        self.assertEqual(code, 1)
        self.assertIn("组 1/找不到.JPG", err)

    def test_reject_nonrelative_paths_and_wrong_extensions(self):
        for name in ("../a.jpg", "C:\\a.jpg", "/a.jpg", r"\\server\share\a.jpg", "a.NEF"):
            with self.subTest(name=name):
                self.output.write_bytes(("one.jpg\n" + name).encode())
                with self.assertRaisesRegex(ValueError, "第 2 行"):
                    read_bursts(self.output)

    def test_write_protects_existing_files_and_source_extensions(self):
        self.output.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            write_bursts(self.output, [["a.jpg"]])
        self.assertEqual(self.output.read_bytes(), b"keep")
        with self.assertRaises(ValueError):
            write_bursts(self.root / "a.jpg", [["a.jpg"]])
        self.assertFalse((self.root / "a.jpg").exists())

    def test_invalid_cli_limits(self):
        for option, value in [
            ("--max-interval", "-0.2"), ("--max-interval", "NaN"),
            ("--max-interval", "inf"), ("--max-frames", "0"), ("--max-frames", "1.5"),
        ]:
            with self.subTest(option=option, value=value), self.assertRaises(SystemExit) as result:
                run_cli(*self.generate, option, value)
            self.assertEqual(result.exception.code, 2)
        self.assertFalse(self.output.exists())
