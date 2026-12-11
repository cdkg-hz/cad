"""Exercise drawing selections using native CAD entities and archived shop geometry."""
import hashlib
import math
from pathlib import Path
import tempfile
import unittest

import ezdxf

from drawing_features import read_features, resolve_selection
from work_orders import process


ROOT = Path(__file__).resolve().parents[1]


class DrawingFeaturesTest(unittest.TestCase):
    def save(self, doc):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = folder / '人工图.dxf'
        doc.saveas(path)
        return path

    def test_dxf_mm_units_stable_ids_and_selectable_straights(self):
        doc = ezdxf.new(units=1)
        ms = doc.modelspace()
        ms.add_circle((1, 2), .25, dxfattribs={'layer': 'HOLES'})
        ms.add_lwpolyline([(0, 0, 0), (1, 0, 1), (2, 0, 0), (3, 0, 0)],
                          format='xyb', dxfattribs={'layer': 'MARKS'})
        ms.add_polyline2d([(0, 4), (1, 4)], dxfattribs={'layer': 'LEGACY'})
        ms.add_arc((3, 3), .5, 0, 180, dxfattribs={'layer': 'ARCS'})
        ms.add_lwpolyline([(0, 5), (2, 5), (0, 6)], close=True,
                          dxfattribs={'layer': 'OUTER'})
        file = self.save(doc)
        drawing = read_features(file)
        self.assertEqual(drawing, read_features(file))
        circle, = drawing['circles']
        self.assertAlmostEqual(circle['x'], 25.4)
        self.assertAlmostEqual(circle['y'], 50.8)
        self.assertAlmostEqual(circle['diameter'], 12.7)
        self.assertEqual(circle['layer'], 'HOLES')
        spans = [(round(line['x'], 4), round(line['x2'], 4))
                 for line in drawing['lines'] if line['layer'] == 'MARKS']
        self.assertEqual(spans, [(0, 25.4), (50.8, 76.2)])
        self.assertIn('LEGACY', {line['layer'] for line in drawing['lines']})
        arc, = [path for path in drawing['paths'] if path['layer'] == 'MARKS']
        self.assertLess(min(y for _, y in arc['points']), -12)
        self.assertIn('ARCS', {path['layer'] for path in drawing['paths']})
        outer, = [path for path in drawing['paths'] if path['layer'] == 'OUTER']
        self.assertEqual(outer['points'][0], outer['points'][-1])
        self.assertEqual(len(drawing['bounds']), 4)
        self.assertTrue(all(map(math.isfinite, drawing['bounds'])))

    def test_block_insertion_and_tilted_circle_preview(self):
        doc = ezdxf.new(units=4)
        block = doc.blocks.new('PART')
        block.add_circle((1, 2), 1)
        block.add_line((0, 0), (2, 0))
        ms = doc.modelspace()
        ms.add_blockref('PART', (10, 20), dxfattribs={'rotation': 90, 'layer': 'FIRST'})
        ms.add_blockref('PART', (30, 20), dxfattribs={'layer': 'SECOND'})
        ms.add_circle((50, 0), 2, dxfattribs={'extrusion': (0, 1, 1), 'layer': 'TILTED'})
        drawing = read_features(self.save(doc))
        self.assertEqual([(c['layer'], c['x'], c['y'], c['diameter'])
                          for c in drawing['circles']], [('FIRST', 8, 21, 2), ('SECOND', 31, 22, 2)])
        self.assertEqual(len({c['id'] for c in drawing['circles']}), 2)
        self.assertEqual([p['layer'] for p in drawing['paths']], ['TILTED'])

    def test_dxf_preserves_callouts_and_resolves_drawing_colors(self):
        doc = ezdxf.new(units=4)
        doc.layers.new('MARKS', dxfattribs={'color': 3})
        ms = doc.modelspace()
        ms.add_line((0, 0), (10, 0), dxfattribs={'layer': 'MARKS'})
        ms.add_arc((5, 5), 2, 20, 70, dxfattribs={'color': 1})
        ms.add_text('内侧打标', dxfattribs={'insert': (12, 2), 'height': 2.5, 'rotation': 30})
        ms.add_mtext(r'{\C1;工艺说明}\P镀锌板', dxfattribs={'insert': (8, 12), 'char_height': 2})
        drawing = read_features(self.save(doc))
        self.assertEqual(drawing['lines'][0]['color'], '#00ff00')
        self.assertEqual(drawing['paths'][0]['color'], '#ff0000')
        single, multi = drawing['texts']
        self.assertEqual((single['text'], single['x'], single['y'], single['height']),
                         ('内侧打标', 12, 2, 2.5))
        self.assertAlmostEqual(single['rotation'], 30)
        self.assertEqual(multi['text'], '工艺说明\n镀锌板')

    def test_rejects_unitless_dxf_with_resave_instruction(self):
        doc = ezdxf.new(units=0)
        doc.modelspace().add_circle((1, 1), 1)
        with self.assertRaisesRegex(ValueError, '单位.*毫米'):
            read_features(self.save(doc))

    def test_legacy_fitted_polyline_never_offers_curve_chords_for_marking(self):
        doc = ezdxf.new(units=4)
        ms = doc.modelspace()
        curve = ms.add_polyline2d([(0, 0), (8, 10), (17, 0)])
        curve.dxf.flags |= curve.CURVE_FIT_VERTICES_ADDED
        drawing = read_features(self.save(doc))
        self.assertEqual(drawing['lines'], [])
        self.assertGreater(len(drawing['paths'][0]['points']), 2)

