import os
import tempfile
import unittest
from pathlib import Path

from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

from geometry import analyze
from native_unfold import RUNTIME
from test_guided_settings import bend_prism


class NativeFixture(unittest.TestCase):
    source=Path(__file__).resolve().parents[1]/'step-sheetmetal-spike/output/phase2_validation/l-bend/L.step'

    @unittest.skipUnless(source.exists() and (RUNTIME/'freecad').is_dir(),'需本项目 FreeCAD 及 L 件')
    def test_measured_flat_and_missing_bend_rejection(self):
        settings=dict(face=0,expected_bends=1,thickness=1.2,k=.4)
        config=dict(customer='核查',material='SPCC',rules=[],materials={},
                    part_edits={'1':{'native_unfold':settings,'evidence':'合成 L 形件'}})
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            row=analyze(self.source,folder,config)['parts'][0]
            self.assertEqual(row['state'],'draft',row.get('reason'))
            self.assertAlmostEqual(max(row['size']),62.639,places=2)
            self.assertAlmostEqual(row['bends'][0]['radius'],1.2)
            settings['expected_bends']=2
            row=analyze(self.source,folder,config)['parts'][0]
            self.assertEqual(row['state'],'expert')
            self.assertFalse((folder/'1-cut.dxf').exists())

    @unittest.skipUnless(os.environ.get('FOLD_DESK_FREECAD_CMD') or (RUNTIME/'freecad').is_dir(),
                         '需 FreeCAD 和 SheetMetal')
    def test_native_uses_exact_nearby_angles_and_preserves_legacy_rule_tolerance(self):
        cases = [([45, 45.005], [dict(angle=45, deduction=1.5), dict(angle=45.005, deduction=2.5)], 112.628),
                 ([90.003], [dict(deduction=3.25)], 74.750)]
        for angles, rules, width in cases:
            with self.subTest(angles=angles), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                source = folder/'bent.step'
                writer = STEPControl_Writer()
                writer.Transfer(bend_prism(angles), STEPControl_AsIs)
                writer.Write(str(source))
                config = dict(material='SPCC', materials={},
                              rules=[dict(material='SPCC', thickness=2, radius=2, **r) for r in rules],
                              part_edits={'1': {'native_unfold': dict(face=0, expected_bends=len(angles), thickness=2)}})
                row, = analyze(source, folder, config)['parts']
                self.assertEqual(row['state'], 'draft', row['reason'])
                self.assertEqual(sorted((b['angle'], b['deduction_mm']) for b in row['bends']),
                                 [(a, r['deduction']) for a, r in zip(angles, rules)])
                self.assertEqual(sorted(row['size']), sorted([100, width]))
