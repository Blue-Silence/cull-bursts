import math
import unittest
from unittest.mock import patch

import numpy as np

from ai_culling.key_locator import _anchor, _locate
from ai_culling.regions import build_region_masks, raster_regions
from ai_culling.workflow_keys import _corrections


def region(name="part", kind="general", **shape):
    return dict(frame_id=1, region_id=name, region_type=kind, **shape)


def plane(shape, size=(31, 31)):
    return np.asarray(build_region_masks([region(**shape)], size, padding=max(size)).general_mask) > 0


class CurveMasks(unittest.TestCase):
    def test_circle_and_rotated_ellipse_use_pixel_centres(self):
        y, x = np.ogrid[-15:16, -15:16]
        disk = plane({"circle": [15, 15, 5]})
        np.testing.assert_array_equal(disk, x*x + y*y <= 25)
        np.testing.assert_array_equal(disk, plane({"ellipse": [15, 15, 5, 5, -47.5]}))
        for angle in (0, 45, 90, 122.5, -33):
            c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
            expected = (x*c+y*s)**2/100 + (y*c-x*s)**2/9 <= 1 + 1e-12
            np.testing.assert_array_equal(plane({"ellipse": [15, 15, 10, 3, angle]}), expected)

    def test_stroke_clamped_distance_and_round_caps(self):
        y, x = np.ogrid[:31, :31]
        expected = (x - np.clip(x, 6, 21))**2 + (y-15)**2 <= 9
        for endpoints in ([6, 15, 21, 15], [21, 15, 6, 15]):
            np.testing.assert_array_equal(plane({"stroke": [*endpoints, 6]}), expected)
        np.testing.assert_array_equal(plane({"stroke": [-12, 12, 60, 12, 1]}), np.indices((31,31))[0] == 12)

    def test_preview_scale_including_one_pixel_rounding_and_vertical_strips(self):
        y, x = np.ogrid[:151, :200]
        actual = plane({"preview_size":[100,75], "circle":[47,37,36]}, (200,151))
        expected = (x/2-47)**2 + (y*75/151-37)**2 <= 36**2
        np.testing.assert_array_equal(actual, expected)
        actual = plane({"preview_size":[20,20], "stroke":[10,5,10,14,2]}, (100,100))
        self.assertTrue(actual[45,55])
        self.assertFalse(actual[45,56])
        self.assertTrue(actual[20,50])
        self.assertFalse(actual[19,50])

    def test_union_holes_and_exclusion_apply_to_each_type(self):
        ring = {"polygon":[[0,0],[28,0],[28,28],[0,28]], "holes":[[[8,8],[22,8],[22,22],[8,22]]]}
        disk = {"circle":[15,15,4]}
        key = {"ellipse":[15,15,11,4,30]}
        cuts = [{"stroke":[0,0,30,30,3]}, {"circle":[20,15,2]}, {"ellipse":[10,9,3,1,45]}]
        rows = [region(union=[ring,disk]), region("k","key",**key), region("cut","exclude",union=cuts)]
        actual = build_region_masks(rows, (31,31), padding=31)
        allowed = ~np.logical_or.reduce([plane(part) for part in cuts])
        body = (plane(ring) | plane(disk)) & allowed
        np.testing.assert_array_equal(np.asarray(actual.general_mask)>0, body | (plane(key) & allowed))
        np.testing.assert_array_equal(np.asarray(actual.key_mask)>0, plane(key) & allowed)
        self.assertEqual(actual.exclusion_ids, ["cut"])

    def test_clip_and_reject_bad_geometry(self):
        r, details = raster_regions([region(circle=[0,0,4])], (20,20))
        self.assertTrue(r[0]["clipped"])
        self.assertEqual(r[0]["source_box"], (0,0,5,5))
        self.assertEqual(details["part"].size, (5,5))
        for bad in ({"circle":[1,1,0]}, {"circle":[1,1,True]}, {"circle":[0,0,10**40]},
                    {"circle":[1,1,3],"box":[1,1,3,3]}, {"ellipse":[5,5,3,2]},
                    {"ellipse":[5,5,2,-1,3]}, {"ellipse":[5,5,3,4,float("nan")]},
                    {"stroke":[1,2,1,2,3]}, {"stroke":[1,1,2,4,-1]}, {"stroke":[1,1,2,4,1.5]},
                    {"circle":[-3,-3,3]}, {"ellipse":[1,1,2,4,3],"holes":[]},
                    {"circle":[5,5,2],"union":[{"circle":[3,4,2]}]}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "part"):
                raster_regions([region(**bad)], (20,20))

    def test_d_rotates_individual_curves_and_accepts_manual_review(self):
        frames = [dict(source=s,preview_size=[100,100],oriented_size=[200,200]) for s in ("a","b")]
        images = [np.zeros((100,100),np.uint8)]*2
        poses = [(np.array([50,50]),0)]*2
        for kind, shape, target in [
            ("circle",[50,50,10],[60,45,10]),
            ("ellipse",[50,50,10,6,30],[60,45,10,6,120]),
            ("stroke",[40,50,60,50,10],[60,35,60,55,10]),
        ]:
            src = region("k","key",preview_size=[100,100],**{kind:shape})
            anchor = _anchor(src,[100,100])
            with patch("ai_culling.key_locator._match", return_value=((np.array([60,45]),90.),None)):
                item, why = _locate(images,poses,frames,src,anchor,0,1)
            self.assertIsNone(why)
            self.assertEqual(item[kind],target)
            fields = dict(frame_id=2,source="b",region_id="k",preview_size=[100,100])
            self.assertEqual(_corrections([fields],[{**fields,kind:target}]),([item],[]))
