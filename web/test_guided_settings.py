import hashlib
import io
import math
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import ezdxf
from ezdxf import bbox
from OCP.BRep import BRep_Builder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakePrism
from OCP.GC import GC_MakeArcOfCircle
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt, gp_Vec
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.TopoDS import TopoDS_Compound

from app import create_app
from bend_parameters import matching_bend_rule
from guided_settings import setup_row
from test_intake_hardware import write_fitted_plate
from test_process_templates import MACHINE, MATERIAL, TEMPLATE, TOOLING


def bend_prism(angles, origin_x=0):
    def advance(xy, heading, distance):
        return xy[0]+distance*math.cos(heading), xy[1]+distance*math.sin(heading)

    def profile(radius):
        position, heading = (-30, -radius), 0
        segments = [(position, None)]
        for i, rotation in enumerate(angles):
            position = advance(position, heading, 40 if i else 30)
            segments.append((position, None))
            center = advance(position, heading+math.pi/2, radius)
            next_heading = heading+math.radians(rotation)
            middle = advance(center, (heading+next_heading)/2-math.pi/2, radius)
            position = advance(center, next_heading-math.pi/2, radius)
            segments.append((position, middle))
            heading = next_heading
        segments.append((advance(position, heading, 40), None))
        return segments

    outer, inner = profile(4), profile(2)
    inner_reversed = [(inner[i][0], inner[i+1][1] if i+1<len(inner) else None)
                      for i in reversed(range(len(inner)))]
    segments = outer+inner_reversed

    def point(xy):
        return gp_Pnt(origin_x+xy[0], xy[1], 0)

    wire = BRepBuilderAPI_MakeWire()
    for (xy, _), (next_xy, middle) in zip(segments, segments[1:]+segments[:1]):
        start, end = point(xy), point(next_xy)
        edge = (BRepBuilderAPI_MakeEdge(GC_MakeArcOfCircle(start, point(middle), end).Value())
                if middle is not None else BRepBuilderAPI_MakeEdge(start, end))
        wire.Add(edge.Edge())
    face = BRepBuilderAPI_MakeFace(wire.Wire()).Face()
    return BRepPrimAPI_MakePrism(face, gp_Vec(0, 0, 100)).Shape()


def uneven_channel():
    # Thickness 2 mm, with independent 90° inner radii of 2 mm and 1 mm.
    s = math.sqrt(2)
    points = [(0, 20), (0, 4), (4, 0), (50, 0), (53, 3), (53, 20),
              (51, 20), (51, 3), (50, 2), (4, 2), (2, 4), (2, 20)]
    arcs = {1: (4-4/s, 4-4/s), 3: (50+3/s, 3-3/s),
            7: (50+1/s, 3-1/s), 9: (4-2/s, 4-2/s)}

    def point(xy):
        return gp_Pnt(*xy, 0)

    wire = BRepBuilderAPI_MakeWire()
    for i, xy in enumerate(points):
        start, end = point(xy), point(points[(i+1) % len(points)])
        if i in arcs:
            arc = GC_MakeArcOfCircle(start, point(arcs[i]), end).Value()
            wire.Add(BRepBuilderAPI_MakeEdge(arc).Edge())
        else:
            wire.Add(BRepBuilderAPI_MakeEdge(start, end).Edge())
    face = BRepBuilderAPI_MakeFace(wire.Wire()).Face()
    return BRepPrimAPI_MakePrism(face, gp_Vec(0, 0, 100)).Shape()


class GuidedSettingsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.client = create_app(self.root, synchronous=True).test_client()
        assembly = TopoDS_Compound()
        builder = BRep_Builder()
        builder.MakeCompound(assembly)
        builder.Add(assembly, uneven_channel())
        builder.Add(assembly, BRepPrimAPI_MakeBox(gp_Pnt(70, 0, 0), 70, 45, 1.5).Shape())
        builder.Add(assembly, BRepPrimAPI_MakeBox(gp_Pnt(150, 0, 0), 20, 20, 20).Shape())
        self.step = self.root/'order.step'
        self.write_step(assembly)
        self.upload()

    def write_step(self, shape):
        writer = STEPControl_Writer()
        writer.Transfer(shape, STEPControl_AsIs)
        writer.Write(str(self.step))

    def upload(self, **fields):
        with self.step.open('rb') as stream:
            created = self.client.post('/api/jobs', data={'file': (stream, '工单.step'), 'intake': '1', **fields})
        self.assertEqual(created.status_code, 201, created.json)
        self.job_url = '/api/jobs/' + created.json['id']
        self.url = self.job_url + '/guided-settings'

    def get(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200, response.json)
        return response.json

    def save(self, run, rows):
        return self.client.post(self.url, json=dict(run=run, rows=rows, evidence='订单 A01 工艺表'))

    def test_partial_save_applies_two_radii_and_materials_in_one_run(self):
        snapshot = self.get()
        self.assertFalse(snapshot['guided_settings_saved'])
        self.assertEqual([row['part'] for row in snapshot['rows']], [1, 2])
        channel, plate = snapshot['rows']
        self.assertEqual(channel['material'], '')
        self.assertIsNone(plate['operations'])
        self.assertEqual([(row['radius'], row['thickness'], row['deduction']) for row in channel['bends']],
                         [(1, 2, None), (2, 2, None)])
        factory = self.client.get('/api/rules').json
        saved = self.save(snapshot['run'], [dict(part=1, material='SPCC', operations=['press'], bends=[
            dict(radius=1, thickness=2, deduction=2.5), dict(radius=2, thickness=2, deduction=3.25)]),
            dict(part=2, material='SUS304')])
        self.assertEqual(saved.status_code, 200, saved.json)
        self.assertEqual(saved.json['parts'], [1, 2])
        current = self.get()
        self.assertEqual(current['run'], saved.json['run'])
        self.assertTrue(current['guided_settings_saved'])
        full = self.client.get(self.job_url + '?brief=1').json
        self.assertTrue(full['parts'][0].get('size'), full['parts'][0]['reason'])
        self.assertEqual([row['material'] for row in current['rows']], ['SPCC', 'SUS304'])
        self.assertEqual([row['operations'] for row in current['rows']], [['press'], None])
        self.assertEqual([(row['deduction'], row['scope']) for row in current['rows'][0]['bends']],
                         [(2.5, 'order'), (3.25, 'order')])
        self.assertEqual(self.client.get('/api/rules').json, factory)
        with closing(sqlite3.connect(self.root/'workshop.sqlite')) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM job_attempts').fetchone()[0], 2)

    def test_omitted_bend_deduction_can_be_saved_later(self):
        first = self.save(self.get()['run'], [dict(part=1, material='SPCC', bends=[dict(radius=1, thickness=2, deduction=2.5)])])
        self.assertEqual(first.status_code, 200, first.json)
        snapshot = self.get()
        self.assertEqual([row['deduction'] for row in snapshot['rows'][0]['bends']], [2.5, None])
        second = self.save(snapshot['run'], [dict(part=1, bends=[dict(radius=2, thickness=2, deduction=3.25)])])
        self.assertEqual(second.status_code, 200, second.json)
        self.assertEqual([row['deduction'] for row in self.get()['rows'][0]['bends']], [2.5, 3.25])

    def upload_rotations(self, **fields):
        assembly = TopoDS_Compound()
        builder = BRep_Builder()
        builder.MakeCompound(assembly)
        for i, angle in enumerate((45, 90, 120)):
            builder.Add(assembly, bend_prism([angle], 150*i))
        self.write_step(assembly)
        self.upload(**fields)

    def test_step_rotation_matches_only_its_own_verified_deduction(self):
        self.upload_rotations(material='SPCC')
        initial = self.get()
        self.assertEqual([(b['angle'], b['radius'], b['thickness']) for r in initial['rows'] for b in r['bends']],
                         [(45, 2, 2), (90, 2, 2), (120, 2, 2)])
        self.assertEqual([p['missing_angle'] for p in self.client.get(self.job_url+'?brief=1').json['parts']],
                         [45, 90, 120])
        for invalid in [dict(radius=2, thickness=2, deduction=1.5),
                        dict(radius=2, thickness=2, angle=120, deduction=1.5),
                        dict(radius=2, thickness=2, angle=45, deduction=3.5)]:
            rejected = self.save(initial['run'], [dict(part=1, bends=[invalid])])
            self.assertEqual(rejected.status_code, 400, rejected.json)
            self.assertEqual(self.get(), initial)

        legacy = self.save(initial['run'], [dict(part=2, bends=[dict(radius=2, thickness=2, deduction=3.25)])])
        self.assertEqual(legacy.status_code, 200, legacy.json)
        self.assertEqual([r['bends'][0]['deduction'] for r in self.get()['rows']], [None, 3.25, None])
        saved = self.save(legacy.json['run'], [dict(part=n, bends=[dict(radius=2, thickness=2, angle=a, deduction=d)])
                                             for n, a, d in [(1, 45, 1.5), (3, 120, 6.5)]])
        self.assertEqual(saved.status_code, 200, saved.json)
        for part, (angle, deduction) in zip(self.client.get(self.job_url+'?brief=1').json['parts'],
                                            [(45, 1.5), (90, 3.25), (120, 6.5)]):
            self.assertEqual(part['state'], 'draft', part['reason'])
            self.assertEqual(sorted(part['size']), [round(70+8*math.tan(math.radians(angle/2))-deduction, 3), 100])

    def test_ansi_k_derives_deduction_from_each_measured_angle_and_cuts(self):
        self.upload_rotations(material='SPCC')
        initial = self.get()
        rows = [dict(part=n, bends=[dict(radius=2, thickness=2, angle=angle, ansi_k=.4)])
                for n, angle in enumerate((45, 90, 120), 1)]
        saved = self.save(initial['run'], rows)
        self.assertEqual(saved.status_code, 200, saved.json)
        job = self.client.get(self.job_url+'?brief=1').json
        for part, row, angle in zip(job['parts'], self.get()['rows'], (45, 90, 120)):
            with self.subTest(angle=angle):
                theta = math.radians(angle)
                allowance = theta * 2.8
                deduction = 8 * math.tan(theta / 2) - allowance
                applied = row['bends'][0]
                self.assertAlmostEqual(applied['deduction'], deduction)
                self.assertEqual((applied['ansi_k'], applied['source']), (.4, '订单 A01 工艺表'))
                self.assertTrue(part['dxf_validation']['passed'])
                self.assertEqual(part['quality_level'], 'B')
                path = self.root / job['id'] / job['run'] / f'{part["n"]}-validated.dxf'
                cut = bbox.extents(ezdxf.readfile(path).modelspace()).size
                self.assertEqual(sorted(round(value, 3) for value in (cut.x, cut.y)),
                                 [round(70 + allowance, 3), 100])
                qualified = self.client.get(self.job_url+f'/parts/{part["n"]}/qualified-dxf',
                                            query_string={'run': job['run']})
                self.assertEqual(qualified.status_code, 409)

    def test_ansi_k_batch_cannot_replace_a_confirmed_deduction(self):
        self.upload_rotations(material='SPCC')
        run = self.get()['run']
        saved = self.save(run, [dict(part=2, bends=[dict(radius=2, thickness=2, angle=90, deduction=3.25)])])
        self.assertEqual(saved.status_code, 200, saved.json)
        before = self.get()
        for invalid in [dict(ansi_k=True), dict(ansi_k=-.1), dict(ansi_k=1.01),
                        dict(ansi_k=.4, deduction=1)]:
            response = self.save(before['run'], [dict(part=3, bends=[
                dict(radius=2, thickness=2, angle=120, ansi_k=.4)]), dict(part=1, bends=[
                dict(radius=2, thickness=2, angle=45, **invalid)])])
            self.assertEqual(response.status_code, 400, response.json)
            self.assertEqual(self.get(), before)
        response = self.save(before['run'], [
            dict(part=n, bends=[dict(radius=2, thickness=2, angle=angle, ansi_k=.4)])
            for n, angle in [(1, 45), (2, 90)]])
        self.assertEqual(response.status_code, 409, response.json)
        self.assertIn('90°', response.json['error'])
        self.assertEqual(self.get(), before)

    def test_frozen_multi_angle_template_does_not_use_the_ninety_degree_row_as_fallback(self):
        for route, row in [('materials', MATERIAL), ('machines', MACHINE), ('tooling', {**TOOLING, 'max_thickness_mm': 2})]:
            self.assertEqual(self.client.post('/api/process-catalog/'+route, json=row).status_code, 201)
        template = {**TEMPLATE, 'effective_from': '2020-01-01', 'rules': [
            dict(thickness_mm=2, radius_mm=2, angle_deg=angle, deduction_mm=deduction)
            for angle, deduction in [(45, 1.5), (90, 3.25)]]}
        self.assertEqual(self.client.post('/api/process-templates', json=template).status_code, 201)
        self.upload_rotations(material='SPCC', process_template_id=template['id'])
        self.assertEqual([(r['bends'][0]['deduction'], r['bends'][0]['editable']) for r in self.get()['rows']],
                         [(1.5, False), (3.25, False), (None, False)])
        job = self.client.get(self.job_url+'?brief=1').json
        parts = job['parts']
        self.assertEqual([p['state'] for p in parts], ['draft', 'draft', 'expert'])
        self.assertEqual([p['dxf_validation']['passed'] for p in parts[:2]], [True, True])
        self.assertEqual(sorted(parts[0]['size']), [round(70+8*math.tan(math.pi/8)-1.5, 3), 100])
        self.assertEqual(parts[2]['missing_angle'], 120)
        self.assertNotIn('size', parts[2])
        self.assertFalse(job['production_ready'])
        trial = self.save(job['run'], [dict(part=3, bends=[
            dict(radius=2, thickness=2, angle=120, ansi_k=.4)])])
        self.assertEqual(trial.status_code, 409, trial.json)

    def test_nearby_angles_in_one_step_keep_their_exact_order_values(self):
        self.write_step(bend_prism([45, 45.005]))
        self.upload(material='SPCC')
        initial = self.get()
        row, = initial['rows']
        self.assertEqual([b['angle'] for b in row['bends']], [45, 45.005])
        saved = self.save(initial['run'], [dict(part=1, bends=[
            dict(radius=2, thickness=2, angle=angle, deduction=deduction)
            for angle, deduction in [(45, 1.5), (45.005, 2.5)]])])
        self.assertEqual(saved.status_code, 200, saved.json)
        self.assertEqual([b['deduction'] for b in self.get()['rows'][0]['bends']], [1.5, 2.5])
        job = self.client.get(self.job_url).json
        part, = job['parts']
        self.assertEqual(sorted((b['angle'], b['deduction_mm']) for b in part['bends']), [(45, 1.5), (45.005, 2.5)])
        width = 110 + sum(8*math.tan(math.radians(angle/2)) for angle in (45, 45.005))-4
        self.assertEqual(sorted(part['size']), [100, round(width, 3)])
        self.assertTrue(part['dxf_validation']['passed'], part['dxf_validation']['failures'])
        cut = ezdxf.readfile(self.root/job['id']/job['run']/'1-validated.dxf')
        measured = bbox.extents(cut.modelspace()).size
        self.assertEqual(sorted(round(value, 3) for value in (measured.x, measured.y)), [100, round(width, 3)])

    def test_shared_rule_preview_respects_material_account_source_and_angle(self):
        self.upload_rotations()
        source_digest = hashlib.sha256(self.step.read_bytes()).hexdigest()
        rule = dict(material='SPCC', thickness=2, radius=2, approved=True, source='正式表', deduction=1.5, angle=45)
        old_rule = {key: value for key, value in rule.items() if key != 'angle'}
        old_rule['deduction'] = 3.25
        rules = [rule, old_rule, {**rule, 'account': 'A01', 'deduction': 1.6, 'source': '客户 A01 工艺表'},
                 {**rule, 'step_sha256': source_digest, 'angle': 120, 'deduction': 6.5, 'source': '本 STEP 工艺表'},
                 {**rule, 'material': 'SUS304', 'account': 'other'},
                 {**rule, 'material': 'SUS201', 'step_sha256': 'f'*64},
                 {**rule, 'material': 'SUS316', 'approved': False}]
        revision = self.client.get('/api/rules').json['revision']
        for invalid in [{**rule, 'angle': 180}, {**rule, 'deduction': 3.5}, {**rule, 'single_bend': True}]:
            self.assertEqual(self.client.put('/api/rules', json=dict(revision=revision, rules=[invalid])).status_code, 400)
        self.assertEqual(self.client.put('/api/rules', json=dict(revision=revision, rules=rules)).status_code, 200)
        self.upload(account='A01')
        snapshot = self.get()
        self.assertEqual([row['bends'][0]['material_defaults'] for row in snapshot['rows']], [
            {'SPCC': dict(deduction=1.6, source='客户 A01 工艺表', scope='rule')},
            {'SPCC': dict(deduction=3.25, source='正式表', scope='rule')},
            {'SPCC': dict(deduction=6.5, source='本 STEP 工艺表', scope='rule')}])
        saved = self.save(snapshot['run'], [dict(part=1, material='SPCC', bends=[
            dict(angle=45, radius=2, thickness=2, deduction=1.7)]), dict(part=2, material='SPCC'),
            dict(part=3, material='SPCC')])
        self.assertEqual(saved.status_code, 200, saved.json)
        self.assertEqual([(r['bends'][0]['deduction'], r['bends'][0]['scope']) for r in self.get()['rows']],
                         [(1.7, 'order'), (3.25, 'rule'), (6.5, 'rule')])

    def test_hem_does_not_offer_an_ordinary_deduction(self):
        self.write_step(bend_prism([180]))
        self.upload(material='SPCC')
        rows = self.get()['rows']
        self.assertTrue(all(not row['bends'] for row in rows))
        part, = self.client.get(self.job_url+'?brief=1').json['parts']
        self.assertEqual(part['state'], 'expert')
        self.assertNotIn('size', part)
        self.assertNotIn('missing_angle', part)

    def test_trimmed_outer_cylinder_is_not_offered_as_a_new_inner_radius(self):
        # A relief shortens the outer R4 surface while the corresponding inner R2 spans the stock.
        axis = gp_Ax2(gp_Pnt(4, 4, 93), gp_Dir(0, 0, 1))
        outside = BRepPrimAPI_MakeCylinder(axis, 5, 8).Shape()
        inside = BRepPrimAPI_MakeCylinder(axis, 3, 8).Shape()
        relief = BRepAlgoAPI_Cut(outside, inside).Shape()
        self.write_step(BRepAlgoAPI_Cut(uneven_channel(), relief).Shape())
        self.upload()
        job = self.client.get(self.job_url+'?brief=1').json
        self.assertIn(4, [bend['radius'] for bend in job['parts'][0]['formed_bends']])
        self.assertEqual([bend['radius'] for bend in self.get()['rows'][0]['bends']], [1, 2])

    def test_invalid_positions_and_dimensions_cannot_partially_commit(self):
        initial = self.get()
        for row in [dict(part=3, material='SPCC'), dict(part=True, material='SPCC'),
                    dict(part=1, bends=[dict(radius=1.0001, thickness=2, deduction=2.5)]),
                    dict(part=1, bends=[dict(radius=1, thickness=2.0001, deduction=2.5)]),
                    dict(part=1, bends=[dict(radius=1, thickness=2, deduction=6)]),
                    dict(part=1, bends=[dict(radius=1, thickness=2, deduction=10**400)]),
                    dict(part=2, operations=['press', 'press']), dict(part=2, operations=['laser'])]:
            with self.subTest(row=row):
                other = 1 if row['part'] == 2 else 2
                result = self.save(initial['run'], [dict(part=other, material='SPCC'), row])
                self.assertEqual(result.status_code, 400, result.json)
                self.assertEqual(self.get(), initial)

    def test_identical_patch_does_not_create_a_run_or_accept_a_stale_write(self):
        initial = self.get()['run']
        patch = [dict(part=2, operations=[])]
        saved = self.save(initial, patch)
        self.assertEqual(saved.status_code, 200, saved.json)
        self.assertEqual(self.get()['rows'][1]['operations'], [])
        repeat = self.save(saved.json['run'], patch)
        self.assertEqual(repeat.json, dict(ok=True, run=saved.json['run'], parts=[], changed=False))
        stale = self.save(initial, [dict(part=2, material='SPCC')])
        self.assertEqual(stale.status_code, 409, stale.json)
        self.assertEqual(self.get()['rows'][1]['material'], '')

    def test_empty_confirmation_records_progress_without_running_geometry(self):
        initial = self.get()
        response = self.client.post(self.url, json=dict(run=initial['run'], rows=[]))
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json['parts'], [])
        current = self.get()
        self.assertTrue(current['guided_settings_saved'])
        self.assertEqual(current['rows'], initial['rows'])
        self.assertTrue(self.client.get(self.job_url+'?brief=1').json['guided_settings_saved'])
        repeat = self.client.post(self.url, json=dict(run=current['run'], rows=[], evidence=''))
        self.assertEqual(repeat.json, dict(ok=True, run=current['run'], parts=[], changed=False))
        with closing(sqlite3.connect(self.root/'workshop.sqlite')) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM job_attempts').fetchone()[0], 1)

    def test_frozen_template_parameters_are_displayed_and_preserved(self):
        for route, row in [('materials', MATERIAL), ('machines', MACHINE), ('tooling', {**TOOLING, 'max_thickness_mm': 2})]:
            self.assertEqual(self.client.post('/api/process-catalog/'+route, json=row).status_code, 201)
        template = {**TEMPLATE, 'effective_from': '2020-01-01', 'rules': [
            dict(thickness_mm=2, radius_mm=1, angle_deg=90, deduction_mm=2.5)]}
        self.assertEqual(self.client.post('/api/process-templates', json=template).status_code, 201)
        self.upload(material='SPCC', process_template_id=template['id'])
        snapshot = self.get()
        self.assertEqual([(r['radius'], r['deduction'], r['source'], r['editable']) for r in snapshot['rows'][0]['bends']],
                         [(1, 2.5, template['source'], False), (2, None, '', False)])
        for radius in (1, 2):
            saved = self.save(snapshot['run'], [dict(part=1, bends=[dict(radius=radius, thickness=2, deduction=3.25)])])
            self.assertEqual(saved.status_code, 409, saved.json)
        self.assertEqual(self.get(), snapshot)

    def test_two_clients_cannot_both_commit_changes_from_one_run(self):
        run = self.get()['run']

        def send(number):
            with self.client.application.test_client() as client:
                response = client.post(self.url, json=dict(run=run, rows=[dict(part=number, operations=[])],
                                                            evidence='订单 A01 工艺表'))
            return response.status_code, number

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = sorted(pool.map(send, (1, 2)))
        self.assertEqual([status for status, _ in results], [200, 409])
        self.assertEqual([row['part'] for row in self.get()['rows'] if row['operations'] == []], [results[0][1]])

    def test_existing_placed_operation_cannot_be_lost(self):
        saved = self.save(self.get()['run'], [dict(part=2, material='SPCC', operations=['mark'])])
        self.assertEqual(saved.status_code, 200, saved.json)
        edited = self.client.post(self.job_url+'/edit', json=dict(run=saved.json['run'], part=2, material='SPCC', edit=dict(
            part_name='门板', evidence='订单 A01 图纸', processes=[dict(
                kind='mark', label='内侧定位', face='内侧', view='flat', x=3, y=3, x2=9, y2=3)])))
        self.assertEqual(edited.status_code, 200, edited.json)
        snapshot = self.get()
        self.assertFalse(snapshot['rows'][1]['material_editable'])
        self.assertEqual(self.save(snapshot['run'], [dict(part=2, material='SUS304')]).status_code, 409)
        self.assertEqual(self.save(snapshot['run'], [dict(part=2, operations=[])]).status_code, 409)
        self.assertEqual(self.get(), snapshot)

    def test_per_position_material_conflict_preserves_all_rows(self):
        initial = self.get()
        chosen = self.client.post(self.job_url+'/answers', json=dict(
            run=initial['run'], question='revise:material', parts=[2], value='SUS304', evidence='单件图 P02'))
        self.assertEqual(chosen.status_code, 200, chosen.json)
        snapshot = self.get()
        changed = self.save(snapshot['run'], [dict(part=1, material='SPCC'), dict(part=2, material='SPCC')])
        self.assertEqual(changed.status_code, 409, changed.json)
        self.assertEqual(self.get(), snapshot)
        _, plate = snapshot['rows']
        self.assertFalse(plate['material_editable'])
        self.assertEqual(plate['material_sources'], [dict(kind='order', material='SUS304', source='单件图 P02')])
        confirmed = self.save(snapshot['run'], [dict(part=2, material='SUS304', operations=['mark'])])
        self.assertEqual(confirmed.status_code, 200, confirmed.json)
        self.assertEqual(self.get()['rows'][1]['material_source'], '单件图 P02')

    def test_step_material_rejects_conflict_and_accepts_matching_confirmation(self):
        write_fitted_plate(self.step)
        self.upload()
        snapshot = self.get()
        plate, = snapshot['rows']
        altered = self.save(snapshot['run'], [dict(part=plate['part'], material='SUS304')])
        self.assertEqual(altered.status_code, 409, altered.json)
        self.assertEqual(self.get(), snapshot)
        self.assertTrue(plate['material_editable'])
        self.assertEqual([(row['kind'], row['material']) for row in plate['material_sources']], [('step', 'SPCC')])
        compatible = self.save(snapshot['run'], [dict(part=plate['part'], material='spcc')])
        self.assertEqual(compatible.status_code, 200, compatible.json)
        self.assertEqual(self.get()['rows'][0]['material'], 'SPCC')

    def test_order_default_can_be_selected_for_one_part_and_overridden_for_another(self):
        self.upload(material='SPCC')
        initial = self.get()
        self.assertTrue(all(row['material_editable'] and not row['material_sources'] for row in initial['rows']))
        response = self.save(initial['run'], [dict(part=1, material='SPCC'), dict(part=2, material='SUS304')])
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual([row['material'] for row in self.get()['rows']], ['SPCC', 'SUS304'])

    def test_applied_bom_record_remains_identifiable_and_protected(self):
        write_fitted_plate(self.step)
        self.upload()
        initial = self.get()
        data = '零件名称,材料,单套用量\nPL-001,SPCC,1\n'.encode('utf-8-sig')
        applied = self.client.post(self.job_url+'/intake-bom', data=dict(
            file=(io.BytesIO(data), 'order.csv'), edition='B02 Rev.3', run=initial['run'], apply='1'))
        self.assertEqual(applied.status_code, 200, applied.json)
        self.assertEqual(len(applied.json['matched']), 1, applied.json)
        snapshot = self.get()
        plate, = snapshot['rows']
        self.assertFalse(plate['material_editable'])
        self.assertEqual([(row['kind'], row['material']) for row in plate['material_sources']],
                         [('step', 'SPCC'), ('bom', 'SPCC')])
        self.assertIn('order.csv · B02 Rev.3', plate['material_sources'][1]['source'])
        self.assertEqual(self.save(snapshot['run'], [dict(part=1, material='SUS304')]).status_code, 409)
        self.assertEqual(self.get(), snapshot)


