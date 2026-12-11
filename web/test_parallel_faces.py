import unittest

import numpy as np

from geometry import parallel_faces


def plane(area, z, direction):
    return dict(area=area, origin=np.array([0.0, 0.0, z]),
                n=np.array([0.0, 0.0, direction]))


class ParallelFacesTest(unittest.TestCase):
    def test_uses_stock_gap_between_equally_supported_opposite_planes(self):
        # The near and far faces of a returned flange have the same area.
        for area_offset in (0.0, 1e-9):
            with self.subTest(area_offset=area_offset):
                faces = [plane(1593.45, 0.0, 1.0),
                         plane(1443.45, -2.0, -1.0),
                         plane(1443.45 + area_offset, -22.0, -1.0)]
                self.assertEqual(parallel_faces(faces), (0, 1, 2.0))

    def test_keeps_the_larger_mate_when_face_areas_differ(self):
        faces = [plane(1600.0, 0.0, 1.0),
                 plane(1450.0, -2.0, -1.0),
                 plane(1600.0, -3.0, -1.0)]
        self.assertEqual(parallel_faces(faces), (0, 2, 3.0))
