import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from zipfile import ZipFile

from PIL import Image

from ai_culling.aesthetics import read_reviews
from ai_culling.rankings import with_rankings
from ai_culling.score_labels import _header
from tests.test_previews import make_photo
from tests.test_rankings import frame
from tools.get_burst_previews import main as previews
from tools.get_region_previews import main as render
from tools.score_sharpness import main as score


class AestheticTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.names = ["甲/鸟.JPG", "乙/鸟.JPG", "鸟.JPG"]
        for name in self.names:
            make_photo(self.root / name, size=(720, 480))
        self.listing = self.root / "burst_list.txt"
        self.listing.write_text("\n".join(self.names), encoding="utf8")
        self.sheet = self.root / "aesthetics.json"
        self.req = self.root / "request.json"
        self.save(self.req, {"burst_id": 1, "regions": [
            {"frame_id": i, "region_id": "body", "box": [280, 180, 420, 330]}
            for i in (1, 2, 3)]})

    @staticmethod
    def save(path, data):
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")

    def cli(self, tool, *args):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            code = tool([str(self.root), *map(str, args)])
        return code, err.getvalue()

    def test_template_page_deduplication_and_overwrite_protection(self):
        self.listing.write_text("\n".join(self.names + [self.names[1]]), encoding="utf8")
        args = ("--burst-id", 1, "--start", 2, "--count", 3, "--aesthetics-template")
        self.assertEqual(self.cli(previews, *args, "-o", self.root / "page.zip")[0], 0)
        self.assertEqual(list(read_reviews(self.root)), self.names[1:])
        original = self.sheet.read_bytes()
        other = self.root / "other.zip"
        self.assertEqual(self.cli(previews, *args, "-o", other)[0], 1)
        self.assertFalse(other.exists())
        self.assertEqual(self.sheet.read_bytes(), original)

    def test_reordered_sources_null_and_zero_survive_full_preview_and_exif(self):
        code, err = self.cli(previews, "--all", "--aesthetics-template", "-o", self.root / "all")
        self.assertEqual(code, 0, err)
        sheet = json.loads(self.sheet.read_bytes())
        self.assertTrue(all(f["aesthetic_score"] is None for f in sheet["frames"]))
        first, second, _ = sheet["frames"]
        first.update(source="甲\\鸟.JPG", aesthetic_score=0, aesthetic_reason="主体出框。")
        second.update(aesthetic_score=85, aesthetic_reason="逆光勾勒出翅膀的轮廓。\n留白充分。")
        self.save(self.sheet, sheet)
        self.listing.write_text("\n".join(self.names[::-1]), encoding="utf8")
        report, folder = self.root / "scores.json", self.root / "review"
        code, err = self.cli(score, "--request", self.req, "-o", report, "--previews", folder)
        self.assertEqual(code, 0, err)
        rows = json.loads(report.read_bytes())["frames"]
        self.assertEqual([r["aesthetic_score"] for r in rows], [None, 85, 0])
        self.assertEqual([r["ranks"]["aesthetic_score"] for r in rows],
                         [None, {"rank": 1, "count": 2}, {"rank": 2, "count": 2}])
        manifest = json.loads((folder / "manifest.json").read_bytes())
        for row, info in zip(rows, manifest["frames"], strict=True):
            with Image.open(folder / info["preview"]) as image:
                exif = image.getexif()
                raw = exif.get_ifd(34665)[37510]
                meta = json.loads(raw[8:])
                self.assertEqual(next(iter(meta)), "summary")
                for key in ("aesthetic_score", "aesthetic_reason", "ranks"):
                    self.assertEqual(row[key], info[key])
                    self.assertEqual(row[key], meta[key])
                comment = bytes(exif[40092]).decode("utf-16le")
                if row["aesthetic_score"] is None:
                    self.assertTrue(comment.startswith("美学待评 | 加权特征 "))
                    self.assertTrue(exif[270].startswith("Aesthetic -- | Weighted Key "))
                    continue
                rating = "0/100 #2/2" if row["aesthetic_score"] == 0 else "85/100 #1/2"
                reason = " ".join(row["aesthetic_reason"].split())
                self.assertTrue(comment.startswith(f"美学 {rating} | {reason} | 加权特征 "))
                self.assertTrue(exif[270].startswith(f"Aesthetic {rating} | Weighted Key "))
                # Honeyview 5.38 expects UTF-16BE. The JSON opening brace follows
                # the encoding marker directly, with no byte order mark.
                self.assertTrue(image.info["exif"].startswith(b"Exif\0\0MM\0*"))
                self.assertEqual(raw[:10], b"UNICODE\0\0{")
                self.assertEqual(meta["summary"], comment.split(" | Tenengrad")[0])
                self.assertTrue(raw[8:].decode("utf-16be").startswith(
                    '{"summary":"美学 ' + rating + ' | ' + reason))
        self.save(self.sheet, {"frames": [dict(second, aesthetic_score=88)]})
        with patch("ai_culling.regions._read_frame", side_effect=AssertionError):
            for n, extra, expected in [(1, [], 85), (2, ["--aesthetics", self.sheet], 88)]:
                output = self.root / f"repeat{n}.zip"
                code, err = self.cli(render, "--request", self.req, "--scores", report, *extra,
                                     "--max-side", 540, "-o", output)
                self.assertEqual(code, 0, err)
                with ZipFile(output) as archive:
                    frames = json.loads(archive.read("manifest.json"))["frames"]
                    self.assertEqual([r["aesthetic_score"] for r in frames], [None, expected, 0])

    def test_absolute_scores_ties_and_purple_header_rank_after_subject_split(self):
        rows = [dict(frame(i, i, i, a=i), aesthetic_score=value, subject_group=1 if i <= 3 else 2)
                for i, value in enumerate([72, 72, 60, 54.5], 1)]
        original = deepcopy(rows)
        scored = with_rankings({"frames": rows})
        self.assertEqual(rows, original)
        self.assertEqual([f["aesthetic_score"] for f in scored["frames"]], [72, 72, 60, 54.5])
        self.assertEqual([f["ranks"]["aesthetic_score"]["rank"] for f in scored["frames"]], [1, 1, 3, 1])
        self.assertEqual(scored["frames"][2]["ranks"]["general_sharpness"]["rank"], 1)
        draw = Mock()
        _header(draw, (1536, 1024), scored["frames"][-1], {"general": "blue", "key": "orange"}, 4, 4, 19)
        self.assertEqual([c.args[1] for c in draw.text.call_args_list[-2:]], ["54.5/100", "#1/1"])
        self.assertEqual(draw.text.call_args_list[-1].args[2], "#D4AEFF")

    def test_invalid_scores_unsafe_paths_and_mismatched_file(self):
        row = {"source": self.names[0], "aesthetic_score": 83}
        for frames in ([[dict(row, aesthetic_score=v)] for v in
                        (False, "90", -1, 101, float("nan"), float("inf"))] +
                       [[row, dict(row, source="甲\\鸟.JPG")], [dict(row, aesthetic_reason=5)],
                        [dict(row, source="../a.JPG")], [{"source": "a.jpg"}]]):
            self.save(self.sheet, {"frames": frames})
            with self.subTest(frames=frames), self.assertRaises(ValueError):
                read_reviews(self.root)
        self.save(self.sheet, {"frames": [dict(row, source="elsewhere.JPG")]})
        dest = self.root / "unused.json"
        code, err = self.cli(score, "--request", self.req, "--aesthetics", self.sheet, "-o", dest)
        self.assertEqual(code, 1)
        self.assertIn("没有匹配", err)
        self.assertFalse(dest.exists())
