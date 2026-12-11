"""Verify actual transformed machine DXF bytes against canonical millimetres."""
from hashlib import sha256
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import ezdxf
from ezdxf import bbox

import drawing_checks
import production_export
import release_quality
from geometry import analyze
from production_export import (FinalDxfError, ROUNDTRIP, _raw_geometry, prepare_cutting_dxf,
                               stabilize_source_dxf, write_production_zip)
from output_profile import apply_output_profile


ROOT = Path(__file__).resolve().parents[1]


def read_dxf(data):
    return ezdxf.read(io.StringIO(data.decode('gbk')))


class OutputProfileTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.folder / '1-cut.dxf'
        doc = ezdxf.new('R2010', units=4)
        doc.layers.new('CUT')
        ms = doc.modelspace()
        bulge = math.tan(math.pi / 8)
        ms.add_lwpolyline([(0, 0, 0), (80, 0, 0), (80, 30, bulge), (70, 40, 0), (0, 40, 0)],
                          format='xyb', close=True, dxfattribs={'layer': 'CUT'})
        ms.add_circle((21.125, 20), 4.125, dxfattribs={'layer': 'CUT'})
        doc.saveas(self.source)
        self.part = dict(n=1, size=[80, 40], holes=1, processes=[
            dict(kind='mark', geometry='arc', x=40, y=22, radius=5, start_angle=5, end_angle=65),
            dict(kind='punch', x=30, y=10),
            dict(kind='cut_open', x=50, y=28, x2=52, y2=28)])

    def test_defaults_keep_canonical_bytes(self):
        expected, _ = prepare_cutting_dxf(self.source, self.part)
        actual, report = prepare_cutting_dxf(self.source, self.part, dict(output_profile={
            'units': 'mm', 'decimal_places': None, 'layers': {'CUT': 'CUT'}}))
        self.assertEqual(actual, expected)
        self.assertEqual(report['output_profile']['insunits'], 4)
        self.assertEqual(report['sha256'], sha256(actual).hexdigest())
        self.assertEqual(report['output_profile']['inner_cut_layer'], 'CUT')
        self.assertEqual(report['output_profile']['engineering_bend_layer'], 'BEND')
        bend_custom, report = prepare_cutting_dxf(self.source, self.part, dict(output_profile={
            'layers': {'BEND': '折位'}}))
        self.assertEqual(bend_custom, expected)
        self.assertEqual(report['output_profile']['engineering_bend_layer'], '折位')

    def test_inch_scaling_preserves_exact_arc_bulge_hole_and_process_layers(self):
        mapping = dict(CUT='LASER', MARK='ENGRAVE', PUNCH='PUNCH_OP', CUT_OPEN='LASER_SLIT')
        config = dict(units='inch', decimal_places=6, layers=mapping)
        data, report = prepare_cutting_dxf(self.source, self.part, {'output_profile': config})
        doc = read_dxf(data)
        self.assertEqual(doc.dxfversion, 'AC1015')
        self.assertEqual(doc.units, 1)
        self.assertEqual({e.dxf.layer for e in doc.modelspace()}, set(mapping.values()))
        outer, = doc.modelspace().query('LWPOLYLINE[layer=="LASER"]')
        self.assertAlmostEqual(outer.get_points('xyb')[2][2], math.tan(math.pi / 8))
        self.assertAlmostEqual(max(x for x, _ in outer.vertices()), 3.149606, places=6)
        hole, = doc.modelspace().query('CIRCLE[layer=="LASER"]')
        self.assertAlmostEqual(hole.dxf.radius * 25.4, 4.125, delta=.00003)
        mark, = doc.modelspace().query('ARC[layer=="ENGRAVE"]')
        self.assertAlmostEqual(mark.dxf.radius * 25.4, 5, delta=.00003)
        self.assertEqual((mark.dxf.start_angle, mark.dxf.end_angle), (5, 65))
        self.assertEqual(len(doc.modelspace().query('POINT[layer=="PUNCH_OP"]')), 1)
        self.assertEqual(len(doc.modelspace().query('LINE[layer=="LASER_SLIT"]')), 1)
        self.assertEqual(report['output_profile']['layers'], mapping)
        self.assertEqual(report['output_profile']['decimal_places'], 6)
        self.assertEqual(report['measured']['units'], 4)
        self.assertEqual(report['measured']['inner_loops'], 1)
        self.assertAlmostEqual(report['measured']['size_mm'][0], 80, delta=.00003)
        self.assertEqual(report['sha256'], sha256(data).hexdigest())

    def test_colliding_layers_and_geometry_changing_precision_fail(self):
        for config, code in [(dict(layers={'CUT': 'Same', 'MARK': 'SAME'}), 'output_profile'),
                             (dict(layers={'CUT': 'Same', 'INNER': 'SAME'}), 'output_profile'),
                             (dict(layers={'BEND': 'dIm'}), 'output_profile'),
                             (dict(units='inch', decimal_places=2), 'outer_geometry')]:
            with self.subTest(config=config):
                with self.assertRaises(FinalDxfError) as exc:
                    prepare_cutting_dxf(self.source, self.part, {'output_profile': config})
                self.assertIn(code, {failure['code'] for failure in exc.exception.report['failures']})

    def test_layer_swaps_and_gbk_names_round_trip(self):
        config = dict(layers={'CUT': 'MARK', 'MARK': 'CUT', 'PUNCH': '数冲'})
        content, report = prepare_cutting_dxf(self.source, self.part, {'output_profile': config})
        doc = read_dxf(content)
        self.assertEqual(len(doc.modelspace().query('CIRCLE[layer=="MARK"]')), 1)
        self.assertEqual(len(doc.modelspace().query('ARC[layer=="CUT"]')), 1)
        self.assertEqual([e.dxf.layer for e in doc.modelspace().query('POINT')], ['数冲'])
        self.assertTrue(report['passed'])
        self.assertEqual(report['measured']['layers'], dict(CUT=2, CUT_OPEN=1, MARK=1, PUNCH=1))

    def test_closed_hole_and_segmented_slot_use_independent_inner_layer(self):
        doc = ezdxf.readfile(self.source)
        self.add_segmented_slot(doc)
        doc.saveas(self.source)
        part = dict(self.part, holes=2)
        data, report = prepare_cutting_dxf(self.source, part, dict(output_profile={
            'units': 'inch', 'decimal_places': 6, 'layers': {'CUT': '外轮廓', 'INNER': '孔槽'}}))
        ms = read_dxf(data).modelspace()
        outer = [entity for entity in ms if entity.dxf.layer == '外轮廓']
        inner = [entity for entity in ms if entity.dxf.layer == '孔槽']
        self.assertEqual([entity.dxftype() for entity in outer], ['LWPOLYLINE'])
        self.assertCountEqual([entity.dxftype() for entity in inner], ['CIRCLE', 'ARC', 'ARC', 'LINE', 'LINE'])
        self.assertEqual(report['output_profile']['outer_cut_layer'], '外轮廓')
        self.assertEqual(report['output_profile']['inner_cut_layer'], '孔槽')
        self.assertEqual(report['measured']['outer_loops'], 1)
        self.assertEqual(report['measured']['inner_loops'], 2)
        self.assertLess(report['contour_comparison']['outer_gap_mm'], .0001)
        self.assertTrue(all(match['gap_mm'] < .0001 for match in report['contour_comparison']['inner_matches']))

    def add_segmented_slot(self, doc):
        ms = doc.modelspace()
        attr = {'layer': 'CUT'}
        ms.add_arc((45, 20), 2, 90, 270, dxfattribs=attr)
        ms.add_arc((55, 20), 2, 270, 90, dxfattribs=attr)
        ms.add_line((45, 22), (55, 22), dxfattribs=attr)
        ms.add_line((45, 18), (55, 18), dxfattribs=attr)

    def test_rejects_swapped_inner_and_outer_entities_of_the_same_type(self):
        for kind in ('CIRCLE', 'LINE'):
            with self.subTest(kind=kind):
                doc = ezdxf.new('R2010', units=4)
                doc.layers.new('CUT')
                ms = doc.modelspace()
                attr = {'layer': 'CUT'}
                if kind == 'CIRCLE':
                    ms.add_circle((40, 40), 40, dxfattribs=attr)
                    ms.add_circle((40, 40), 3, dxfattribs=attr)
                    size = [80, 80]
                else:
                    points = [(0, 0), (80, 0), (80, 40), (0, 40), (0, 0)]
                    for start, end in zip(points, points[1:]):
                        ms.add_line(start, end, dxfattribs=attr)
                    self.add_segmented_slot(doc)
                    size = [80, 40]
                doc.saveas(self.source)
                config = {'output_profile': {'layers': {'CUT': 'OUTER', 'INNER': 'HOLES'}}}
                part = dict(n=1, size=size, holes=1)
                _, proof = prepare_cutting_dxf(self.source, part, config)
                self.assertTrue(proof['passed'])

                def swap(cutting, profile):
                    apply_output_profile(cutting, profile)
                    outer = cutting.modelspace().query(f'{kind}[layer=="OUTER"]').first
                    inner = cutting.modelspace().query(f'{kind}[layer=="HOLES"]').first
                    outer.dxf.layer, inner.dxf.layer = inner.dxf.layer, outer.dxf.layer

                with patch('production_export.apply_output_profile', side_effect=swap):
                    with self.assertRaises(FinalDxfError) as rejected:
                        prepare_cutting_dxf(self.source, part, config)
                self.assertIn('output_inner_layer', {row['code'] for row in rejected.exception.report['failures']})

    def test_candidate_record_measures_normalized_output_facts_in_millimetres(self):
        doc = ezdxf.readfile(self.source)
        doc.modelspace().query('CIRCLE').first.dxf.center = (10.0004, 20)
        doc.saveas(self.source)
        part = dict(self.part, hole_features=[dict(id='H001', x=10.0004, y=20, diameter=8.25)])
        profile = dict(units='inch', decimal_places=5,
                       layers={'CUT': '激光', 'MARK': '刻线', 'CUT_OPEN': '开割'})
        edit = {'1': {'processes': part['processes']}}
        recorded = release_quality.record(self.folder, part, dict(revision=1, output_profile=profile, part_edits=edit),
                                          dict(id='fixture', digest='source-step'), 'run', 'engine')
        self.assertTrue(recorded['passed'], recorded['failures'])
        proof = json.loads(json.dumps(recorded))
        holes, marks, cuts, _ = proof['drawing_facts']
        self.assertAlmostEqual(holes['H001'], 8.25, delta=.0003)
        self.assertAlmostEqual(marks[0][2], 5, delta=.0003)
        self.assertAlmostEqual(cuts[0][2], 52, delta=.0003)
        rows = [dict(kind='hole', label='底孔', source='工艺卡', count=1, diameter=8.25, hole_ids=['H001']),
                dict(kind='mark', label='打标圆弧', source='工艺卡', count=1, segments=[],
                     arcs=[[40, 22, 5, 5, 65]]),
                dict(kind='cut_open', label='独立割线', source='工艺卡', count=1, segments=[[50, 28, 52, 28]])]
        self.assertEqual([row['state'] for row in drawing_checks.evaluate(rows, proof['drawing_facts'])], ['match']*3)
        payload = (self.folder/'1-validated.dxf').read_bytes()
        self.assertEqual(proof['sha256'], sha256(payload).hexdigest())
        delivered = read_dxf(payload)
        self.assertEqual(delivered.units, 1)
        actual_diameter = delivered.modelspace().query('CIRCLE').first.dxf.radius * 50.8
        self.assertNotEqual(actual_diameter, 8.25)
        self.assertAlmostEqual(holes['H001'], actual_diameter, places=10)

    def test_stabilizing_metadata_preserves_literal_text_and_older_hard_links(self):
        doc = ezdxf.readfile(self.source)
        marker = f'{ezdxf.__version__} @ 2026-12-09T07:00:00+00:00'
        doc.modelspace().add_text(marker)
        doc.ezdxf_metadata()['SHOP_NOTE'] = marker
        doc.saveas(self.source)
        previous = self.folder/'previous.dxf'
        os.link(self.source, previous)
        raw = previous.read_bytes()
        stabilize_source_dxf(self.source)
        self.assertNotEqual(self.source.read_bytes(), raw)
        self.assertEqual(previous.read_bytes(), raw)
        reopened = ezdxf.readfile(self.source)
        self.assertEqual(reopened.modelspace().query('TEXT').first.dxf.text, marker)
        self.assertEqual(reopened.ezdxf_metadata()['SHOP_NOTE'], marker)
        once = self.source.read_bytes()
        stabilize_source_dxf(self.source)
        self.assertEqual(self.source.read_bytes(), once)

    def test_class_declaration_order_does_not_change_source_bytes(self):
        doc = ezdxf.readfile(self.source)
        altered = self.folder/'class-order.dxf'
        doc.classes.classes = dict(reversed(list(doc.classes.classes.items())))
        doc.saveas(altered)
        self.assertNotEqual(list(doc.classes.classes), list(ezdxf.readfile(self.source).classes.classes))
        stabilize_source_dxf(self.source)
        stabilize_source_dxf(altered)
        self.assertEqual(altered.read_bytes(), self.source.read_bytes())

    def test_unhandled_spline_scaling_is_reported_explicitly(self):
        doc = ezdxf.new('R2010', units=4)
        doc.layers.new('CUT')
        ms = doc.modelspace()
        attr = {'layer': 'CUT'}
        ms.add_open_spline([(0, 0), (15, 0), (60, 0), (80, 0)], dxfattribs=attr)
        ms.add_line((80, 0), (80, 40), dxfattribs=attr)
        ms.add_line((80, 40), (0, 40), dxfattribs=attr)
        ms.add_line((0, 40), (0, 0), dxfattribs=attr)
        doc.saveas(self.source)
        part = dict(n=1, size=[80, 40], holes=0)
        default, report = prepare_cutting_dxf(self.source, part)
        self.assertTrue(report['passed'])
        self.assertEqual(len(read_dxf(default).modelspace().query('SPLINE')), 1)
        with self.assertRaises(FinalDxfError) as exc:
            prepare_cutting_dxf(self.source, part, {'output_profile': {'units': 'inch'}})
        self.assertIn('output_entity', {failure['code'] for failure in exc.exception.report['failures']})

    def test_units_header_without_physical_scaling_fails_round_trip(self):
        def header_only(doc, profile):
            doc.units = 1

        with patch('production_export.apply_output_profile', side_effect=header_only):
            with self.assertRaises(FinalDxfError) as exc:
                prepare_cutting_dxf(self.source, self.part, {'output_profile': {'units': 'inch'}})
        self.assertIn('outer_geometry', {f['code'] for f in exc.exception.report['failures']})
