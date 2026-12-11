"""Regression for physical flange ends and drawing-specific endpoint conventions."""
import unittest

from shapely.geometry import box

from bend_extents import apply_bend_extents


class BendExtentTest(unittest.TestCase):
    def test_disconnected_flange_seams_keep_an_uninterrupted_center_mark(self):
        line = [[0, 5], [30, 5]]
        bend = dict(points=line, angle=90, radius=.5, direction='UP', half_allowance=1,
                    contact_sides=[[line], [[[2, 5], [12, 5]], [[18, 5], [28, 5]]]])
        apply_bend_extents([bend], box(0, 0, 30, 10), {})
        self.assertEqual(bend['points'], line)
        self.assertNotIn('extent_choices', bend)