class GuidedMaterialSourceTest(unittest.TestCase):
    def test_exact_archive_binding_exposes_conflicting_stock_and_does_not_lock_other_parts(self):
        digest = 'a'*64
        stock = dict(material='SPCC', handle='17F', part_name='门板', occurrences=['one'])
        cfg = dict(part_edits={}, decisions={}, rules=[], drawing_stock={'one': stock}, recipe_bindings=[dict(
            digest=digest, source='归档分件图 A', part=1, stock_callouts=[stock])])
        part = dict(n=1, part_name='门板', occurrence_key='one', classification='make', kind='平板',
                    size=[30, 50], thickness=2, material='SUS304', source_materials=['SUS304'])
        locked = setup_row(cfg, part, digest)
        self.assertTrue(locked['material_conflict'])
        self.assertFalse(locked['material_editable'])
        self.assertEqual([(row['kind'], row['material']) for row in locked['material_sources']],
                         [('step', 'SUS304'), ('archive', 'SPCC')])
        self.assertIn('17F', locked['material_sources'][1]['source'])
        other = setup_row(cfg, {**part, 'n': 2, 'occurrence_key': 'two'}, digest)
        self.assertFalse(other['material_conflict'])
        self.assertTrue(other['material_editable'])
        bound = setup_row(cfg, {**part, 'occurrence_key': 'unlisted'}, digest)
        self.assertFalse(bound['material_conflict'])
        self.assertFalse(bound['material_editable'])
        self.assertTrue(setup_row(cfg, {**part, 'occurrence_key': 'unlisted'}, 'b'*64)['material_editable'])

    def test_drawing_specification_is_a_part_specific_material_source(self):
        spec = dict(material='SPCC', drawing='P01', drawing_revision='Rev. B')
        cfg = dict(part_edits={}, decisions={}, rules=[], acceptance={'1': spec})
        part = dict(n=1, part_name='门板', occurrence_key='one', classification='make', kind='平板',
                    size=[50, 30], thickness=2, material='')
        row = setup_row(cfg, part, 'a'*64)
        self.assertFalse(row['material_editable'])
        self.assertEqual(row['material_sources'], [dict(kind='order', material='SPCC', source='P01 · Rev. B')])


