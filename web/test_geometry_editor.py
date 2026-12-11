import json
import tempfile
import unittest
from pathlib import Path

import ezdxf
from shapely.geometry import Polygon

from cad_edits import EditError, edit_dxf
from geometry import analyze, export_part


CONFIG = dict(customer='示例客户', material='演示板材', materials={}, rules=[
    dict(customer='示例客户',material='演示板材',thickness=t,radius=r,deduction=d,flat=False)
    for t,r,d in [(2,.2,3.4),(1.2,1.2,2),(1.2,.5,2)]])


class GeometryEditorTest(unittest.TestCase):
    def test_explicit_inner_cut_is_removed_without_removing_bends_or_other_loops(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            outline = Polygon([(0,0),(90,0),(90,50),(0,50)],
                              [[(10,10),(20,10),(20,13),(10,13)],[(40,10),(48,10),(48,17),(40,17)]])
            bend = dict(angle=90, radius=.5, direction='UP', lines=[[(3,30),(86,30)]])
            row = export_part(folder, 1, outline, [bend])
            selected = row.get('inner_cut_contours', [])
            self.assertEqual(len(selected), 2)
            target = min(selected, key=lambda ring: ring['center'][0])
            cfg = dict(excluded_inner_contours=[target['id']],
                       processes=[dict(kind='punch',label='冲桥',x=10,y=10,x2=20,y2=10)])
            path = folder/'1-cut.dxf'
            updated = edit_dxf(path, outline, cfg)
            final = ezdxf.readfile(path)
            self.assertEqual(updated['holes'],1)
            self.assertEqual(len(updated['preview']),2)
            self.assertEqual(len(final.modelspace().query('LWPOLYLINE[layer=="CUT"]')),2)
            self.assertEqual(len(final.modelspace().query('LINE[layer=="PUNCH"]')),1)
            self.assertEqual(row['bends'][0]['points'],[[3,30],[86,30]])

    def test_cut_exclusion_rejects_moved_target_or_duplicate_outlines(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            outline = Polygon([(0,0),(90,0),(90,50),(0,50)], [[(10,10),(20,10),(20,13),(10,13)]])
            row = export_part(folder, 1, outline, [])
            targeted = row.get('inner_cut_contours', [])
            self.assertEqual(len(targeted),1)
            path = folder/'1-cut.dxf'
            for duplicate in (False,True):
                export_part(folder,1,outline,[])
                doc = ezdxf.readfile(path)
                inner = doc.modelspace().query('LWPOLYLINE[layer=="CUT"]')[1]
                if duplicate:
                    doc.modelspace().add_entity(inner.copy())
                else:
                    inner.translate(.25,0,0)
                doc.saveas(path)
                before = path.read_bytes()
                with self.assertRaises(EditError):
                    edit_dxf(path,outline,dict(excluded_inner_contours=[targeted[0]['id']]))
                self.assertEqual(path.read_bytes(),before)

if __name__ == '__main__':
    unittest.main()
