"""Production package checks against real DXF and LibreDWG files."""
import io
import gzip
from hashlib import sha256
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import ezdxf
import numpy as np
from openpyxl import load_workbook

from drawing_features import read_features
from profile_measure import read_cut_loops
from production_export import (FinalDxfError, prepare_cutting_dxf, write_production_zip, _drawing,
                               _serialize_cutting_dxf,
                               _raw_geometry, _assert_same_semantics, ROUNDTRIP)


class ProductionExportTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        source = ezdxf.new('R2010', units=4)
        source.layers.new('CUT')
        ms = source.modelspace()
        ms.add_lwpolyline([(0, 0), (80, 0), (80, 40), (0, 40)], close=True,
                          dxfattribs={'layer': 'CUT'})
        ms.add_circle((20, 20), 4, dxfattribs={'layer': 'CUT'})
        source.saveas(self.folder / '1-cut.dxf')
        self.job = dict(filename='样板.stp',
                        revision=7, order_sets=3, demo=False, production_id='P-42')
        self.parts = [dict(n=1, part_name='左侧板', classification='make', material='SPCC',
                           thickness=2, size=[80, 40], preview=[], per_set=2,
                           status='ready', bends=[dict(points=[[10, 0], [10, 40]],
                                                       direction='UP', radius=2, angle=90)],
                           processes=[dict(kind='punch', label='冲定位孔', x=20, y=20),
                                      dict(kind='mark', label='刻线', x=50, y=20, x2=60, y2=20)],
                           note='按图检验')]

    def package(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w', zipfile.ZIP_DEFLATED) as archive:
            write_production_zip(archive, self.job, self.parts, self.folder)
        data.seek(0)
        return zipfile.ZipFile(data)

    def test_package_preserves_geometry_quantities_and_processes(self):
        with self.package() as archive:
            names = archive.namelist()
            self.assertEqual(len(names), 5)
            dxf_name = next(n for n in names if n.endswith('.dxf'))
            report = json.loads(archive.read('零件001/DXF校验.json'))
            self.assertTrue(report['passed'])
            self.assertEqual(report['sha256'], sha256(archive.read(dxf_name)).hexdigest())
            self.assertEqual(report['expected']['inner_loops'], 1)
            self.assertEqual(report['measured']['inner_loops'], 1)
            self.assertEqual(report['engineering_drawing']['measured_bend_lines_mm'], [[[10, 0], [10, 40]]])
            dwg_name = next(n for n in names if n.endswith('.dwg'))
            pdf_name = next(n for n in names if n.endswith('.pdf'))
            xlsx_name = next(n for n in names if n.endswith('.xlsx'))
            doc = ezdxf.read(io.TextIOWrapper(io.BytesIO(archive.read(dxf_name)), encoding='utf-8'))
            self.assertEqual(doc.units, 4)
            ms = doc.modelspace()
            self.assertEqual(len(ms.query('LWPOLYLINE[layer=="CUT"]')), 1)
            self.assertEqual(len(ms.query('CIRCLE[layer=="CUT"]')), 1)
            self.assertGreater(len(ms.query('LINE[layer=="MARK"]')), 0)
            self.assertGreater(len(ms.query('POINT[layer=="PUNCH"]')), 0)
            self.assertTrue(archive.read(dwg_name).startswith(b'AC1015'))
            self.assertTrue(archive.read(pdf_name).startswith(b'%PDF-'))
            book = load_workbook(io.BytesIO(archive.read(xlsx_name)), data_only=True)
            self.assertEqual(book['零件清单']['H2'].value, 6)
            self.assertIn('冲定位孔', str(book['工序']['C2'].value))
            self.assertEqual(book['整单']['B4'].value, 7)
            fields = [cell.value for cell in book['整单']['A']]
            self.assertNotIn('客户', fields)
            self.assertNotIn('工厂', fields)

    def test_missing_drawing_blocks_release(self):
        (self.folder / '1-cut.dxf').unlink()
        with self.assertRaisesRegex(ValueError, '切割图'):
            self.package()

    def test_signed_parts_with_invalid_cut_topology_cannot_be_packaged(self):
        path = self.folder / '1-cut.dxf'
        original = path.read_bytes()
        self.parts[0].update(signed=True, note='已核准', holes=1)

        def missing_hole(ms):
            ms.delete_entity(ms.query('CIRCLE').first)

        def open_outline(ms):
            ms.query('LWPOLYLINE').first.closed = False

        def crossed_outline(ms):
            ms.query('LWPOLYLINE').first.set_points([(0, 0), (80, 40), (0, 40), (80, 0)])

        def duplicate_outline(ms):
            ms.add_lwpolyline([(80, 40), (80, 0), (0, 0), (0, 40)], close=True,
                              dxfattribs={'layer': 'CUT'})

        def zero_length(ms):
            ms.add_line((4, 4), (4, 4), dxfattribs={'layer': 'CUT'})

        for edit, code in ((missing_hole, 'hole_count'), (open_outline, 'open_cut'),
                           (crossed_outline, 'self_intersection'), (duplicate_outline, 'duplicate_cut'),
                           (zero_length, 'zero_length')):
            with self.subTest(edit=edit.__name__):
                path.write_bytes(original)
                doc = ezdxf.readfile(path)
                edit(doc.modelspace())
                doc.saveas(path)
                data = io.BytesIO()
                with zipfile.ZipFile(data, 'w') as archive:
                    with self.assertRaises(ValueError) as error:
                        write_production_zip(archive, self.job, self.parts, self.folder)
                    self.assertEqual(archive.namelist(), [])
                self.assertIn(code, {item['code'] for item in error.exception.report['failures']})

    def test_only_the_serialized_final_geometry_is_altered(self):
        def wrong_units(doc):
            doc.units = 1

        def wrong_layer(doc):
            doc.modelspace().query('CIRCLE').first.dxf.layer = 'MARK'

        def shifted_hole(doc):
            doc.modelspace().query('CIRCLE').first.dxf.center = (20.05, 20)

        def lost_hole(doc):
            ms = doc.modelspace()
            ms.delete_entity(ms.query('CIRCLE').first)

        def wrong_size(doc):
            doc.modelspace().query('LWPOLYLINE').first.set_points([(0, 0), (81, 0), (81, 40), (0, 40)])

        for edit, code in ((wrong_units, 'units'), (wrong_layer, 'process_geometry'), (shifted_hole, 'hole_geometry'),
                           (lost_hole, 'hole_count'), (wrong_size, 'dimensions')):
            with self.subTest(edit=edit.__name__):
                def corrupt(doc, source_sha):
                    edit(doc)
                    return _serialize_cutting_dxf(doc, source_sha)

                with patch('production_export._serialize_cutting_dxf', side_effect=corrupt):
                    with self.assertRaises(FinalDxfError) as error:
                        self.package()
                report = error.exception.report
                self.assertEqual(report['expected']['inner_loops'], 1)
                self.assertEqual(report['source_dxf_sha256'], sha256((self.folder/'1-cut.dxf').read_bytes()).hexdigest())
                self.assertIn(code, {row['code'] for row in report['failures']})
                self.assertEqual(len(report['sha256']), 64)

    def test_package_rejects_bytes_that_changed_after_validation(self):
        path = self.folder / '1-cut.dxf'
        part = self.parts[0]
        original, proof = prepare_cutting_dxf(path, part)
        self.assertEqual(prepare_cutting_dxf(path, part)[0], original)
        part['dxf_validation'] = proof
        part['processes'][0]['x'] += 5
        with self.assertRaises(FinalDxfError) as error:
            self.package()
        self.assertEqual(error.exception.report['failures'][0]['code'], 'hash_changed')

    def test_circular_annotation_stays_off_the_cut_layer(self):
        path = self.folder / '1-cut.dxf'
        source = ezdxf.readfile(path)
        source.layers.new('MARK')
        source.modelspace().add_circle((35, 15), 2, dxfattribs={'layer': 'MARK'})
        source.saveas(path)
        _, report = prepare_cutting_dxf(path, self.parts[0])
        self.assertEqual(report['measured']['inner_loops'], 1)
        self.assertIn(('CIRCLE', (35, 15, 2)), report['measured']['operations']['MARK'])

    def test_unsupplied_assembly_not_drawn(self):
        with self.package() as archive:
            self.assertFalse(any('装配' in name for name in archive.namelist()))

    def test_multicomponent_release_requires_real_assembly_view(self):
        self.parts.append(dict(n=2, part_name='外购螺钉', classification='buy', per_set=4,
                               material='', status='ready', processes=[]))
        with self.assertRaisesRegex(ValueError, '装配投影视图'):
            self.package()

    def test_supplied_projected_view_produces_editable_assembly_dwg(self):
        self.parts.append(dict(n=2, part_name='外购螺钉', classification='buy', per_set=4,
                               material='', status='ready', processes=[]))
        self.job['assembly_views'] = [dict(name='top', projection='wireframe',
                                           size=[80, 40], origin=[100, 200],
                                           segments=[[[100, 200], [180, 200]],
                                                     [[180, 200], [180, 240]]])]
        self.parts[0]['processes'].append(dict(kind='assembly', label='M4 螺钉定位',
                                               view='top', x=130, y=210))
        with self.package() as archive:
            self.assertTrue(any(name.endswith('装配实际投影_R2000.dwg') for name in archive.namelist()))
            book = load_workbook(io.BytesIO(archive.read('生产清单.xlsx')), data_only=True)
            self.assertEqual(book['零件清单']['H3'].value, 12)
            self.assertEqual(book['工序']['D4'].value, 'top')

    def test_existing_mark_and_punch_geometry_is_not_duplicated(self):
        path = self.folder / '1-cut.dxf'
        source = ezdxf.readfile(path)
        source.layers.new('MARK')
        source.layers.new('PUNCH')
        source.modelspace().add_line((50, 20), (60, 20), dxfattribs={'layer': 'MARK'})
        source.modelspace().add_point((20, 20), dxfattribs={'layer': 'PUNCH'})
        source.saveas(path)
        with self.package() as archive:
            dxf = next(n for n in archive.namelist() if n.endswith('.dxf'))
            doc = ezdxf.read(io.TextIOWrapper(io.BytesIO(archive.read(dxf)), encoding='utf-8'))
            self.assertEqual(len(doc.modelspace().query('LINE[layer=="MARK"]')), 1)
            self.assertEqual(len(doc.modelspace().query('POINT[layer=="PUNCH"]')), 1)

    def test_incomplete_preview_cannot_be_used_as_production_view(self):
        self.parts[0]['views'] = [dict(name='top', projection='wireframe-preview',
                                       incomplete=True, size=[80, 40], origin=[0, 0],
                                       segments=[[[0, 0], [80, 0]]])]
        self.parts[0]['processes'].append(dict(kind='press', label='压筋',
                                               view='top', x=40, y=20))
        with self.assertRaisesRegex(ValueError, '未包含全部边'):
            self.package()

    def test_full_step_sidecar_replaces_incomplete_preview(self):
        self.parts.append(dict(n=2, part_name='外购螺钉', classification='buy', per_set=4,
                               material='', status='ready', processes=[]))
        preview = dict(name='top', projection='wireframe-preview', incomplete=True,
                       size=[80, 40], origin=[100, 200],
                       segments=[[[100, 200], [180, 200]]])
        self.job['assembly_views'] = [preview]
        self.parts[0]['views'] = [preview]
        sidecar = self.folder / 'assembly-edges.jsonl.gz'
        with gzip.open(sidecar, 'wt', encoding='utf8') as stream:
            stream.write(json.dumps(dict(type='header', units='mm',
                                         coordinates='world-step', tolerance_mm=.02))+'\n')
            stream.write(json.dumps(dict(n=1, points=[[100, 200, 0], [180, 200, 0],
                                                      [180, 240, 0]]))+'\n')
        with self.package() as archive:
            self.assertIn('装配实际投影_R2000.dwg', archive.namelist())

    def test_referenced_non_solid_item_is_counted_without_a_cut_file(self):
        self.job['references'] = [dict(id='R-1', name='门锁', quantity=4,
                                       disposition='buy', reference_name='LK-8',
                                       evidence='STEP occurrence 5')]
        with self.package() as archive:
            book = load_workbook(io.BytesIO(archive.read('生产清单.xlsx')), data_only=True)
            self.assertEqual(book['附属项']['D2'].value, 12)
            self.assertEqual(book['附属项']['G2'].value, 'STEP occurrence 5')
            self.assertEqual(len([n for n in archive.namelist() if n.endswith('.dxf')]), 1)

    def test_wrong_flat_extent_blocks_formal_drawing(self):
        self.parts[0]['size'] = [81, 40]
        with self.assertRaisesRegex(ValueError, '展开尺寸不一致'):
            self.package()

    def test_missing_measured_bend_angle_blocks_release(self):
        self.parts[0]['bends'][0].pop('angle')
        with self.assertRaisesRegex(ValueError, '折弯角度'):
            self.package()

    def test_dwg_contains_full_identification_and_bend_callout(self):
        part = self.parts[0]
        drawing = _drawing(ezdxf.readfile(self.folder / '1-cut.dxf'), part, self.job)
        texts = '\n'.join(e.dxf.text for e in drawing.modelspace().query('TEXT'))
        for value in ('左侧板', 'SPCC', 'P-42', '版本 7', '每套 2', '总数 6',
                      '90°', '向上', 'R2'):
            self.assertIn(value, texts)

    def test_missing_acadsharp_bridge_fails_closed(self):
        with patch('production_export.BRIDGE', self.folder / 'missing.exe'):
            with self.assertRaisesRegex(ValueError, 'DWG'):
                self.package()

    def test_independent_dwg_reader_preserves_chinese_and_dimensions(self):
        with self.package() as archive:
            name = next(n for n in archive.namelist() if n.endswith('.dwg'))
            dwg = self.folder / 'check.dwg'
            dwg.write_bytes(archive.read(name))
        dxf = self.folder / 'independent.dxf'
        subprocess.run([str(ROUNDTRIP), '-o', str(dxf), str(dwg)], check=True,
                       capture_output=True, timeout=30)
        units, entities = _raw_geometry(dxf)
        self.assertEqual(units, 4)
        self.assertEqual(len([e for e in entities if e[0] == 'DIMENSION']), 2)
        texts = '\n'.join(value for entity in entities if entity[0] == 'TEXT'
                          for code, value in entity[2] if code == '1')
        for value in ('左侧板', '生产单 P-42', '版本 7', 'SPCC', '每套 2', '总数 6',
                      '90°', '向上', 'R2'):
            self.assertIn(value, texts)
        features = read_features(dwg)
        self.assertIn((20, 20, 8), [(hole['x'], hole['y'], hole['diameter'])
                                    for hole in features['circles']])

    def test_semantic_comparison_allows_entity_reordering_but_not_loss(self):
        cut = ['LINE', 'CUT', [('10', 0.0), ('20', 0.0), ('11', 80.0), ('21', 0.0)]]
        bend = ['LINE', 'BEND', [('10', 10.0), ('20', 0.0), ('11', 10.0), ('21', 40.0)]]
        _assert_same_semantics([cut, bend], [bend, cut])
        rounded = ['LINE', 'CUT', [('10', .0001), ('20', 0.0), ('11', 80.0), ('21', 0.0)]]
        _assert_same_semantics([cut], [rounded])
        with self.assertRaisesRegex(ValueError, '缺少 1'):
            _assert_same_semantics([cut, bend], [cut])
        shifted = ['LINE', 'CUT', [('10', .01), ('20', 0.0), ('11', 80.0), ('21', 0.0)]]
        with self.assertRaisesRegex(ValueError, '尺寸'):
            _assert_same_semantics([cut], [shifted])


if __name__ == '__main__':
    unittest.main()