class BendRuleMatchingTest(unittest.TestCase):
    def test_exact_condition_wins_and_same_condition_preserves_priority(self):
        near = dict(radius=2, thickness=2, angle=45, deduction=1.5)
        exact = {**near, 'angle': 45.005, 'deduction': 2.5}
        duplicate = {**exact, 'angle': 45.00500000001, 'deduction': 2.6}
        rules = [near, exact, duplicate]
        self.assertIs(matching_bend_rule(rules, 2.00000000001, 2, 45.00500000001), exact)
        self.assertIs(matching_bend_rule([near, duplicate, exact], 2, 2, 45.005), duplicate)

    def test_distinct_nearby_candidates_are_ambiguous_without_an_exact_match(self):
        base = dict(radius=2, thickness=2, angle=45, deduction=1.5)
        for other in [dict(angle=45.004), dict(radius=2.0004), dict(thickness=2.0004)]:
            with self.subTest(other=other):
                changed = {**base, **other}
                condition = [(base[key]+changed[key])/2 for key in ('radius', 'thickness', 'angle')]
                self.assertIs(matching_bend_rule([base], *condition), base)
                self.assertIsNone(matching_bend_rule([base, changed], *condition))
                self.assertIsNone(matching_bend_rule([changed, base], *condition))


if __name__ == '__main__':
    unittest.main()
