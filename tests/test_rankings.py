import json
import unittest
from copy import deepcopy
from unittest.mock import Mock

from ai_culling.rankings import with_rankings
from ai_culling.regions import _parse_request
from ai_culling.score_labels import _header


def frame(index, general, key, **parts):
    return {
        "frame_id": index, "source": f"{index}.jpg",
        "general_sharpness": {"tenengrad": general} if general is not None else None,
        "key_sharpness": {"tenengrad": key} if key is not None else None,
        "region_scores": [{"region_type": "key", "region_id": name, "tenengrad": value}
                          for name, value in parts.items()],
    }


class RankingTests(unittest.TestCase):
    def test_three_independent_winners_and_rendered_positions(self):
        raw = {"frames": [
            frame(1, 90, 30, a=200, b=100),
            frame(2, 70, 85, a=600, b=80),
            frame(3, 50, 40, a=1000, b=10),
        ]}
        before = deepcopy(raw)
        result = with_rankings(raw, {"a": 8, "b": 2})
        self.assertEqual(raw, before)
        self.assertEqual(result["key_weights"], {"a": .8, "b": .2})
        self.assertEqual(result["key_maxima"], {"a": 1000, "b": 100})
        self.assertEqual(with_rankings(result), result)
        expected = [(1, 3, 3), (2, 1, 2), (3, 2, 1)]
        for row, ranks, score in zip(result["frames"], expected, (36, 64, 82), strict=True):
            self.assertAlmostEqual(row["weighted_key_score"], score)
            draw = Mock()
            _header(draw, (1536, 1024), row, {"general": "blue", "key": "orange"}, 3, 20, 19)
            texts = [call.args[1] for call in draw.text.call_args_list]
            self.assertEqual([v for v in texts if v.startswith("#")], [f"#{n}/3" for n in ranks])
            self.assertIn(f"{score:.2f}", texts)

    def test_missing_parts_do_not_change_weights_or_other_denominators(self):
        raw = {"frames": [
            frame(1, 10, 60, a=20, b=100),
            frame(2, 10, 60, a=100),
            frame(3, 9, None),
            frame(4, None, 20, a=20, b=100),
        ]}
        a, b, c, d = with_rankings(raw)["frames"]
        self.assertEqual(a["weighted_key_score"], 60)
        self.assertIsNone(b["weighted_key_score"])
        self.assertIsNone(b["ranks"]["weighted_key_score"])
        self.assertIsNone(c["ranks"]["key_sharpness"])
        self.assertIsNone(d["ranks"]["general_sharpness"])
        self.assertEqual(c["ranks"]["general_sharpness"], {"rank": 3, "count": 3})
        self.assertEqual(d["ranks"]["key_sharpness"], {"rank": 3, "count": 3})
        self.assertEqual(d["ranks"]["weighted_key_score"], {"rank": 1, "count": 2})
        self.assertEqual(a["ranks"]["weighted_key_score"], d["ranks"]["weighted_key_score"])
        changed = with_rankings(raw, {"a": 1, "b": 0})["frames"]
        self.assertEqual(changed[1]["weighted_key_score"], 100)
        self.assertEqual(changed[1]["ranks"]["weighted_key_score"], {"rank": 1, "count": 3})

    def test_no_evidence_and_unrounded_order(self):
        raw = {"frames": [frame(1, 2.001, 0, a=0), frame(2, 2.002, 0, a=0)]}
        first, second = with_rankings(raw)["frames"]
        self.assertEqual(first["ranks"]["general_sharpness"]["rank"], 2)
        self.assertEqual(second["ranks"]["general_sharpness"]["rank"], 1)
        self.assertEqual(first["ranks"]["key_sharpness"]["rank"], 1)
        self.assertIsNone(first["weighted_key_score"])
        self.assertIsNone(second["ranks"]["weighted_key_score"])
        result = with_rankings({"frames": [frame(1, 0, None)]})
        self.assertEqual(result["key_weights"], {})
        self.assertEqual(result, with_rankings(result))
        self.assertIsNone(result["frames"][0]["weighted_key_score"])

    def test_equal_weight_provenance_survives_reopen_until_explicit_override(self):
        raw = {"frames": [frame(1, 3, 4, a=2, b=3)]}
        defaulted = with_rankings(raw)
        self.assertTrue(defaulted["key_weights_defaulted"])
        self.assertEqual(with_rankings(defaulted), defaulted)
        explicit = with_rankings(defaulted, {"a": 1, "b": 1})
        self.assertNotIn("key_weights_defaulted", explicit)
        self.assertEqual(explicit["frames"], defaulted["frames"])
        self.assertEqual(with_rankings(explicit), explicit)
        self.assertNotIn("key_weights_defaulted", with_rankings({"frames": [frame(1, 1, None)]}))

    def test_validate_burst_weights(self):
        request = {"burst_id": 1, "regions": frame(1, 1, 1, a=2, b=4)["region_scores"]}
        for weights in [None, [], {}, {"a": 2}, {"a": 2, "c": 3}, {"a": 0, "b": 0},
                        {"a": False, "b": 1}, {"a": -1, "b": 2}, {"a": "2", "b": 1},
                        {"a": float("nan"), "b": 2}, {"a": float("inf"), "b": 2}]:
            with self.subTest(weights=weights), self.assertRaises(ValueError):
                _parse_request(json.dumps({**request, "key_weights": weights}))
