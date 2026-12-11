"""Exercise source evidence through the geometry worker and the upload route."""
import math
import re
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from OCP.BRep import BRep_Builder
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.GeomAbs import GeomAbs_Cylinder
from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.STEPCAFControl import STEPCAFControl_Writer
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDocStd import TDocStd_Document
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Compound
from OCP.XCAFDoc import XCAFDoc_DocumentTool
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec

from app import create_app
from assembly_geometry import named_occurrences, _near, _signature
from geometry import analyze, items
from intake_bom import match


class StepImportTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = dict(material='SPCC', materials={}, rules=[
            dict(material='SPCC', thickness=2, flat=True, radius=None, deduction=None)])

    def write_plates(self, file_name, *units):
        step = self.root / file_name
        writer = STEPControl_Writer()
        old_unit = Interface_Static.CVal_s('write.step.unit')
        try:
            for index, unit in enumerate(units):
                self.assertTrue(Interface_Static.SetCVal_s('write.step.unit', unit))
                plate = BRepPrimAPI_MakeBox(gp_Pnt(120 * index, 0, 0), 80, 40, 2).Shape()
                self.assertEqual(writer.Transfer(plate, STEPControl_AsIs), IFSelect_RetDone)
            self.assertEqual(writer.Write(str(step)), IFSelect_RetDone)
        finally:
            Interface_Static.SetCVal_s('write.step.unit', old_unit)
        return step

    def import_geometry(self, step):
        out = self.root / (step.stem + '-result')
        out.mkdir()
        return analyze(step, out, self.config)

    def test_explicit_mm_and_inch_match_dimensions(self):
        for unit, declaration, scale in [('MM', 'millimetre', 1), ('INCH', 'INCH', 25.4)]:
            with self.subTest(unit=unit):
                report = self.import_geometry(self.write_plates(unit + '.step', unit))
                units = report['source_units']
                self.assertEqual(units['status'], 'verified')
                self.assertEqual(units['declared_units'], [declaration])
                self.assertEqual(units['normalized_unit'], 'mm')
                self.assertAlmostEqual(units['scale_to_mm'], scale)
                self.assertTrue(units['automatic_release_allowed'])
                part, = report['parts']
                self.assertEqual(part['state'], 'auto')
                self.assertEqual(sorted(part['size']), [40, 80])
                self.assertAlmostEqual(part['thickness'], 2)
                self.assertAlmostEqual(part['thickness_evidence']['plane_distance_mm'], 2)
                self.assertEqual(part['thickness_evidence']['confidence'], 'flat_solid_verified')

    def test_missing_length_unit_prevents_automatic_rule(self):
        step = self.write_plates('missing.step', 'MM')
        changed, edits = re.subn(r'(GLOBAL_UNIT_ASSIGNED_CONTEXT\s*\(\()#\d+,',
                                 r'\1', step.read_text(encoding='ascii'))
        self.assertEqual(edits, 1)
        step.write_text(changed, encoding='ascii')
        report = self.import_geometry(step)
        self.assertFalse(report['source_units']['automatic_release_allowed'])
        self.assertEqual(report['source_units']['status'], 'missing')
        self.assertTrue(report['warnings'])
        self.assertEqual(report['parts'][0]['state'], 'draft')
        self.assertIn('单位', report['parts'][0]['reason'])

    def test_one_missing_context_blocks_otherwise_known_source(self):
        step = self.write_plates('partial-units.step', 'MM', 'MM')
        source = step.read_text(encoding='ascii')
        contexts = list(re.finditer(r'GLOBAL_UNIT_ASSIGNED_CONTEXT\s*\(\(#\d+,', source))
        self.assertEqual(len(contexts), 2)
        match_context = contexts[-1]
        changed = re.sub(r'#\d+,$', '', match_context[0])
        step.write_text(source[:match_context.start()] + changed + source[match_context.end():],
                        encoding='ascii')
        units = self.import_geometry(step)['source_units']
        self.assertEqual(units['status'], 'missing')
        self.assertEqual(units['declared_units'], ['millimetre'])
        self.assertFalse(units['automatic_release_allowed'])

    def test_mixed_representations_prevent_automatic_release(self):
        report = self.import_geometry(self.write_plates('mixed.step', 'MM', 'INCH'))
        units = report['source_units']
        self.assertEqual(units['status'], 'mixed')
        self.assertCountEqual(units['declared_units'], ['millimetre', 'INCH'])
        self.assertIsNone(units['scale_to_mm'])
        self.assertFalse(units['automatic_release_allowed'])
        self.assertTrue(report['warnings'])
        self.assertEqual([d['scale_to_mm'] for c in units['contexts'] for d in c['declarations']], [1, 25.4])
        self.assertEqual(len(report['parts']), 2)
        self.assertTrue(all(part['state'] != 'auto' for part in report['parts']))

    def test_conflicting_inch_scale_is_unresolved(self):
        step = self.write_plates('conflicting.step', 'INCH')
        original = step.read_text(encoding='ascii')
        changed = original.replace('LENGTH_MEASURE_WITH_UNIT(25.4,', 'LENGTH_MEASURE_WITH_UNIT(24.5,')
        self.assertNotEqual(changed, original)
        step.write_text(changed, encoding='ascii')
        report = self.import_geometry(step)
        self.assertEqual(report['source_units']['status'], 'unresolved')
        self.assertFalse(report['source_units']['automatic_release_allowed'])
        self.assertNotEqual(report['parts'][0]['state'], 'auto')

    def test_nested_multisolid_leaf_counts_once_per_placement(self):
        step = self.root / 'compound.step'
        doc = TDocStd_Document(TCollection_ExtendedString('BinXCAF'))
        tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
        compound = TopoDS_Compound()
        builder = BRep_Builder()
        builder.MakeCompound(compound)
        builder.Add(compound, BRepPrimAPI_MakeBox(80, 40, 2).Shape())
        builder.Add(compound, BRepPrimAPI_MakeBox(gp_Pnt(0, 50, 0), 20, 30, 1).Shape())
        leaf = tool.AddShape(compound, False)
        TDataStd_Name.Set_s(leaf, TCollection_ExtendedString('Two solids'))
        subassembly = tool.NewShape()
        assembly = tool.NewShape()
        offset = gp_Trsf()
        offset.SetTranslation(gp_Vec(10, 0, 0))
        tool.AddComponent(subassembly, leaf, TopLoc_Location(offset))
        second = gp_Trsf()
        second.SetRotation(gp_Ax1(gp_Pnt(), gp_Dir(0, 0, 1)), math.pi / 2)
        second.SetTranslationPart(gp_Vec(0, 200, 0))
        tool.AddComponent(assembly, subassembly, TopLoc_Location())
        tool.AddComponent(assembly, subassembly, TopLoc_Location(second))
        tool.UpdateAssemblies()
        writer = STEPCAFControl_Writer()
        self.assertTrue(writer.Transfer(doc))
        self.assertEqual(writer.Write(str(step)), IFSelect_RetDone)

        self.config['intake_version'] = 1
        report = self.import_geometry(step)
        inventory = report['source_inventory']
        self.assertEqual((inventory['leaf_definition_count'], inventory['leaf_occurrence_count']), (1, 2))
        self.assertEqual((inventory['solid_definition_count'], inventory['solid_occurrence_count']), (1, 2))
        self.assertEqual([part['n'] for part in report['parts']], [1, 2, 3, 4])
        self.assertEqual([part['sub_solid'] for part in report['parts']], [1, 2, 1, 2])
        placed = {tuple(row['placement']['translation_mm']): row for row in inventory['occurrences']}
        self.assertEqual(set(placed), {(10, 0, 0), (0, 210, 0)})
        self.assertEqual(placed[0, 210, 0]['placement']['matrix'][1], [1, 0, 0, 210])
        self.assertEqual([row['part_numbers'] for row in placed.values()], [[1, 2], [3, 4]])
        self.assertEqual(len({part['occurrence_key'] for part in report['parts']}), 2)
        bom = match([dict(name='Two solids', quantity='2', supply='buy', sheet='BOM', row=2)],
                    report, dict(decisions={}))
        self.assertFalse(bom['conflicts'])
        self.assertEqual(bom['matched'][0]['parts'], [1, 2, 3, 4])

    def write_coincident_hole_patterns(self, *, duplicate):
        doc = TDocStd_Document(TCollection_ExtendedString('BinXCAF'))
        tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
        for index, name in enumerate(('Horizontal holes', 'Vertical holes')):
            plate = BRepPrimAPI_MakeBox(gp_Pnt(-40, -20, 0), 80, 40, 2).Shape()
            for distance in (-10, 10):
                x, y = (distance, 0) if index == 0 or duplicate else (0, distance)
                hole = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, -1), gp_Dir(0, 0, 1)), 2, 4).Shape()
                plate = BRepAlgoAPI_Cut(plate, hole).Shape()
            label = tool.AddShape(plate, False)
            TDataStd_Name.Set_s(label, TCollection_ExtendedString(name))
        step = self.root / 'coincident.step'
        writer = STEPCAFControl_Writer()
        self.assertTrue(writer.Transfer(doc))
        self.assertEqual(writer.Write(str(step)), IFSelect_RetDone)
        reader = STEPControl_Reader()
        self.assertEqual(reader.ReadFile(str(step)), IFSelect_RetDone)
        self.assertTrue(reader.TransferRoots())
        solids = list(items(reader.OneShape(), TopAbs_SOLID, TopoDS.Solid_s))
        self.assertEqual(len(solids), 2)
        self.assertTrue(_near(*map(_signature, solids)), '试件必须复现相同体积、重心和包围盒')
        return step, solids

    def test_equal_volume_center_and_bounds_cannot_swap_distinct_hole_patterns(self):
        step, solids = self.write_coincident_hole_patterns(duplicate=False)
        reversed_solids = solids[::-1]
        patterns = []
        for solid in reversed_solids:
            surfaces = (BRepAdaptor_Surface(face) for face in items(solid, TopAbs_FACE, TopoDS.Face_s))
            centers = [surface.Cylinder().Location().Coord() for surface in surfaces
                       if surface.GetType() == GeomAbs_Cylinder]
            patterns.append('Horizontal holes' if all(abs(y) < 1e-8 for _, y, _ in centers)
                            else 'Vertical holes')
        self.assertCountEqual(patterns, ['Horizontal holes', 'Vertical holes'])
        mapped = named_occurrences(step, reversed_solids)
        self.assertEqual([row['definition_name'] for row in mapped], patterns)

    def test_coincident_identical_geometry_with_distinct_identities_stays_ambiguous(self):
        step, solids = self.write_coincident_hole_patterns(duplicate=True)
        with self.assertRaisesRegex(ValueError, '多个.*装配实例'):
            named_occurrences(step, solids)
