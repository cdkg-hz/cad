import unittest

from shapely.geometry import Polygon, box

from local_edges import make_edge_edit, apply_edge_edit, clip_edited_bends


class LocalEdgeTest(unittest.TestCase):
    def test_registered_local_edit_preserves_hole_and_detects_stale_geometry(self):
        shell = Polygon([(0,0),(20,0),(20,10),(3,10),(0,7)])
        hole = box(8,3,10,5)
        original = Polygon(shell.exterior,[hole.exterior])
        target = box(0,0,20,10)
        edit = make_edge_edit(shell,target,[[-1,6,5,11]],'本单试装')
        final = apply_edge_edit(original,edit)
        self.assertLess(final.symmetric_difference(target.difference(hole)).area,1e-7)
        with self.assertRaises(ValueError):
            apply_edge_edit(target,edit)
        with self.assertRaises(ValueError):
            make_edge_edit(shell,target,[[0,8,2,11]],'本单试装')

    def test_split_bend_stops_at_the_two_sides_of_the_notch(self):
        blank = box(0,0,30,10)
        relieved = blank.difference(box(19,6,20,12))
        edit = make_edge_edit(blank,relieved,[[15,5,25,12]],'本件折弯让位')
        bends = [dict(lines=[[(0,8),(30,8)]])]
        clip_edited_bends(bends,blank,apply_edge_edit(blank,edit),edit)
        spans = sorted((round(a[0],4),round(b[0],4)) for a,b in bends[0]['lines'])
        self.assertEqual(spans,[(0,19),(20,30)])

    def test_cut_through_existing_slot_is_rejected(self):
        blank = box(0,0,30,10)
        relieved = blank.difference(box(19,6,20,12))
        edit = make_edge_edit(blank,relieved,[[15,5,25,12]],'本件折弯让位')
        with self.assertRaises(ValueError):
            apply_edge_edit(Polygon(blank.exterior,[box(18,7,21,8).exterior]),edit)
