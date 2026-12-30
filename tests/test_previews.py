import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

from ai_culling.archives import new_folder
from ai_culling.manifest import read_bursts
from ai_culling.previews import get_burst_previews, write_preview_zip
from tools.get_burst_previews import main


def run_cli(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        result = main(list(map(str, args)))
    return result, out.getvalue(), err.getvalue()


def make_photo(path, size=(90, 60), color="orange", orientation=1):
    path.parent.mkdir(exist_ok=True, parents=True)
    exif = Image.Exif()
    exif[274] = orientation
    exif[315] = "private author"
    with Image.new("RGB", size, color) as image:
        image.save(path, exif=exif, quality=99)


class PreviewTests(unittest.TestCase):
    def test_windows_folder_lock_retries_publication_without_rerendering(self):
        with TemporaryDirectory() as tmp:
            dest = Path(tmp) / "review"
            rename = Path.rename
            calls = []

            def locked_once(folder, target):
                calls.append(folder)
                self.assertFalse(dest.exists())
                if len(calls) == 1:
                    error = PermissionError("locked")
                    error.winerror = 5
                    raise error
                return rename(folder, target)

            with patch.object(Path, "rename", locked_once):
                with new_folder(dest) as folder:
                    (folder / "group").mkdir()
                    (folder / "group" / "a.jpg").write_bytes(b"complete")
            self.assertEqual(len(set(calls)), 2)
            self.assertEqual((dest / "group" / "a.jpg").read_bytes(), b"complete")
            self.assertEqual(list(dest.parent.iterdir()), [dest])

    def test_windows_publication_never_replaces_competing_destination(self):
        with TemporaryDirectory() as tmp:
            dest = Path(tmp) / "review"

            def occupied(*args):
                dest.mkdir()
                (dest / "user.txt").write_bytes(b"keep")
                error = PermissionError("locked")
                error.winerror = 32
                raise error

            with patch.object(Path, "rename", occupied), self.assertRaises(PermissionError):
                with new_folder(dest) as folder:
                    (folder / "data").write_bytes(b"new")
            self.assertEqual((dest / "user.txt").read_bytes(), b"keep")
            self.assertFalse((dest / "data").exists())

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "照片 A"
        self.photos = ["子目录/鸟 01.JPG", "鸟 01.JPG", "a.jpeg", "b.JPG"]
        for name, color in zip(self.photos, ("blue", "red", "green", "yellow")):
            make_photo(self.root / name, color=color)
        self.source = self.root / "burst_list.txt"
        self.source.write_text("\n".join(self.photos[:3]) + "\n\nb.JPG\n", encoding="utf-8")
        self.groups = read_bursts(self.source)
        self.out = self.base / "test.zip"
        self.default_dir = self.base / "照片 A_previews"

    def test_zip_order_duplicate_names_and_color_correspondence(self):
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(write_preview_zip(self.out, self.root, self.groups, 1, max_side=45), 3)
        with ZipFile(self.out) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(
                z.namelist(),
                ["0001_鸟 01.jpg", "0002_鸟 01.jpg", "0003_a.jpg", "manifest.json"],
            )
            manifest = json.loads(z.read("manifest.json"))
            self.assertEqual(manifest["burst_size"], 3)
            self.assertEqual(manifest["count"], 3)
            self.assertEqual([f["source"] for f in manifest["frames"]], self.photos[:3])
            for frame, channel in zip(manifest["frames"], (2, 0, 1)):
                with Image.open(io.BytesIO(z.read(frame["preview"]))) as img:
                    self.assertEqual(img.size, (45, 30))
                    pixel = img.getpixel((10, 10))
                    self.assertEqual(pixel.index(max(pixel)), channel)
                    self.assertFalse(img.getexif())
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_selected_page_does_not_read_other_files(self):
        groups = [["missing.jpg", "a.jpeg", "missing2.jpg"]]
        [photo] = get_burst_previews(self.root, groups, 1, start=2, count=1)
        self.assertEqual((photo.index, photo.source), (2, "a.jpeg"))
        self.assertEqual(photo.preview_size, (90, 60))  # no upscaling
        self.assertTrue(photo.jpeg.startswith(b"\xff\xd8"))

    def test_paging_clips_at_end_keeps_indices_and_default_size(self):
        make_photo(self.root / "a.jpeg", size=(2400, 1600))
        result, _, err = run_cli(
            self.root, "--burst-id", 1, "--start", 2, "--count", 20, "-o", self.out
        )
        self.assertEqual((result, err), (0, ""))
        with ZipFile(self.out) as z:
            data = json.loads(z.read("manifest.json"))
            self.assertEqual((data["burst_id"], data["start"], data["count"]), (1, 2, 2))
            self.assertEqual([row["index"] for row in data["frames"]], [2, 3])
            self.assertEqual(data["frames"][1]["preview_size"], [1536, 1024])
            self.assertEqual(data["frames"][1]["original_size"], [2400, 1600])

    def test_exif_rotation_in_pixels_and_coordinates(self):
        path = self.root / "b.JPG"
        exif = Image.Exif()
        exif[274] = 6
        with Image.new("RGB", (120, 80), "blue") as image:
            image.paste("red", (0, 0, 60, 80))
            image.save(path, exif=exif, quality=98)
        [item] = get_burst_previews(self.root, self.groups, 2, max_side=60)
        self.assertEqual(item.original_size, (120, 80))
        self.assertEqual(item.metadata()["oriented_size"], (80, 120))
        self.assertEqual(item.orientation, 6)
        with Image.open(io.BytesIO(item.jpeg)) as image:
            self.assertEqual(image.size, (40, 60))
            self.assertNotIn(274, image.getexif())
            self.assertGreater(image.getpixel((20, 10))[0], 240)
            self.assertGreater(image.getpixel((20, 50))[2], 240)

    def test_custom_list_is_authoritative_after_edits(self):
        custom = self.base / "修订 清单.txt"
        custom.write_bytes("b.JPG\n\n\n鸟 01.JPG\nb.JPG\n鸟 01.JPG\n".encode("utf-8-sig"))
        code, _, err = run_cli(self.root, "--list", custom, "--burst-id", 2)
        self.assertEqual((code, err), (0, ""))
        with ZipFile(self.default_dir / "burst_0002.zip") as z:
            frames = json.loads(z.read("manifest.json"))["frames"]
            self.assertEqual([f["source"] for f in frames], ["鸟 01.JPG", "b.JPG", "鸟 01.JPG"])

    def test_all_exports_one_package_per_group(self):
        code, _, err = run_cli(self.root, "--all", "--max-side", 60)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            sorted(p.name for p in self.default_dir.iterdir()),
            ["burst_0001.zip", "burst_0002.zip"],
        )
        for i, group in enumerate(self.groups, 1):
            with ZipFile(self.default_dir / f"burst_{i:04d}.zip") as z:
                meta = json.loads(z.read("manifest.json"))
                self.assertEqual(meta["burst_id"], i)
                self.assertEqual(meta["max_side"], 60)
                self.assertEqual([f["source"] for f in meta["frames"]], group)
        self.assertEqual(run_cli(self.root, "--all")[0], 1)

    def test_bad_photo_reports_position_and_leaves_no_partial_output(self):
        (self.root / "a.jpeg").write_bytes(b"invalid")
        for flags in (("--all",), ("--burst-id", 1, "-o", self.out)):
            code, _, err = run_cli(self.root, *flags)
            self.assertEqual(code, 1)
            self.assertIn("第 1 组第 3 张 a.jpeg", err)
            self.assertFalse(self.out.exists())
            self.assertFalse(self.default_dir.exists())

    def test_refuse_overwrite_or_wrong_extension(self):
        self.out.write_bytes(b"keep")
        self.assertEqual(run_cli(self.root, "--burst-id", 1, "-o", self.out)[0], 1)
        self.assertEqual(self.out.read_bytes(), b"keep")
        invalid = self.base / "output.jpg"
        self.assertEqual(run_cli(self.root, "--burst-id", 1, "-o", invalid)[0], 1)
        self.assertFalse(invalid.exists())

    def test_bounds_and_empty_list(self):
        for args in (("--burst-id", 3), ("--burst-id", 1, "--start", 4)):
            self.assertEqual(run_cli(self.root, *args)[0], 1)
        for args in (
            ("--burst-id", 0), ("--burst-id", 1, "--count", 0), ("--max-side", -1, "--all"),
            ("--start", 2, "--all"), ("--burst-id", 1, "--all"),
        ):
            with self.assertRaises(SystemExit) as error:
                run_cli(self.root, *args)
            self.assertEqual(error.exception.code, 2)
        self.source.write_bytes(b"\n\n")
        self.assertEqual(run_cli(self.root, "--all")[0], 1)
        self.assertFalse(self.default_dir.exists())

    def test_root_escape_rejected_even_for_direct_api(self):
        make_photo(self.base / "outside.jpg")
        with self.assertRaisesRegex(ValueError, "根目录之外"):
            list(get_burst_previews(self.root, [["../outside.jpg"]], 1))

    def test_missing_photo_has_clear_error(self):
        self.source.write_bytes(b"no-such.jpg\n")
        code, _, err = run_cli(self.root, "--burst-id", 1)
        self.assertEqual(code, 1)
        self.assertIn("第 1 组第 1 张 no-such.jpg", err)
        self.assertFalse(self.default_dir.exists())
