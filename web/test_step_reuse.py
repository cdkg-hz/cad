"""Unfolding reuse keeps part identities, placement geometry and local decisions."""
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire,
    BRepBuilderAPI_Transform,
)
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakePrism
from OCP.GC import GC_MakeArcOfCircle
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec

import geometry


def l_bracket(length):
    """An asymmetric L section with two differently sized off-centre holes."""
    wire = BRepBuilderAPI_MakeWire()

    def line(a, b):
        wire.Add(BRepBuilderAPI_MakeEdge(gp_Pnt(*a, 0), gp_Pnt(*b, 0)).Edge())

    def arc(a, midpoint, b):
        curve = GC_MakeArcOfCircle(gp_Pnt(*a, 0), gp_Pnt(*midpoint, 0), gp_Pnt(*b, 0)).Value()
        wire.Add(BRepBuilderAPI_MakeEdge(curve).Edge())

    line((-40, -4), (0, -4))
    arc((0, -4), (4 / math.sqrt(2), -4 / math.sqrt(2)), (4, 0))
    line((4, 0), (4, 22))
    line((4, 22), (2, 22))
    line((2, 22), (2, 0))
    arc((2, 0), (2 / math.sqrt(2), -2 / math.sqrt(2)), (0, -2))
    line((0, -2), (-40, -2))
    line((-40, -2), (-40, -4))
    shape = BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(wire.Wire()).Face(),
                                 gp_Vec(0, 0, length)).Shape()
    for x, z, radius in [(-12, 13, 2), (-25, 43, 3)]:
        tool = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, -5, z), gp_Dir(0, 1, 0)),
                                       radius, 4).Shape()
        shape = BRepAlgoAPI_Cut(shape, tool).Shape()
    return shape


class StepReuseTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = dict(intake_version=1, material='SPCC', materials={}, rules=[
            dict(material='SPCC', thickness=1.2, radius=.5, deduction=2.0, source='短加筋工艺表',
                 approved=True, flat=False),
            dict(material='SUS304', thickness=1.2, radius=.5, deduction=2.5, source='不同材料测试',
                 approved=True, flat=False),
            dict(material='SPCC', thickness=2, radius=2, deduction=3.2, source='L 形探针',
                 approved=True, flat=False)])

    def run_geometry(self, step, dest, **changes):
        target = self.root / dest
        target.mkdir()
        return geometry.analyze(step, target, {**self.config, **changes})['parts']

    def test_independent_rotation_is_proven_but_mirror_and_near_size_stay_separate(self):
        path = self.root / 'independent.step'
        sample = l_bracket(60)
        rigid = gp_Trsf()
        rigid.SetRotation(gp_Ax1(gp_Pnt(), gp_Dir(1, 2, 3)), .53)
        rigid.SetTranslationPart(gp_Vec(180, 80, 8))
        reflected = gp_Trsf()
        reflected.SetMirror(gp_Ax2(gp_Pnt(), gp_Dir(0, 0, 1)))
        reflected.SetTranslationPart(gp_Vec(410, 0, 0))
        near = gp_Trsf()
        near.SetTranslation(gp_Vec(600, 0, 0))
        writer = STEPControl_Writer()
        for shape in [sample, BRepBuilderAPI_Transform(sample, rigid, True).Shape(),
                      BRepBuilderAPI_Transform(sample, reflected, True).Shape(),
                      BRepBuilderAPI_Transform(l_bracket(60.00001), near, True).Shape()]:
            self.assertEqual(writer.Transfer(shape, STEPControl_AsIs), IFSelect_RetDone)
        self.assertEqual(writer.Write(str(path)), IFSelect_RetDone)

        parts = self.run_geometry(path, 'independent')
        self.assertEqual(len({p['definition_id'] for p in parts}), 4)
        self.assertEqual([p.get('unfold_reuse') for p in parts],
                         [None, dict(source_part=1, basis='analytic-boundaries'), None, None])
        self.assertEqual([p['holes'] for p in parts], [2, 2, 2, 2])
        original, rotated = parts[:2]
        for hole in original['hole_features']:
            corresponding = next(h for h in rotated['hole_features'] if h['diameter'] == hole['diameter'])
            expected = gp_Pnt(*hole['world_center']).Transformed(rigid).Coord()
            self.assertLess(math.dist(corresponding['world_center'], expected), .00003)
