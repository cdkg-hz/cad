import unittest
import ezdxf

from drawing_checks import evaluate, facts, requirements


class DrawingCheckTest(unittest.TestCase):
    def test_recorded_assembly_interference_blocks_even_with_clean_cut_data(self):
        rows=requirements([dict(kind='interference',label='配合侧重叠',source='装配复测')])
        for measured in (None,({},[],[])):
            self.assertEqual(evaluate(rows,measured)[0]['state'],'blocked')

    def test_scoped_circles_and_duplicate_reversed_mark(self):
        doc=ezdxf.new(units=4)
        ms=doc.modelspace()
        known=[dict(id='H001',x=10,y=8),dict(id='H002',x=20,y=8)]
        for feature,radius in zip(known,[1.5,3.6]):
            ms.add_circle((feature['x'],feature['y']),radius,dxfattribs={'layer':'CUT'})
        for start,end in [((2,2),(3,2)),((3,2),(2,2))]:
            ms.add_line(start,end,dxfattribs={'layer':'MARK'})
        rows=requirements([dict(kind='hole',source='图 A',label='指定孔',count=1,diameter=7.2,hole_ids=['H001']),
                           dict(kind='mark',source='图 A',label='工艺线',count=1)])
        checks=evaluate(rows,facts(doc,known))
        self.assertEqual([r['state'] for r in checks],['blocked','blocked'])
        self.assertEqual([r['actual'] for r in checks],[0,1])
        self.assertIn('重线',checks[1]['message'])