def selection_fixture(mirrored=False):
    # Source points undergo (30-y, 10+x) or (30+y, 10+x).
    drawing = dict(circles=[dict(id=k, x=x, y=y, diameter=d, layer='HOLES') for k, x, y, d in
                            [('a', 2, 3, 4), ('b', 13, 2, 5), ('c', 6, 17, 6), ('d', 7, 8, 7.2)]],
                   lines=[dict(id='m', x=4, y=8, x2=9, y2=14, layer='MARKS')],
                   bounds=[0, 0, 20, 20], paths=[])
    model_positions = [(27, 12), (28, 23), (13, 16), (22, 17)]
    if mirrored:
        model_positions = [(33, 12), (32, 23), (47, 16), (38, 17)]
    holes = [dict(id=f'H{i}', x=x, y=y, diameter=3) for i, (x, y) in enumerate(model_positions, 1)]
    selection = dict(anchors=[dict(drawing=c, model=f'H{i}') for i, c in enumerate('abc', 1)],
                     circles=['d'], lines=['m'], face='外侧')
    return drawing, holes, selection


class ResolveSelectionTest(unittest.TestCase):
    def test_asymmetric_registration_transfers_only_selected_features(self):
        result = resolve_selection(*selection_fixture())
        self.assertEqual(result['hole_diameters'], {'H4': 7.2})
        mark, = [process(p) for p in result['processes']]
        self.assertEqual((mark['kind'], mark['view'], mark['face']), ('mark', 'flat', '外侧'))
        for name, expected in zip(('x', 'y', 'x2', 'y2'), (22, 14, 16, 19), strict=True):
            self.assertAlmostEqual(mark[name], expected)
        self.assertLess(result['align_error'], .00001)

    def test_three_pairs_determine_mirrored_registration(self):
        result = resolve_selection(*selection_fixture(mirrored=True))
        self.assertEqual(result['hole_diameters'], {'H4': 7.2})
        mark, = result['processes']
        for name, expected in zip(('x', 'y', 'x2', 'y2'), (38, 14, 44, 19), strict=True):
            self.assertAlmostEqual(mark[name], expected)

    def test_rejects_nearby_second_model_hole_and_missing_model_hole(self):
        drawing, holes, selection = selection_fixture()
        with self.assertRaisesRegex(ValueError, '找不到'):
            resolve_selection(drawing, holes[:-1], selection)
        with self.assertRaisesRegex(ValueError, '多个'):
            resolve_selection(drawing, holes + [dict(id='H5', x=22.009, y=17, diameter=5)], selection)

    def test_rejects_insufficient_duplicate_collinear_and_stretched_anchors(self):
        drawing, holes, selection = selection_fixture()
        anchors = selection['anchors']
        with self.assertRaisesRegex(ValueError, '三'):
            resolve_selection(drawing, holes, dict(selection, anchors=anchors[:2]))
        with self.assertRaisesRegex(ValueError, '重复'):
            resolve_selection(drawing, holes, dict(selection, anchors=[anchors[0], anchors[0], anchors[2]]))
        with self.assertRaisesRegex(ValueError, '拉伸|孔距'):
            resolve_selection(drawing, [*holes[:2], dict(holes[2], x=12.7), holes[3]], selection)
        drawing['circles'][2].update(x=7.5, y=2.5)
        holes[2].update(x=27.5, y=17.5)
        with self.assertRaisesRegex(ValueError, '共线'):
            resolve_selection(drawing, holes, selection)

    def test_rejects_reversed_and_partially_overlapping_selected_lines(self):
        drawing, holes, selection = selection_fixture()
        for x, y, x2, y2 in ((9, 14, 4, 8), (6.5, 11, 14, 20)):
            with self.subTest(overlap=(x, y, x2, y2)):
                drawing['lines'][1:] = [dict(id='overlap', x=x, y=y, x2=x2, y2=y2, layer='OTHER')]
                with self.assertRaisesRegex(ValueError, '重叠'):
                    resolve_selection(drawing, holes, dict(selection, lines=['m', 'overlap']))

    def test_lines_sharing_only_an_endpoint_can_both_be_selected(self):
        drawing, holes, selection = selection_fixture()
        drawing['lines'].append(dict(id='adjacent', x=9, y=14, x2=14, y2=20, layer='MARKS'))
        result = resolve_selection(drawing, holes, dict(selection, lines=['m', 'adjacent']))
        self.assertEqual(len(result['processes']), 2)

    def test_rejects_missing_line_face_and_empty_process_selection(self):
        drawing, holes, selection = selection_fixture()
        with self.assertRaisesRegex(ValueError, '加工面|打标面'):
            resolve_selection(drawing, holes, dict(selection, face=' '))
        with self.assertRaisesRegex(ValueError, '至少'):
            resolve_selection(drawing, holes, dict(selection, circles=[], lines=[]))
        with self.assertRaisesRegex(ValueError, '找不到'):
            resolve_selection(drawing, holes, dict(selection, lines=['removed']))


if __name__ == '__main__':
    unittest.main()
