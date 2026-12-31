"""Regression checks for recommendation budgets and exact score label placement."""

import unittest

import numpy as np
from PIL import Image

from ai_culling.region_previews import _label_subject
from ai_culling.score_labels import _label_origin
from ai_culling.selections import DEFAULT_PICK, DEFAULT_RESERVE, policy, quota


class SelectionTests(unittest.TestCase):
    def test_cumulative_rounding(self):
        ratios = policy(DEFAULT_PICK, DEFAULT_RESERVE)
        for n, expected in [(1, (0, 0, 0)), (2, (1, 0, 0)), (4, (1, 0, 1)), (5, (1, 1, 1)),
                            (8, (1, 1, 2)), (12, (1, 2, 3)), (14, (1, 3, 3)), (20, (1, 4, 5))]:
            self.assertEqual(tuple(quota(n, ratios).values()), expected)
        self.assertEqual(quota(100, policy(0.07, 0.07)), dict(pick=1, alt=6, reserve=0))
        self.assertEqual(quota(2, policy(1, 1)), dict(pick=1, alt=1, reserve=0))
        for a, b in ((True, 1), (0, 1), (1, 0.3), (0.5, 1.1), (float("nan"), 1), (0.1, float("inf"))):
            with self.assertRaises(ValueError):
                policy(a, b)

    def test_display_protects_original_subject_and_keys_without_filling_holes(self):
        records = [dict(region_id="subject", region_type="general", source_box=(0, 0, 9, 6)),
                   dict(region_id="gear", region_type="key", source_box=(8, 2, 12, 4)),
                   dict(region_id="rotor", region_type="exclude", source_box=(0, 0, 12, 2))]
        mask = Image.new("L", (9, 6), 255)
        mask.paste(0, (1, 2, 6, 5))
        for scale in (1, 2):
            size = (12 * scale, 6 * scale)
            union = _label_subject(size, (12, 6), records, {"subject": mask})
            self.assertEqual(union.sum(), (9 * 6 - 5 * 3 + 3 * 2) * scale ** 2)
            self.assertEqual(union[0, 0], 1)
            self.assertEqual(union[0, -1], 0)
            self.assertEqual(union[2 * scale, -1], 1)
            self.assertEqual(union[3 * scale, 4 * scale], 0)

    def test_distant_exact_fit_and_minimum_overlap(self):
        # The only opening touches two picture edges and is several search tiles away.
        subject = np.ones((335, 790), np.uint8)
        subject[-15:, -32:] = 0
        self.assertEqual(_label_origin(subject, 32, 15, [], (10, 20)), (758, 320))
        subject[-1, -1] = 1
        self.assertEqual(_label_origin(subject, 32, 15, [], (10, 20)), (758, 320))
        # No other clear site. Relax the optional margin but keep label separation.
        subject[-1, -1] = 0
        self.assertEqual(_label_origin(subject, 32, 15, [(0, 0, 758, 335)], (4, 5), 6), (758, 320))

    def test_matches_exhaustive_pixel_search(self):
        rng = np.random.default_rng(45)
        for shape, size in [((26, 34), (6, 4)), ((278, 35), (8, 7)), ((36, 519), (11, 5))]:
            h, w = shape
            width, height = size
            occupied = [(7, 2, 14, 8), (w - 20, h - 19, w, h)]
            for probability in (0, .08, .9, 1):
                mask = (rng.random(shape) < probability).astype(np.uint8)
                center = (w - 8, h - 10)

                def cost(x, y):
                    overlap = int(mask[y:y + height, x:x + width].sum())
                    distance = (x + width // 2 - center[0]) ** 2 + (y + height // 2 - center[1]) ** 2
                    return overlap, distance

                valid = [(x, y) for x in range(w - width + 1) for y in range(h - height + 1)
                         if all(x + width <= l or x >= r or y + height <= t or y >= b
                                for l, t, r, b in occupied)]
                chosen = _label_origin(mask, width, height, occupied, center)
                self.assertIn(chosen, valid)
                self.assertEqual(cost(*chosen), min(cost(x, y) for x, y in valid))
