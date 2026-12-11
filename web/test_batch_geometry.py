import math
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from OCP.BRep import BRep_Builder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.IFSelect import IFSelect_RetDone
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
from OCP.STEPCAFControl import STEPCAFControl_Writer
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDocStd import TDocStd_Document
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS_Compound
from OCP.XCAFDoc import XCAFDoc_DocumentTool

from batch_geometry import frame_marks, inspect_batch_geometry
from assembly_geometry import named_occurrences
import geometry
from native_unfold import RUNTIME


CONFIG = dict(
    material='SPCC', materials={}, intake_version=1,
    rules=[dict(material='SPCC', thickness=t, radius=r, deduction=d, approved=True,
                source='试验值', flat=False, single_bend=False)
           for t, r, d in [(2, .2, 3.4), (1.2, 1.2, 2), (1.2, .5, 2)]],
)


def write_assembly(path, solids):
    builder, compound = BRep_Builder(), TopoDS_Compound()
    builder.MakeCompound(compound)
    for solid in solids:
        builder.Add(compound, solid)
    writer = STEPControl_Writer()
    writer.Transfer(compound, STEPControl_AsIs)
    writer.Write(str(path))


def box(x, y, z, w, h, t):
    return BRepPrimAPI_MakeBox(gp_Pnt(x, y, z), w, h, t).Shape()


def segments(rows):
    return {tuple(sorted(tuple(round(value, 4) for value in point) for point in row['points']))
            for row in rows}


class BatchGeometryTest(unittest.TestCase):
    def test_opposing_contact_sides_and_a_gap_do_not_guess(self):
        base = box(0, 0, 0, 180, 120, 2)
        upper = box(20, 10, 2, 20, 90, 2)
        lower = box(20, 10, -2, 20, 90, 2)
        separated = box(20, 10, 2.1, 20, 90, 2)
        for neighbours, warning in [([upper, lower], '接触.*多个|多个.*接触'), ([separated], '没有.*接触')]:
            with self.subTest(warning=warning), TemporaryDirectory() as tmp:
                folder = Path(tmp)
                source = folder / 'planes.step'
                write_assembly(source, [base, *neighbours])
                detail = geometry.analyze(source, folder, CONFIG)
                catalog = inspect_batch_geometry(source, 1, detail, CONFIG)
                self.assertFalse(catalog['contacts'])
                self.assertRegex(catalog['warning'], warning)

    def test_contact_edge_is_exactly_clipped_at_a_round_stock_hole(self):
        base = box(0, 0, 0, 180, 120, 2)
        axis = gp_Ax2(gp_Pnt(80, 60, -1), gp_Dir(0, 0, 1))
        hole = BRepPrimAPI_MakeCylinder(axis, 5, 4).Shape()
        host = BRepAlgoAPI_Cut(base, hole).Shape()
        neighbour = box(20, 60, 2, 110, 10, 2)
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / 'pierced.step'
            write_assembly(source, [host, neighbour])
            detail = geometry.analyze(source, folder, CONFIG)
            self.assertIn('size', detail['parts'][0], detail['parts'][0]['reason'])
            catalog = inspect_batch_geometry(source, 1, detail, CONFIG)
        segments_at_hole = {ends for ends in segments(catalog['contacts'])
                            if all(p[1] == 60 for p in ends)}
        self.assertEqual(segments_at_hole, {((20, 60), (75, 60)), ((85, 60), (130, 60))})
        self.assertEqual(len({c['family'] for c in catalog['contacts']
                              if all(p[1] == 60 for p in c['points'])}), 1)

    def test_rotated_occurrences_share_homologous_contact_families(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / 'repeats.step'
            doc = TDocStd_Document(TCollection_ExtendedString('BinXCAF'))
            tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
            assembly = tool.NewShape()
            host = tool.AddShape(box(0, 0, 0, 200, 180, 2), False)
            strip = tool.AddShape(box(0, 0, 0, 80, 10, 2), False)
            tool.AddComponent(assembly, host, TopLoc_Location())
            first, second = gp_Trsf(), gp_Trsf()
            first.SetTranslation(gp_Vec(30, 28, 2))
            second.SetRotation(gp_Ax1(gp_Pnt(), gp_Dir(0, 0, 1)), math.pi / 2)
            second.SetTranslationPart(gp_Vec(130, 35, 2))
            for transform in (first, second):
                tool.AddComponent(assembly, strip, TopLoc_Location(transform))
            tool.UpdateAssemblies()
            writer = STEPCAFControl_Writer()
            self.assertTrue(writer.Transfer(doc))
            self.assertEqual(writer.Write(str(source)), IFSelect_RetDone)
            detail = geometry.analyze(source, folder, CONFIG)
            catalog = inspect_batch_geometry(source, 1, detail, CONFIG)
        group, = catalog['groups']
        self.assertEqual(group['members'], [2, 3])
        a, b = ({row['family']: row for row in catalog['contacts'] if row['member'] == member}
                for member in group['members'])
        self.assertEqual(set(a), set(b))
        self.assertEqual(len(a), 4)
        # Mapping the two occurrences back to definition space must preserve
        # each side rather than merely pair the long sides by length.
        part, = [row for row in detail['parts'] if row['n'] == 1]
        frame, = part['flat_frames']
        y_axis = frame['matrix'][1][1]
        offset = frame['offset']
        for family, row in a.items():
            world = [(x - offset[0], (y - offset[1]) / y_axis) for x, y in row['points']]
            rotated = [(130 - (y - 28) + offset[0], (35 + x - 30) * y_axis + offset[1]) for x, y in world]
            self.assertEqual(segments([{'points': rotated}]), segments([b[family]]))

    def test_source_parse_is_reused_across_parts_and_invalidated_by_changed_bytes(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / 'assembly.step'
            base = box(0, 0, 0, 180, 120, 2)
            write_assembly(source, [base, box(20, 10, 2, 20, 90, 2)])
            stamp = source.stat()
            original_digest = sha256(source.read_bytes()).hexdigest()
            first = geometry.analyze(source, folder, CONFIG)
            with (patch('batch_geometry.read_source_solids', wraps=geometry.read_source_solids) as read,
                  patch('batch_geometry.named_occurrences', wraps=named_occurrences) as named):
                before = inspect_batch_geometry(source, 1, first, dict(CONFIG, source_sha256=original_digest))
                self.assertTrue(before['contacts'])
                self.assertTrue(inspect_batch_geometry(source, 2, first, CONFIG)['groups'])
                self.assertEqual((read.call_count, named.call_count), (1, 1))

                write_assembly(source, [base, box(30, 10, 2, 20, 90, 2)])
                os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                current = geometry.analyze(source, folder, CONFIG)
                stale = inspect_batch_geometry(source, 1, current, dict(CONFIG, source_sha256=original_digest))
                self.assertFalse(stale['contacts'])
                self.assertRegex(stale['warning'], '内容.*变化')
                after = inspect_batch_geometry(source, 1, current, CONFIG)
                self.assertEqual((read.call_count, named.call_count), (2, 2))
                self.assertTrue(after['contacts'])
                self.assertNotEqual(segments(before['contacts']), segments(after['contacts']))

if __name__ == '__main__':
    unittest.main()
