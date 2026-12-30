import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image, ImageDraw

from ai_culling.final_groups import finalize_groups
from ai_culling.manifest import group_name, new_batch_id, read_batch_id, read_bursts, write_bursts
from ai_culling.score_metadata import read_score_metadata
from tools.burst_list import main as generate
from tools.finalize_groups import main as finalize
from tools.get_region_previews import main as render
from tools.score_sharpness import main as score


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


class FinalGroupsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "burst_list.txt"
        self.batch = "261230-034"
        self.dest = self.root / "final"

    def cli(self, command, *args, code=0):
        with redirect_stderr(io.StringIO()) as err, redirect_stdout(io.StringIO()):
            actual = command(list(map(str, args)))
        self.assertEqual(actual, code, err.getvalue())

    def test_short_names_and_legacy_batch_identity(self):
        with patch("ai_culling.manifest.secrets.randbelow", return_value=7) as random:
            self.assertRegex(new_batch_id(), r"^[0-9]{6}-007$")
            random.assert_called_once_with(1000)
        self.assertEqual(group_name("20261230-001234", 4), "261230-234-0004")
        self.assertEqual(group_name("240229-000", 10000), "240229-000-10000")
        for bad in ("261330-100", "260229-000", "261230-12", "20261230-123", "../230-123"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                group_name(bad, 1)
        write_bursts(self.source, [["a.jpg"]], batch_id="20261230-001234")
        self.assertEqual(read_batch_id(self.source), "20261230-001234")
        with self.assertRaisesRegex(ValueError, "其他批次"):
            finalize_groups([["a.jpg"]], [{"method": "masked_sharpness_v1", "burst_id": 1,
                                            "batch_id": "20261230-101234"}], read_batch_id(self.source))

    def test_batch_created_once_and_inherited_after_manual_and_subject_splits(self):
        for name in ("a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg"):
            Image.new("RGB", (800, 500), "gray").save(self.root / name)
        with patch("tools.burst_list.new_batch_id", return_value=self.batch):
            self.cli(generate, "generate", self.root, "--max-interval", 1, "--max-frames", 10,
                     "--no-similarity")
        self.assertEqual(read_batch_id(self.source), self.batch)
        self.source.write_text("a.jpg\nb.jpg\n\nc.jpg\n\nd.jpg\ne.jpg\n", encoding="utf-8")
        original = self.source.read_bytes()
        for i in (1, 3):
            req = {"burst_id": i, "regions": [
                {"frame_id": k, "region_id": "body", "box": [300, 220, 450, 360]} for k in (1, 2)
            ]}
            path = self.root / f"request{i}.json"
            path.write_text(json.dumps(req))
            self.cli(score, self.root, "--request", path, "--min-subject-similarity", int(i == 1),
                     "--refined-list", self.root / f"refined{i}.txt", "-o", self.root / f"{i}.json")
            self.assertEqual(read_batch_id(self.root / f"refined{i}.txt"), self.batch)
            self.assertNotIn("group_name", read(self.root / f"{i}.json")["frames"][0])
        args = [self.root, "--scores", self.root / "3.json", self.root / "1.json",
                "--previews", self.root / "request1.json", self.root / "request3.json", "-o", self.dest]
        with patch("tools.finalize_groups.new_batch_id", side_effect=AssertionError), \
             patch("ai_culling.regions._read_frame", side_effect=AssertionError), \
             patch.object(ImageDraw.ImageDraw, "text", autospec=True, side_effect=ImageDraw.ImageDraw.text) as draw:
            self.cli(finalize, *args)
        labels = [call.args[2] for call in draw.call_args_list]
        ordered = [f"{self.batch}-{n:04d}" for n in range(1, 5)]
        self.assertEqual([t for t in labels if t.startswith(self.batch)], [*ordered[:2], ordered[3], ordered[3]])
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(read_bursts(self.dest / "burst_list.txt"),
                         [["a.jpg"], ["b.jpg"], ["c.jpg"], ["d.jpg", "e.jpg"]])
        self.assertEqual([g["group_name"] for g in read(self.dest / "final_groups.json")["groups"]], ordered)
        self.assertEqual(sorted(d.name for d in self.dest.iterdir() if d.is_dir()),
                         [ordered[0], ordered[1], ordered[3]])
        for label, photos in zip((ordered[0], ordered[1], ordered[3]),
                                 (["a.jpg"], ["b.jpg"], ["d.jpg", "e.jpg"]), strict=True):
            self.assertEqual(sorted(p.name for p in (self.dest / label).iterdir()), photos)
        self.cli(finalize, *args, code=1)
        for i, ids in ((1, [1, 2]), (3, [4, 4])):
            report = self.dest / f"scores_{i:04d}.json"
            manifest_file = f"manifest_{i:04d}.json"
            manifest = read(self.dest / manifest_file)
            self.assertEqual(manifest["batch_id"], self.batch)
            for serial, frame, row in zip(ids, manifest["frames"], read(report)["frames"], strict=True):
                self.assertEqual(Path(frame["preview"]).parent.name, ordered[serial - 1])
                with Image.open(self.dest / frame["preview"]) as im:
                    self.assertEqual(im.format, "JPEG")
                    exif = im.getexif()
                    payload = read_score_metadata(im)
                    for record in (frame, row, payload):
                        self.assertEqual(record["final_group_id"], serial)
                        self.assertEqual(record["group_name"], ordered[serial - 1])
                    self.assertIn(row["group_name"], exif[270])
                    self.assertIn(row["group_name"], bytes(exif[40092]).decode("utf-16le"))
                    self.assertEqual(payload["final_group_size"], ids.count(serial))
                    self.assertEqual(payload["final_scored_count"], ids.count(serial))
                    self.assertEqual(payload["burst_id"], i)
            copy = self.root / f"again{i}"
            self.cli(render, self.root, "--request", self.root / f"request{i}.json", "--scores", report,
                     "-o", copy)
            self.assertEqual(read(copy / manifest_file), manifest)
            for frame in manifest["frames"]:
                name = frame["preview"]
                self.assertEqual((self.dest / name).read_bytes(), (copy / name).read_bytes())

        lossless = self.root / "png"
        self.cli(finalize, *args[:-1], lossless, "--format", "png")
        self.assertEqual(read(lossless / "scores_0001.json"), read(self.dest / "scores_0001.json"))
        self.assertEqual(read(lossless / "final_groups.json"), read(self.dest / "final_groups.json"))
        for frame in read(lossless / "manifest_0001.json")["frames"]:
            png = Path(frame["preview"])
            with Image.open(lossless / png) as img, Image.open(self.dest / png.with_suffix(".jpg")) as jpg:
                self.assertEqual(img.format, "PNG")
                self.assertEqual(img.info["exif"], jpg.info["exif"])
        small = self.root / "small"
        self.cli(finalize, *args[:-1], small, "--max-side", 400)
        for row in read(small / "manifest_0001.json")["frames"]:
            with Image.open(small / row["preview"]) as im:
                self.assertEqual((im.format, im.size), ("JPEG", (400, 250)))
                self.assertFalse(im.getexif())

    def test_partial_scores_preserve_gaps_repeated_paths_and_input(self):
        groups = [["same.jpg"] * 5, ["same.jpg"]]
        report = {"method": "masked_sharpness_v1", "burst_id": 1, "subject_split": {"count": 2},
                  "frames": [{"frame_id": n, "source": "same.jpg", "subject_group": n // 2,
                              "region_scores": [], "general_sharpness": None, "key_sharpness": None}
                             for n in (2, 4)]}
        original = deepcopy(report)
        index, named = finalize_groups(groups, [report], self.batch)
        self.assertEqual(report, original)
        self.assertEqual([g["final_group_size"] for g in index], [3, 2, 1])
        self.assertEqual([r["final_group_id"] for r in named[1]["frames"]], [1, 2])
        for bad in ([report, report], [dict(report, batch_id="261230-010")],
                    [dict(report, frames=report["frames"][::-1])], [dict(report, burst_id=3)],
                    [dict(report, subject_groups=[{"frame_ids": [2, 4]}])],
                    [dict(report, subject_split={"count": 4})]):
            with self.assertRaises(ValueError):
                finalize_groups(groups, bad, self.batch)

    def test_old_list_bad_report_or_failed_render_leaves_no_output(self):
        write_bursts(self.source, [["a.jpg"]])
        self.assertIsNone(read_batch_id(self.source))
        scores = self.root / "scores.json"
        request = self.root / "request.json"
        request.write_text(json.dumps({"burst_id": 1, "regions": []}))
        row = {"source": "other.jpg", "frame_id": 1, "region_scores": [],
               "general_sharpness": None, "key_sharpness": None}
        args = [self.root, "--scores", scores, "-o", self.dest]
        for name in ("other.jpg", "a.jpg"):
            row["source"] = name
            scores.write_text(json.dumps({"method": "masked_sharpness_v1", "burst_id": 1, "frames": [row]}))
            self.cli(finalize, *args, "--previews", request, code=1)
            self.assertFalse(self.dest.exists())
        self.cli(finalize, *args)
        self.assertRegex(read(self.dest / "scores_0001.json")["frames"][0]["group_name"],
                         r"^[0-9]{6}-[0-9]{3}-0001$")
        self.assertIsNone(read_batch_id(self.source))

        # A named score report can carry the batch even if the original list predates sidecars.
        copy = self.root / "copy"
        report = self.dest / "scores_0001.json"
        self.cli(finalize, self.root, "--scores", report, "-o", copy)
        self.assertEqual(read(copy / "scores_0001.json"), read(report))

    def test_existing_batch_file_protected(self):
        meta = self.source.with_suffix(".batch.json")
        meta.write_text("keep")
        with self.assertRaises(FileExistsError):
            write_bursts(self.source, [["a.jpg"]], batch_id=self.batch)
        self.assertFalse(self.source.exists())
        self.assertEqual(meta.read_text(), "keep")
