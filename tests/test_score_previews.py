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

from PIL import Image, ImageChops, ImageDraw, ImageOps, JpegImagePlugin, TiffImagePlugin, TiffTags

from ai_culling.region_previews import get_region_previews, write_region_preview_zip
from ai_culling.score_labels import _percent, _weight_notice
from ai_culling.score_metadata import read_score_metadata
from ai_culling.sharpness import score_burst
from tools.get_region_previews import main as render
from tools.read_score_metadata import main as read_scores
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
            code, data, err = self.run_cli(score, "--no-subject-split", "--previews", self.out,
                                           "--max-side", "750")
            scoring.assert_called_once()
        self.assertEqual(code, 0, err)
        expected = score_burst(self.root, self.groups, 1, self.regions, min_subject_similarity=None)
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
                    self.assertNotIn("xmp", image.info)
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

    def _drawn_text(self, regions, weights=None):
        scores = score_burst(self.root, self.groups, 1, regions, min_subject_similarity=None,
                             key_weights=weights)
        saved = deepcopy(scores)
        previews = get_region_previews(self.root, self.groups, 1, regions, max_side=750,
                                       scores=scores)
        rows = []
        with patch.object(ImageDraw.ImageDraw, "text", autospec=True) as draw:
            for _, records in previews:
                rows.append([call.args[2] for call in draw.call_args_list])
                for r in records:
                    self.assertIn(r["region_id"], {row["region_id"] for row in regions})
                draw.reset_mock()
        self.assertEqual(scores, saved)
        return rows

    def test_weighted_labels_missing_part_and_zero_weight(self):
        regions = self.regions + [
            {"frame_id": n, "region_type": "key", "region_id": "edge", "box": [425, 220, 466, 300]}
            for n in (1, 2, 3)
        ] + [{"frame_id": 1, "region_type": "key", "region_id": "extra", "box": [280, 280, 310, 300]}]
        a, b, c = self._drawn_text(regions, {"编号": 3, "edge": 1, "extra": 0})
        self.assertIn("body", a)
        self.assertIn("edge (25%)", a)
        self.assertIn("extra (0%)", a)
        self.assertTrue(any(s.endswith("(75%)") for s in a))
        self.assertTrue(any("75%" in s and s.startswith(("缺失权重", "Missing")) for s in b))
        for texts in (a, c):
            self.assertFalse(any(s.startswith(("缺失权重", "Missing", "未指定权重", "Using default")) for s in texts))

    def test_exclusion_notice_counts_only_unavailable_positive_keys(self):
        regions = self.regions + [
            {"frame_id": 1, "region_type": "exclude", "region_id": "cover", "box": [400,260,500,340]},
            {"frame_id": 3, "region_type": "key", "region_id": "tailmark", "box": [420,210,470,260]},
            {"frame_id": 1, "region_type": "key", "region_id": "door", "box": [420,210,470,250]},
        ]
        a, b, c = self._drawn_text(regions, {"编号": 2, "tailmark": 1, "door": 6})
        self.assertTrue(any("33.3%" in s and s.startswith(("缺失权重", "Missing")) for s in a))
        self.assertIn("door (66.7%)", a)
        self.assertTrue(any("100%" in s for s in b))
        self.assertTrue(any("66.7%" in s and "door" in s for s in c))

    def test_long_missing_key_names_and_tiny_weights(self):
        self.assertEqual(_percent(.0002), "<0.1%")
        self.assertEqual(_percent(.9998), ">99.9%")
        self.assertEqual(_percent(.9999999999999999), "100%")
        row = {"key_weights": {"long_feature_name" * 5: .2, "badge": .8}, "region_scores": {}}
        face = ImageDraw.Draw(Image.new("RGB", (800, 600))).getfont()
        message, _, _ = _weight_notice(row, False, face, 175)
        self.assertEqual(message, "Missing 100% · 2 keys")
        self.assertLessEqual(face.getlength(message), 175)

    def test_default_notice_missing_priority_and_general_only(self):
        a, b, _ = self._drawn_text(self.regions)
        def default_notice(text):
            return text.startswith(("未指定权重", "Using default"))
        self.assertTrue(any(map(default_notice, a)))
        self.assertFalse(any(map(default_notice, b)))
        self.assertTrue(any("100%" in s and s.startswith(("缺失权重", "Missing")) for s in b))
        general = self._drawn_text(self.regions[:3])
        self.assertFalse(any(default_notice(s) or "%" in s for texts in general for s in texts))

    def test_optional_paths_saved_results_and_overwrite_protection(self):
        report = self.base / "scores.json"
        self.assertEqual(self.run_cli(score, "--previews", "-o", report)[0], 0)
        generated = self.base / "scores.previews.zip"
        self.assertTrue(generated.exists())
        with patch("ai_culling.regions._read_frame", side_effect=AssertionError):
            self.assertEqual(self.run_cli(render, "--scores", report, "-o", self.out)[0], 0)
        with ZipFile(generated) as a, ZipFile(self.out) as b:
            manifest = json.loads(a.read("manifest.json"))
            self.assertTrue(manifest["full_resolution"])
            self.assertEqual(manifest["format"], "JPEG")
            self.assertEqual((manifest["jpeg_quality"], manifest["jpeg_subsampling"]), (100, "4:4:4"))
            self.assertIsNone(manifest["max_side"])
            self.assertEqual(manifest["rank_scope"], "subject_group")
            self.assertEqual([g["frame_ids"] for g in manifest["subject_groups"]], [[1, 2], [3]])
            for frame in manifest["frames"]:
                self.assertEqual(frame["oriented_size"], frame["preview_size"])
                with Image.open(io.BytesIO(a.read(frame["preview"]))) as image:
                    self.assertEqual(image.format, "JPEG")
                    self.assertTrue(frame["preview"].endswith(".jpg"))
                    self.assertEqual(JpegImagePlugin.get_sampling(image), 0)
                    self.assertEqual(set(image.quantization), {0, 1})
                    for table in image.quantization.values():
                        self.assertEqual(table, [1] * 64)
                    exif = image.getexif()
                    self.assertEqual(exif[274], 1)
                    tiff = io.BytesIO(image.info["exif"].removeprefix(b"Exif\0\0"))
                    sub = TiffImagePlugin.ImageFileDirectory_v2(ifh=tiff.read(8), group=34665)
                    tiff.seek(exif[34665])
                    sub.load(tiff)
                    self.assertEqual(sub.tagtype[37510], TiffTags.UNDEFINED)
                    data = exif.get_ifd(34665)[37510]
                    embedded = read_score_metadata(image)
                    self.assertNotIn("aesthetic_score", embedded)
                    self.assertTrue(embedded["summary"].startswith("整体锐度 "))
                    self.assertEqual(data, b"UNICODE\0" + embedded["summary"].encode("utf-16be"))
                    self.assertEqual(bytes(exif[40092]).decode("utf-16le"), embedded["summary"] + "\0")
                    self.assertIn(b"<aic:Scores>", image.info["xmp"])
                    self.assertNotIn("Tenengrad", embedded["summary"])
                    self.assertEqual(embedded["key_sharpness"], frame["key_sharpness"])
                    self.assertEqual(embedded["general_sharpness"], frame["general_sharpness"])
                    for key in ("ranks", "weighted_key_score"):
                        self.assertEqual(embedded[key], frame[key])
                    group = manifest["subject_groups"][frame["subject_group"] - 1]
                    self.assertEqual(embedded["key_weights"], manifest["key_weights"])
                    self.assertEqual(embedded["key_maxima"], group["key_maxima"])
                    self.assertEqual(embedded["subject_group"], frame["subject_group"])
                    self.assertEqual(embedded["subject_group_size"], len(group["frame_ids"]))
                    self.assertEqual(embedded["subject_match"], frame.get("subject_match"))
                    self.assertIn(f"Group {group['id']}/2", exif[270])
                    self.assertEqual(frame["regions"][0]["score"]["count"], len(group["frame_ids"]))
                    self.assertIn("Weighted Key", exif[270])
                    if embedded["frame_id"] == 1:
                        self.assertIn("Weighted Key 100.00 #1/1", exif[270])
                        self.assertEqual(embedded["ranks"]["general_sharpness"], {"rank": 1, "count": 2})
                    self.assertEqual(embedded["scored_count"], 3)
                    self.assertEqual(embedded["burst_size"], 4)
                    self.assertEqual(embedded["source"], frame["source"])
                    self.assertIn("Tenengrad", exif[270])
                    for saved, record in zip(embedded["region_scores"], frame["regions"], strict=True):
                        self.assertEqual(saved["region_id"], record["region_id"])
                        self.assertEqual(saved["label"], record["label"])
                        self.assertNotIn(saved["region_id"], embedded["summary"])
                        for key, value in record["score"].items():
                            self.assertEqual(saved[key], value)
            for name in a.namelist():
                self.assertEqual(a.read(name), b.read(name))
        with patch("tools.score_sharpness.score_burst", side_effect=AssertionError):
            for invalid in (self.out, self.base / "photo.jpg"):
                self.assertEqual(self.run_cli(score, "--previews", invalid)[0], 1)
        self.assertEqual(self.run_cli(score, "--previews")[0], 0)
        self.assertTrue((self.base / "photos_score_previews" / "burst_0001.zip").exists())

    def test_optional_png_preserves_pixels_and_default_jpeg_has_same_profile_and_exif(self):
        src = self.root / "c.jpg"
        exif = Image.Exif()
        exif[274], exif[315] = 6, "test author"
        exif[271], exif[272], exif[305] = "Test", "Camera", "Original editor"
        exif[270] = "old caption"
        exif[34853] = {1: "N", 2: tuple(TiffImagePlugin.IFDRational(v, 1) for v in (30, 15, 0))}
        exif[34665] = {
            37510: b"ASCII\0\0\0private note", 36867: "2026:12:29 13:14:15", 37521: "125",
            33434: TiffImagePlugin.IFDRational(1, 1000), 33437: TiffImagePlugin.IFDRational(63, 10),
            34855: 400, 37386: TiffImagePlugin.IFDRational(330, 1), 42036: "Test lens",
            37500: b"maker-data", 40962: 1200, 40963: 2048, 40965: {1: "R98", 2: b"0100"},
        }
        image = Image.effect_noise((1200, 2048), 40).convert("RGB")
        image.save(src, quality=94, exif=exif, icc_profile=b"test-profile", xmp=b"<private-note/>")
        original = src.read_bytes()
        self.request.write_text(json.dumps({"burst_id": 1, "regions": [
            {"frame_id": 3, "region_id": "body", "box": [660, 350, 1380, 910]},
        ]}))
        output = self.base / "for-review"
        with patch.object(Image.Image, "thumbnail", side_effect=AssertionError):
            code, _, err = self.run_cli(score, "--previews", output, "--format", "png")
        self.assertEqual(code, 0, err)
        self.assertEqual(original, src.read_bytes())
        self.assertEqual(sorted(p.name for p in output.iterdir()), ["c.png", "manifest.json"])
        manifest = json.loads((output / "manifest.json").read_bytes())
        self.assertEqual(manifest["format"], "PNG")
        self.assertNotIn("jpeg_quality", manifest)
        default = self.base / "jpeg"
        self.assertEqual(self.run_cli(score, "--previews", default)[0], 0)
        with Image.open(src) as source, Image.open(output / "c.png") as result:
            native = ImageOps.exif_transpose(source)
            self.assertEqual(result.format, "PNG")
            with Image.open(default / "c.jpg") as jpeg:
                self.assertEqual(jpeg.format, "JPEG")
                self.assertEqual(jpeg.size, result.size)
                self.assertEqual(jpeg.info["icc_profile"], result.info["icc_profile"])
                self.assertEqual(jpeg.info["exif"], result.info["exif"])
                self.assertEqual(jpeg.info["xmp"], result.info["xmp"])
                self.assertNotIn(b"private-note", result.info["xmp"])
            self.assertEqual(result.size, (2048, 1200))
            self.assertEqual(result.info["icc_profile"], b"test-profile")
            self.assertEqual(result.getexif()[274], 1)
            restored = result.getexif()
            for tag in (271, 272, 305, 315):
                self.assertEqual(restored[tag], exif[tag])
            self.assertEqual(restored.get_ifd(34853), source.getexif().get_ifd(34853))
            capture = restored.get_ifd(34665)
            for tag in (36867, 37521, 33434, 33437, 34855, 37386, 42036, 37500):
                self.assertEqual(capture[tag], exif[34665][tag])
            self.assertEqual((capture[40962], capture[40963]), result.size)
            self.assertEqual(restored.get_ifd(40965), {1: "R98", 2: b"0100"})
            self.assertNotIn(b"old caption", result.info["exif"])
            self.assertNotIn(b"private note", result.info["exif"])
            self.assertIn("Key --", result.getexif()[270])
            # Text, leaders and contours lie outside these test patches.
            for box in ((50, 900, 510, 1190), (800, 500, 1250, 790)):
                self.assertIsNone(ImageChops.difference(native.crop(box), result.crop(box)).getbbox())
            self.assertIsNotNone(ImageChops.difference(native, result).getbbox())
        self.assertEqual(self.run_cli(score, "--previews", output)[0], 1)

    def test_xmp_reader_handles_xml_sensitive_text_and_keeps_comments_short(self):
        reason = '左桨 <贴边> & 反光 "较轻"。\n复查 ]]> 右侧。'
        scores = score_burst(self.root, self.groups, 1, self.regions)
        scores["frames"][-1].update(aesthetic_score=77, aesthetic_reason=reason)
        report = self.base / "review.json"
        report.write_text(json.dumps(scores))
        for fmt in ("jpeg", "png"):
            folder = self.base / fmt
            code, _, error = self.run_cli(render, "--scores", report, "-o", folder, "--format", fmt)
            self.assertEqual(code, 0, error)
            path = folder / ("c.jpg" if fmt == "jpeg" else "c.png")
            with Image.open(path) as saved:
                self.assertIn("左桨 &lt;贴边&gt; &amp;".encode(), saved.info["xmp"])
                comment = saved.getexif().get_ifd(34665)[37510][8:].decode("utf-16be")
                self.assertEqual(comment.splitlines()[1], " ".join(reason.split()))
                self.assertNotIn("region_scores", comment)
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(read_scores([str(path)]), 0)
            record = json.loads(output.getvalue())
            self.assertEqual(record["aesthetic_reason"], reason)
            self.assertEqual(record["summary"], comment)

    def test_reader_requires_one_namespaced_xmp_record(self):
        photo = self.base / "missing.jpg"
        exif = Image.Exif()
        exif[34665] = {37510: b'ASCII\0\0\0{"schema":"ai_culling_scores_v1"}'}
        Image.new("RGB", (16, 16)).save(photo, exif=exif)
        with redirect_stderr(io.StringIO()) as error:
            self.assertEqual(read_scores([str(photo)]), 1)
        self.assertIn("XMP", error.getvalue())
        with Image.open(photo) as saved:
            for contents in (b"<broken", b"<Scores>{}</Scores>", b"<Scores xmlns='urn:other'/>",
                             b"<Scores xmlns='urn:ai-culling:scores:1.0/'>bad</Scores>",
                             b"<Scores xmlns='urn:ai-culling:scores:1.0/'>{}</Scores>",
                             b"<r xmlns='urn:ai-culling:scores:1.0/'><Scores/><Scores/></r>"):
                saved.info["xmp"] = contents
                with self.subTest(xmp=contents), self.assertRaises(ValueError):
                    read_score_metadata(saved)

    def test_oversize_xmp_rejected_before_publish_and_png_recovers_details(self):
        scores = score_burst(self.root, self.groups, 1, self.regions)
        # Literal ampersands are escaped in XML, independently of the EXIF limit.
        reason = "&" * 14000
        scores["frames"][-1].update(aesthetic_score=40, aesthetic_reason=reason)
        report = self.base / "large.json"
        report.write_text(json.dumps(scores))
        args = ("--scores", report, "-o", self.out)
        code, _, error = self.run_cli(render, *args)
        self.assertEqual(code, 1)
        self.assertIn("XMP", error)
        self.assertIn("--format png", error)
        self.assertFalse(self.out.exists())
        self.assertEqual(self.run_cli(render, *args, "--format", "png")[0], 0)
        with ZipFile(self.out) as z, Image.open(io.BytesIO(z.read("c.png"))) as image:
            self.assertEqual(read_score_metadata(image)["aesthetic_reason"], reason)
            self.assertIn(reason, bytes(image.getexif()[40092]).decode("utf-16le"))

    def test_oversize_jpeg_exif_rejects_partial_export_and_png_keeps_everything(self):
        scores = score_burst(self.root, self.groups, 1, self.regions)
        reason = "说明" * 10000  # Exceeds APP1 even with two bytes per Chinese character.
        scores["frames"][-1].update(aesthetic_score=80, aesthetic_reason=reason)
        report = self.base / "long.json"
        report.write_text(json.dumps(scores))
        args = ("--scores", report, "-o", self.out)
        code, _, error = self.run_cli(render, *args)
        self.assertEqual(code, 1)
        self.assertIn("--format png", error)
        self.assertFalse(self.out.exists())
        self.assertEqual(self.run_cli(render, *args, "--format", "png")[0], 0)
        with ZipFile(self.out) as z, Image.open(io.BytesIO(z.read("c.png"))) as image:
            raw = image.getexif().get_ifd(34665)[37510]
            payload = read_score_metadata(image)
            self.assertEqual(raw, b"UNICODE\0" + payload["summary"].encode("utf-16be"))
            self.assertEqual(payload["aesthetic_reason"], reason)
            self.assertTrue(bytes(image.getexif()[40092]).decode("utf-16le").startswith(
                f"美学 80/100 #1/1\n{reason}\n"))

    def test_weighted_request_and_saved_legacy_scores_agree(self):
        regions = self.regions + [
            {"frame_id": n, "region_id": "edge", "region_type": "key", "box": [435, 240, 455, 290]}
            for n in (1, 2, 3)
        ]
        legacy = score_burst(self.root, self.groups, 1, regions, min_subject_similarity=None)
        del legacy["key_weights"], legacy["key_maxima"]
        for f in legacy["frames"]:
            del f["weighted_key_score"], f["ranks"]
        report = self.base / "old.json"
        report.write_text(json.dumps(legacy))
        self.request.write_text(json.dumps({"burst_id": 1, "regions": regions,
                                            "key_weights": {"编号": 3, "edge": 1}}))
        code, data, err = self.run_cli(score, "--no-subject-split")
        self.assertEqual(code, 0, err)
        actual = json.loads(data)
        self.assertEqual(actual["key_weights"], {"编号": .75, "edge": .25})
        with patch("ai_culling.regions._read_frame", side_effect=AssertionError):
            code, _, err = self.run_cli(render, "--scores", report, "-o", self.out)
        self.assertEqual(code, 0, err)
        with ZipFile(self.out) as z:
            meta = json.loads(z.read("manifest.json"))
            self.assertEqual(meta["key_weights"], actual["key_weights"])
            for row, expected in zip(meta["frames"], actual["frames"], strict=True):
                self.assertEqual(row["ranks"], expected["ranks"])
                self.assertEqual(row["weighted_key_score"], expected["weighted_key_score"])

    def test_native_folder_not_published_after_late_failure(self):
        result = score_burst(self.root, self.groups, 1, self.regions)
        result["frames"][-1]["region_scores"][0]["pixels"] += 1
        path = self.base / "invalid.json"
        path.write_text(json.dumps(result))
        output = self.base / "unfinished"
        self.assertEqual(self.run_cli(render, "--scores", path, "-o", output)[0], 1)
        self.assertFalse(output.exists())
        self.assertFalse(list(self.base.glob(".culling-*")))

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
