"""Offline checks use known binary masks. No weights, GPU or sample photos needed."""

import io
import json
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from zipfile import ZipFile

import numpy as np
from PIL import Image, ImageOps

from ai_culling.crops import get_burst_crops
from ai_culling.region_previews import get_region_previews
from ai_culling.regions import get_region_frames, read_region_request
from ai_culling.sam31 import Sam31
from ai_culling.segmentation import _refine_mask, plan_regions, write_masks
from ai_culling.sharpness import score_burst
from tests.test_crops import make_photo
from tools.segment_regions import main


class SegmentationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.groups = [["鸟乙.jpg", "鸟甲.jpg"]]
        for name in self.groups[0]:
            make_photo(self.root / name, orientation=6)
        (self.root / "burst_list.txt").write_text("鸟乙.jpg\n鸟甲.jpg\n", encoding="utf-8")
        self.seed = {"frame_id": 1, "source": "鸟乙.jpg", "region_id": "body",
                     "preview_size": [30, 50], "sam31": {"box": [5, 10, 25, 30],
                                                       "padding": 0.25, "track_to": 2}}
        self.key = {"frame_id": 1, "region_id": "eye", "region_type": "key",
                    "union": [{"box": [20, 30, 30, 40]},
                              {"polygon": [[10, 40], [19, 40], [19, 49], [10, 49]],
                               "holes": [[[12, 42], [14, 42], [14, 44], [12, 44]]]}]}
        self.out = self.root / "masks.zip"

    def plan(self, *items):
        return plan_regions(self.root, self.groups, 1, list(items or [self.seed, self.key]))

    def run_cli(self, *args):
        path = self.root / "request.json"
        path.write_text(json.dumps({"burst_id": 1, "regions": [self.seed, self.key]}))
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main([str(self.root), "--request", str(path), *map(str, args)])
        return code, out.getvalue(), err.getvalue()

    def test_upright_preview_box_and_tracking_in_manifest_order(self):
        [job], direct = self.plan()
        self.assertEqual(job.sources, self.groups[0])
        self.assertEqual(job.oriented_size, (60, 100))
        self.assertEqual(job.crop_box, (0, 10, 60, 70))
        self.assertEqual(job.prompt["boxes_xywh"], [[1/6, 1/6, 2/3, 2/3]])
        self.assertEqual(direct, [dict(self.key, source="鸟乙.jpg")])

    def test_foreground_background_key_points_in_explicit_crop(self):
        points = {"points": [[5, 10, 1], [14, 19, 0]], "crop_box": [5, 10, 15, 20]}
        seed = dict(self.seed, region_type="key", sam31=points)
        [job], _ = self.plan(seed)
        self.assertEqual(job.crop_box, (10, 20, 30, 40))
        self.assertEqual(job.prompt["points"], [[0.05, 0.05], [0.95, 0.95]])
        self.assertEqual(job.prompt["point_labels"], [1, 0])
        direct = {"frame_id": 1, "region_id": "all", "box": [0, 0, 60, 100]}
        write_masks(self.out, self.root, 1, *self.plan(seed, direct),
                    lambda *args: [Image.new("1", (20, 20), 1)])
        result = score_burst(self.root, self.groups, **read_region_request(self.out))["frames"][0]
        self.assertEqual(result["key_sharpness"]["pixels"], 400)
        self.assertEqual(result["general_sharpness"]["pixels"], 6000)

    def test_refinement_only_adds_foreground_and_preserves_large_openings(self):
        [job], _ = self.plan()
        mask = np.zeros((380, 420), bool)
        mask[30:350, 30:390] = True
        mask[75:85, 75:85] = False  # small lettering
        mask[120:170, 195:245] = False  # real opening
        mask[8, 210] = True  # detached fine detail
        refined, settings = _refine_mask(Image.fromarray(mask), job)
        self.assertEqual(settings, {"fill_hole_area": int(mask.sum()) // 1000, "dilate_px": 1})
        self.assertEqual(refined.mode, "1")
        new = np.asarray(refined)
        self.assertTrue(new[mask].all())
        self.assertTrue(new[75:85, 75:85].all())
        self.assertFalse(new[120:170, 195:245].any())
        self.assertTrue(new[29, 150])
        self.assertFalse(new[28, 150])

    def test_small_holes_exclude_every_border_and_diagonally_connected_gaps(self):
        spec = {"box": [0, 0, 30, 50], "fill_hole_area": 4, "dilate_px": 0}
        [job], _ = self.plan(dict(self.seed, sam31=spec))
        mask = np.ones((10, 12), bool)
        mask[0, 0] = mask[1, 1] = mask[9, 6] = mask[4, 0] = mask[5, 11] = False
        mask[4:6, 4:6] = False
        expected = mask.copy()
        expected[4:6, 4:6] = True
        new, _ = _refine_mask(Image.fromarray(mask), job)
        np.testing.assert_array_equal(new, expected)

    def test_per_region_options_are_applied_once_before_packaging(self):
        spec = {"points": [[12, 20, 1]], "fill_hole_area": 0}
        body = dict(self.seed, sam31=dict(spec, dilate_px=0))
        eye = dict(self.seed, region_id="eye", region_type="key", sam31=dict(spec, dilate_px=2))
        jobs, direct = self.plan(body, eye)
        mask = Image.new("1", (60, 100))
        mask.paste(1, (20, 30, 40, 50))
        mask.putpixel((28, 37), 0)

        def predict(folder, prompt, count):
            self.assertFalse({"fill_hole_area", "dilate_px"} & prompt.keys())
            return [mask]

        write_masks(self.out, self.root, 1, jobs, direct, predict)
        request = read_region_request(self.out)
        packed = [r["mask"] for r in request["regions"]]
        self.assertEqual([m.metadata["dilate_px"] for m in packed], [0, 2])
        self.assertEqual([m.metadata["fill_hole_area"] for m in packed], [0, 0])
        with Image.open(io.BytesIO(packed[0].png)) as unchanged:
            np.testing.assert_array_equal(unchanged, mask)
        for _ in range(2):
            frame = next(get_region_frames(self.root, self.groups, **request))
            self.assertEqual(frame.masks.bounds, (18, 28, 42, 52))
            self.assertEqual(frame.masks.detail_masks["body"].histogram()[255], 399)
            self.assertEqual(frame.masks.detail_masks["eye"].getpixel((10, 9)), 0)

    def test_invalid_refinement_settings_rejected_before_inference(self):
        for key, value in [("fill_hole_area", -1), ("fill_hole_area", 1.5),
                           ("dilate_px", True), ("dilate_px", 17), ("dilate_px", None)]:
            with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, key):
                self.plan(dict(self.seed, sam31={"box": [0, 0, 15, 15], key: value}))

    def test_sparse_extremities_do_not_rescale_subject_or_change_native_masks(self):
        regions = [dict(self.seed, frame_id=i, source=name,
                        sam31={"box": [0, 0, 30, 50], "padding": 0})
                   for i, name in enumerate(self.groups[0], 1)]
        masks = []
        for top in (0, 22):
            mask = Image.new("1", (60, 100))
            mask.paste(1, (5, 35, 55, 75))
            mask.paste(1, (30, top, 31, 35))
            masks.append(mask)
        jobs, direct = self.plan(*regions)
        self.assertEqual([j.sources for j in jobs], [[name] for name in self.groups[0]])
        write_masks(self.out, self.root, 1, jobs, direct, lambda *_: [masks.pop(0)])
        request = read_region_request(self.out)
        report = score_burst(self.root, self.groups, **request, min_subject_similarity=.8)
        a, b = report["frames"]
        self.assertGreater(b["subject_match"]["shape"], .95)
        self.assertEqual(a["general_sharpness"]["pixels"], 2035)
        self.assertEqual(b["general_sharpness"]["pixels"], 2013)
        self.assertEqual(a["region_scores"][0]["source_box"][1], 0)
        self.assertEqual(b["region_scores"][0]["source_box"][1], 22)

    def test_mixed_bundle_reuses_native_pixels_previews_crops_and_scores(self):
        folders = []

        def predict(folder, prompt, count):
            folders.append(folder)
            self.assertEqual(count, 2)
            self.assertEqual(sorted(p.name for p in folder.iterdir()), ["00000.jpg", "00001.jpg"])
            with Image.open(folder / "00000.jpg") as tile:
                self.assertEqual(tile.size, (30, 30))
                self.assertFalse(tile.getexif())
            for shift in (0, 2):
                mask = Image.new("1", (30, 30))
                mask.paste(1, (5 + shift, 5, 25 + shift, 25))
                mask.paste(0, (10, 10, 15, 15))
                yield mask

        with patch("ai_culling.segmentation.MAX_SIDE", 30):
            self.assertEqual(write_masks(self.out, self.root, 1, *self.plan(), predict,
                                         key_weights={"eye": 5}), 2)
        self.assertFalse(folders[0].exists())
        with ZipFile(self.out) as archive:
            self.assertEqual(set(archive.namelist()),
                             {"regions.json", "masks/0001_0001.png", "masks/0001_0002.png"})
        request = read_region_request(self.out)
        self.assertEqual(request["key_weights"], {"eye": 5})
        frames = list(get_region_frames(self.root, self.groups, **request))
        self.assertEqual([f.source for f in frames], self.groups[0])
        self.assertEqual(frames[0].masks.bounds, (10, 20, 50, 60))
        self.assertEqual(frames[1].masks.bounds, (14, 20, 54, 60))
        self.assertEqual(frames[0].masks.key_outside_general_pixels, 100)
        self.assertEqual(frames[0].masks.detail_masks["body"].histogram()[255], 1500)
        self.assertEqual(frames[0].masks.general_mask.histogram()[255], 1600)
        self.assertEqual(frames[0].masks.key_mask.histogram()[255], 191)
        with Image.open(self.root / "鸟乙.jpg") as photo:
            native = ImageOps.exif_transpose(photo).crop((10, 20, 50, 60))
        self.assertEqual(frames[0].pixels.tobytes(), native.tobytes())
        crop = next(get_burst_crops(self.root, self.groups, **request))
        with Image.open(io.BytesIO(crop.png)) as png:
            self.assertEqual(png.getchannel("A").tobytes(), frames[0].masks.general_mask.tobytes())
        _, records = next(get_region_previews(self.root, self.groups, **request))
        self.assertEqual(len(next(r for r in records if r["region_id"] == "body")["preview_contours"]), 2)
        json.dumps(crop.metadata())
        json.dumps(records)
        scores = score_burst(self.root, self.groups, **request)
        self.assertEqual(scores["key_weights"], {"eye": 1})
        self.assertEqual(scores["frames"][1]["subject_match"]["reference_frame_id"], 1)
        self.assertNotIn("masks/", json.dumps(scores))
        self.assertEqual(scores["frames"][0]["general_sharpness"]["pixels"], 1600)
        self.assertIsNone(scores["frames"][1]["key_sharpness"])
        scored = list(get_region_previews(self.root, self.groups, **request, scores=scores))
        for _, items in scored:
            region = next(r for r in items if r["region_id"] == "body")
            self.assertEqual(region["score"]["count"], 2)
            self.assertEqual(len(region["preview_contours"]), 2)

    def test_invalid_requests_rejected_before_loading_weights(self):
        for spec in ({}, {"points": []}, {"points": [[1, 2, 0]]},
                     {"box": [0, 0, 1, 1], "text": "  "}, {"text": "bird"},
                     {"box": [0, 0, 1, 1], "text": 42}, {"points": [[1, 1, 1]], "text": "bird"},
                     {"points": [[30, 5, 1]]}, {"points": [[1, 1, 1]], "crop_box": [4, 4, 8, 8]},
                     {"box": [0, 0, 5, 5], "points": [[1, 1, 1]]},
                     {"box": [1, 1, 6, 6], "crop_box": [3, 3, 6, 6]},
                     {"box": [0, 0, 5, 5], "padding": -1}, {"track_to": 3},
                     {"box": [1, 2, 3, 4], "tracking": True}, []):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                self.plan(dict(self.seed, sam31=spec))
        for bad in (dict(self.seed, preview_size=[50, 30]), dict(self.seed, box=[1, 1, 3, 4]),
                    dict(self.seed, source="鸟甲.jpg"), self.key):
            with self.assertRaises(ValueError):
                self.plan(bad)
        with self.assertRaisesRegex(ValueError, "重复"):
            self.plan(self.seed, dict(self.key, frame_id=2, region_id="body"))
        make_photo(self.root / "鸟甲.jpg")
        with self.assertRaisesRegex(ValueError, "尺寸"):
            self.plan()

    def test_wrong_source_or_size_cannot_reuse_masks(self):
        write_masks(self.out, self.root, 1, *self.plan(),
                    lambda *args: [Image.new("1", (60, 60), 1)] * 2)
        request = read_region_request(self.out)
        with self.assertRaisesRegex(ValueError, "source"):
            score_burst(self.root, [self.groups[0][::-1]], **request)
        invalid = read_region_request(self.out)
        packed = next(r["mask"] for r in invalid["regions"] if "mask" in r)
        packed.metadata["mask_size"] = [59, 60]
        with self.assertRaisesRegex(ValueError, "尺寸"):
            score_burst(self.root, self.groups, **invalid)
        make_photo(self.root / "鸟甲.jpg")
        with self.assertRaisesRegex(ValueError, "尺寸"):
            score_burst(self.root, self.groups, **request)

    def test_missing_empty_or_invalid_masks_leave_no_archive(self):
        good = Image.new("1", (60, 60), 1)
        for masks in ([good], [good] * 3, [good, Image.new("1", (60, 60))],
                      [good, Image.new("L", (60, 60), 255)], [Image.new("1", (1, 1), 1)]):
            with self.assertRaises(ValueError):
                write_masks(self.out, self.root, 1, *self.plan(), lambda *args: masks)
            self.assertFalse(self.out.exists())

    def test_cannot_use_unresolved_prompt_or_arbitrary_file(self):
        with self.assertRaisesRegex(ValueError, "segment_regions"):
            score_burst(self.root, self.groups, 1, [self.seed])
        with self.assertRaises(ValueError):
            score_burst(self.root, self.groups, 1, [dict(self.key, mask={"file": "x"})])
        with ZipFile(self.out, "w") as z:
            z.writestr("regions.json", json.dumps({"burst_id": 1, "regions": [
                {"frame_id": 1, "source": "鸟乙.jpg", "region_id": "body",
                 "mask": {"file": str(self.root / "鸟乙.jpg")}}
            ]}))
        with self.assertRaisesRegex(ValueError, "缺少文件"):
            read_region_request(self.out)

    def test_cli_plan_no_model_and_output_protection(self):
        with patch("ai_culling.sam31.Sam31") as model:
            code, data, _ = self.run_cli("--plan")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(data)["jobs"][0]["sources"], self.groups[0])
            model.assert_not_called()
            model.return_value.return_value = [Image.new("1", (60, 60), 1)] * 2
            self.assertEqual(self.run_cli("-o", self.out)[0], 0)
            original = self.out.read_bytes()
            self.assertEqual(self.run_cli("-o", self.out)[0], 1)
            model.assert_called_once()
            self.assertEqual(self.out.read_bytes(), original)

    def test_missing_checkpoint_does_not_fetch_or_substitute(self):
        with patch.dict("os.environ", {"SAM31_CHECKPOINT": ""}):
            code, _, err = self.run_cli("-o", self.out)
        self.assertEqual(code, 1)
        self.assertIn("--checkpoint", err)
        self.assertFalse(self.out.exists())


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        weight = self.folder / "sam3.1_multiplex.pt"
        weight.touch()
        builder = Mock()
        torch = Mock()
        torch.inference_mode.return_value = torch.autocast.return_value = nullcontext()
        torch.tensor.side_effect = lambda data, dtype: np.array(data)
        with patch.dict("sys.modules", {"torch": torch, "sam3": Mock(), "sam3.model_builder": builder}):
            self.predict = Sam31(weight)
        self.assertEqual(builder.build_sam3_predictor.call_args.kwargs["version"], "sam3.1")
        self.model = builder.build_sam3_predictor.return_value.model
        self.left = np.zeros((10, 20), dtype=bool)
        self.left[:, :10] = True
        self.right = ~self.left
        self.prompt = {"boxes_xywh": [[0.5, 0, 0.5, 1]], "box_labels": [1]}
        self.first = {"out_obj_ids": [3, 8], "out_binary_masks": [self.left, self.right]}
        self.model.add_prompt.return_value = (0, self.first)

    def test_select_by_overlap_then_by_object_id_across_frames(self):
        self.model.propagate_in_video.return_value = [
            (0, self.first), (1, {"out_obj_ids": [8, 3], "out_binary_masks": [self.left, self.right]})
        ]
        results = self.predict(self.folder, self.prompt, 2)
        self.assertTrue(np.array_equal(results[0], self.right))
        self.assertTrue(np.array_equal(results[1], self.left))
        self.model.reset_state.assert_called_once_with(self.model.init_state.return_value)

    def test_text_detector_uses_box_only_to_choose_one_candidate(self):
        [result] = self.predict(self.folder, dict(self.prompt, text_str="helicopter"), 1)
        self.assertTrue(np.array_equal(result, self.right))
        self.model.add_prompt.assert_called_once_with(
            inference_state=self.model.init_state.return_value, frame_idx=0, text_str="helicopter")
        self.model.propagate_in_video.assert_not_called()

    def test_text_no_overlap_uses_only_one_fresh_corner_retry(self):
        self.model.init_state.side_effect = [{}, {}]
        self.model.add_prompt.side_effect = [
            (0, {"out_obj_ids": [9], "out_binary_masks": [self.left]}),
            (0, {"out_obj_ids": [1], "out_binary_masks": [self.right]}),
        ]
        [result] = self.predict(self.folder, dict(self.prompt, text_str="helicopter"), 1)
        self.assertTrue(np.array_equal(result, self.right))
        self.assertEqual(self.model.add_prompt.call_count, 2)
        retry = self.model.add_prompt.call_args.kwargs
        self.assertNotIn("text_str", retry)
        self.assertNotIn("boxes_xywh", retry)
        np.testing.assert_array_equal(retry["point_labels"], [2, 3])
        self.assertEqual(self.model.reset_state.call_count, 2)

    def test_single_point_prompt_does_not_propagate(self):
        self.model.init_state.return_value = {}
        self.model.add_prompt.return_value = (0, {"out_obj_ids": [1], "out_binary_masks": [self.left]})
        [result] = self.predict(self.folder, {"points": [[0.2, 0.3]], "point_labels": [1],
                                            "obj_id": 1, "rel_coordinates": True}, 1)
        self.assertTrue(np.array_equal(result, self.left))
        self.assertEqual(self.model.init_state.return_value["cached_frame_outputs"], {0: {}})
        self.model.propagate_in_video.assert_not_called()

    def test_empty_exemplar_retries_same_box_as_corners_in_fresh_state(self):
        first, second = {"session": 1}, {"session": 2}
        self.model.init_state.side_effect = [first, second]
        self.model.add_prompt.side_effect = [
            (0, {"out_obj_ids": [], "out_binary_masks": np.zeros((0, 10, 20), bool)}),
            (0, {"out_obj_ids": [1], "out_binary_masks": [self.right]}),
        ]
        [result] = self.predict(self.folder, self.prompt, 1)
        self.assertTrue(np.array_equal(result, self.right))
        retry = self.model.add_prompt.call_args.kwargs
        self.assertNotIn("boxes_xywh", retry)
        self.assertIs(retry["inference_state"], second)
        self.assertTrue(retry["rel_coordinates"])
        np.testing.assert_array_equal(retry["points"], [[.5, 0], [1, 1]])
        np.testing.assert_array_equal(retry["point_labels"], [2, 3])
        self.assertEqual([c.args[0] for c in self.model.reset_state.call_args_list], [first, second])
        self.model.propagate_in_video.assert_not_called()

    def test_model_errors_do_not_trigger_box_retry_or_leak_state(self):
        self.model.add_prompt.side_effect = RuntimeError("CUDA error")
        with self.assertRaisesRegex(RuntimeError, "CUDA error"):
            self.predict(self.folder, self.prompt, 1)
        self.model.add_prompt.assert_called_once()
        self.model.reset_state.assert_called_once()

    def test_windows_attention_override_is_scoped_to_sam_decoder(self):
        torch = self.predict.torch
        torch.backends.cuda.is_flash_attention_available.return_value = False
        decoder = Mock()
        original = decoder.sdpa_kernel
        backend = decoder.SDPBackend

        def prompt(**kwargs):
            decoder.sdpa_kernel(backend.FLASH_ATTENTION)
            original.assert_called_once_with([backend.EFFICIENT_ATTENTION, backend.MATH])
            return 0, self.first

        self.model.add_prompt.side_effect = prompt
        with patch.dict("sys.modules", {"sam3.model": Mock(decoder=decoder)}):
            self.predict(self.folder, self.prompt, 1)
        self.assertIs(decoder.sdpa_kernel, original)

    def test_missing_target_never_switches_to_another_object(self):
        self.model.propagate_in_video.return_value = [
            (1, {"out_obj_ids": [3], "out_binary_masks": [self.right]})
        ]
        with self.assertRaisesRegex(ValueError, "丢失主体"):
            self.predict(self.folder, self.prompt, 2)
        self.model.reset_state.assert_called_once()

    def test_non_overlapping_or_missing_results_fail(self):
        self.model.add_prompt.return_value = (0, {"out_obj_ids": [3], "out_binary_masks": [self.left]})
        with self.assertRaisesRegex(ValueError, "重叠"):
            self.predict(self.folder, self.prompt, 1)
        self.model.add_prompt.return_value = (0, self.first)
        self.model.propagate_in_video.return_value = [(0, self.first)]
        with self.assertRaisesRegex(ValueError, "不完整"):
            self.predict(self.folder, self.prompt, 2)
