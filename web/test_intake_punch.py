from pathlib import Path
import unittest

import numpy as np
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
from OCP.TopoDS import TopoDS

from geometry import items, read_face
from intake_punch import candidates, place_tool


class PunchCandidateTests(unittest.TestCase):
    def test_boss_retains_material_while_through_hole_is_not_a_candidate(self):
        plate = BRepPrimAPI_MakeBox(60, 45, 1).Shape()
        add = BRepAlgoAPI_Fuse(plate, BRepPrimAPI_MakeBox(gp_Pnt(10, 12, .75), 8, 2, 2.25).Shape())
        add.SimplifyResult()
        drill = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(42, 12, -1), gp_Dir(0, 0, 1)), 2, 5).Shape()
        subtract = BRepAlgoAPI_Cut(add.Shape(), drill)
        subtract.SimplifyResult()
        solid, = items(subtract.Shape(), TopAbs_SOLID, TopoDS.Solid_s)
        faces = [read_face(face) for face in items(solid, TopAbs_FACE, TopoDS.Face_s)]
        host, = (i for i, f in enumerate(faces) if f.get('n', np.zeros(3))[2] > .999 and len(f['rings']) == 3)
        matrix = np.array([[1,0,0],[0,1,0]])
        outline = [[0,0],[60,0],[60,45],[0,45],[0,0]]
        correct = [[10,12],[18,12],[18,14],[10,14],[10,12]]
        part = dict(thickness=1.0, drawing_origin=[0,0], preview=[outline, correct], inner_cut_contours=[
            dict(id='C'+'a'*64, center=[14,13], bounds=[10,12,18,14]),
            dict(id='C'+'b'*64, center=[42,12], bounds=[40,10,44,14])])
        result, = candidates(solid, faces, {host:(matrix, np.zeros(2))}, part)
        self.assertEqual(result['kind'], 'formed_bridge')
        self.assertEqual(result['world_center'], [14,13,1])
        self.assertEqual(result['flat_center'], [14,13])
        self.assertEqual(result['flat_direction'], [1,0])
        self.assertEqual(result['normal'], [0,0,1])
        self.assertEqual(result['offset'], 2)
        self.assertEqual(result['inner_contour'], 'C'+'a'*64)

        # The competing diamond has the same center and envelope as the bridge.
        diamond = [[10,13],[14,12],[18,13],[14,14],[10,13]]
        mismatch, = candidates(solid, faces, {host:(matrix, np.zeros(2))}, {**part,'preview':[outline,diamond]})
        self.assertNotIn('inner_contour', mismatch)

        part['inner_cut_contours'].append({**part['inner_cut_contours'][0], 'id':'C'+'c'*64})
        ambiguous, = candidates(solid, faces, {host:(matrix, np.zeros(2))}, part)
        self.assertNotIn('inner_contour', ambiguous)

    def test_tool_requires_exact_witness_to_remove_cut_ring(self):
        ring = 'C'+'a'*64
        candidate = dict(flat_center=[10,20], flat_direction=[0,1], inner_contour=ring)
        tool = dict(name='现场模具 B12', source='本工单工装卡', length=12, width=2, shape='rectangle')
        confirmation = dict(source='工程图定位', center=[10,20], direction=[0,-1])
        placement = place_tool(candidate, tool=tool, confirmation=confirmation)
        self.assertEqual(placement['excluded_inner_contours'], [])
        self.assertEqual(len(placement['processes']), 4)
        vertices = {(p['x'],p['y']) for p in placement['processes']}
        self.assertEqual(vertices, {(9,14),(9,26),(11,14),(11,26)})
        with self.assertRaises(ValueError):
            place_tool(candidate, tool=tool, confirmation={**confirmation,'exclude_contour':'C'+'b'*64})
        placement = place_tool(candidate, tool=tool, confirmation={**confirmation,'exclude_contour':ring})
        self.assertEqual(placement['excluded_inner_contours'], [ring])
        with self.assertRaises(ValueError):
            place_tool(candidate, tool=tool, confirmation={**confirmation,'center':[11,20]})


if __name__ == '__main__':
    unittest.main()
