import io
import json
import sqlite3
import tempfile
import re
import unittest
from contextlib import closing
from pathlib import Path

import ezdxf
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.BRepBuilderAPI import (BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire,
                                BRepBuilderAPI_MakeFace)
from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
from OCP.GC import GC_MakeArcOfCircle
from OCP.gp import gp_Pnt, gp_Vec
from werkzeug.exceptions import BadRequest

import work_orders


class BendExtentEditTest(unittest.TestCase):
    def test_saves_current_choice_for_geometry_recalculation(self):
        key = 'a' * 64
        bend = dict(extent_key=key, extent_choices={
            'centerline': [[0, 40], [1540, 40]], 'flange': [[0, 40], [1300, 40]]})
        chosen = {key: 'flange'}
        edit = work_orders.part_edit(dict(evidence='本工单人工下料图 A01', bend_extents=chosen), bends=[bend])
        self.assertEqual(edit['bend_extents'], chosen)
        self.assertEqual(work_orders.geometry_inputs(edit)['bend_extents'], chosen)

    def test_legacy_edits_preserve_saved_choice_and_can_clear_it_explicitly(self):
        prior = {'bend_extents': {'a' * 64: 'flange'}}
        omitted = work_orders.part_edit(dict(evidence='图 A01'), prior=prior)
        self.assertEqual(omitted['bend_extents'], prior['bend_extents'])
        reset = work_orders.part_edit(dict(evidence='图 A01', bend_extents={}), prior=prior)
        self.assertNotIn('bend_extents', reset)

    def test_choice_requires_work_order_evidence(self):
        key = 'a' * 64
        bend = dict(extent_key=key, extent_choices={
            'centerline': [[0, 40], [1540, 40]], 'flange': [[0, 40], [1300, 40]]})
        with self.assertRaisesRegex(BadRequest, '工艺依据'):
            work_orders.part_edit(dict(bend_extents={key: 'flange'}), bends=[bend])

    def test_ambiguous_bend_extent_cannot_be_selected(self):
        key = 'a' * 64
        bend = dict(extent_key=key, extent_choices={
            'centerline': [[0, 40], [1540, 40]], 'flange': [[0, 40], [1300, 40]]})
        with self.assertRaisesRegex(BadRequest, '无法唯一定位'):
            work_orders.part_edit(dict(evidence='图 A01', bend_extents={key: 'flange'}), bends=[bend,bend])


class WorkshopTest(unittest.TestCase):
    def setUp(self):
        from app import create_app
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.client = create_app(self.root, synchronous=True).test_client()
        self.step = self.root / 'plate.stp'
        writer = STEPControl_Writer()
        writer.Transfer(BRepPrimAPI_MakeBox(80, 40, 2).Shape(), STEPControl_AsIs)
        writer.Write(str(self.step))

    def upload(self, material='', **legacy_fields):
        data = dict(material=material, file=(io.BytesIO(self.step.read_bytes()), '样板.stp'), **legacy_fields)
        response = self.client.post('/api/jobs', data=data)
        self.assertEqual(response.status_code, 201, response.data)
        return self.client.get('/api/jobs/' + response.json['id']).json

    def test_missing_material_and_exact_repeat_approval(self):
        job = self.upload()
        self.assertEqual(job['parts'][0]['status'], 'material')
        path = '/api/jobs/' + job['id']
        self.assertEqual(self.client.get(path + '/package').status_code, 409)
        self.client.post(path + '/material', json={'part': 1, 'material': 'SPCC'})
        part = self.client.get(path).json['parts'][0]
        self.assertEqual(part['status'], 'review')
        self.assertEqual(sorted(part['size']), [40, 80])
        self.client.post(path + '/approve', json={'part': 1, 'checked': True})
        self.assertEqual(self.upload('SPCC')['parts'][0]['status'], 'ready')
        self.assertEqual(self.upload('SUS304')['parts'][0]['status'], 'review')
        self.assertEqual(self.upload('SPCC', reuse='no')['parts'][0]['status'], 'review')

    def test_factory_flat_policy_and_cut_geometry(self):
        res = self.client.put('/api/rules', json={
            'rules': [dict(material='SPCC', thickness=2, flat=True,
                           radius=None, deduction=None)], 'revision': 1})
        self.assertEqual(res.status_code, 200, res.data)
        job = self.upload('SPCC')
        self.assertEqual(job['parts'][0]['status'], 'ready')
        import zipfile
        response = self.client.get('/api/jobs/' + job['id'] + '/package')
        with zipfile.ZipFile(io.BytesIO(response.data)) as z:
            name = next(x for x in z.namelist() if x.endswith('.dxf'))
            doc = ezdxf.read(io.TextIOWrapper(io.BytesIO(z.read(name)),encoding='utf8'))
            self.assertEqual(doc.units, 4)
            self.assertEqual(len(doc.modelspace().query('LINE[layer=="CUT"]')), 4)
        self.assertEqual(self.upload('SPCC', customer='旧称', shop='old')['parts'][0]['status'], 'ready')
        self.assertEqual(self.upload('SUS304')['parts'][0]['status'], 'review')

    def test_invalid_file_and_stale_rule_save(self):
        response = self.client.post('/api/jobs', data={
            'file': (io.BytesIO(b'bad'), 'broken.stp')})
        self.assertEqual(response.status_code, 400)
        url = '/api/rules'
        self.assertEqual(self.client.put(url, json={'revision': 1, 'rules': []}).status_code, 200)
        self.assertEqual(self.client.put(url, json={'revision': 1, 'rules': []}).status_code, 409)

    def test_edit_rejects_invalid_or_unwitnessed_bend_extent_without_new_run(self):
        job = self.upload('SPCC')
        path = '/api/jobs/' + job['id']
        for mapping in (None, {'bad-key': 'flange'}, {'a' * 64: ['flange']}, {'a' * 64: 'flange'}):
            with self.subTest(mapping=mapping):
                response = self.client.post(path + '/edit', json=dict(run=job['run'], part=1,
                    edit=dict(evidence='本工单人工下料图 A01', bend_extents=mapping)))
                self.assertEqual(response.status_code, 400, response.json)
        self.assertEqual(self.client.get(path).json['run'], job['run'])

    def test_repeat_edit_without_changes_keeps_current_run(self):
        job = self.upload('SPCC')
        path = '/api/jobs/' + job['id']
        edit = dict(part_name='底板', evidence='工单 A01')
        first = self.client.post(path + '/edit', json=dict(run=job['run'], part=1, edit=edit))
        self.assertEqual(first.status_code, 200, first.json)
        saved = self.client.get(path).json
        again = self.client.post(path + '/edit', json=dict(run=saved['run'], part=1,
                                                          edit={**edit,'bend_extents':{}}))
        self.assertTrue(again.json['unchanged'])
        self.assertEqual(self.client.get(path).json['run'], saved['run'])

    def test_extra_manufacturing_annotations_require_review(self):
        source = re.sub(rb'ENDSEC;\s*END-ISO-10303-21;',
            b"#99001 = DESCRIPTIVE_REPRESENTATION_ITEM('welding','use workshop instructions');\nENDSEC;\nEND-ISO-10303-21;",
            self.step.read_bytes())
        self.assertIn(b'#99001',source)
        self.step.write_bytes(source)
        self.client.put('/api/rules',json={'revision':1,'rules':[
            dict(material='SPCC',thickness=2,flat=True)]})
        job = self.upload('SPCC')
        self.assertEqual(job['parts'][0]['status'],'review')
        self.assertTrue(job['warnings'])

    def test_validated_single_bend_policy_uses_factory_deduction(self):
        from math import sqrt
        wire = BRepBuilderAPI_MakeWire()
        def point(x,y):
            return gp_Pnt(x,y,0)
        def line(a,b):
            wire.Add(BRepBuilderAPI_MakeEdge(point(*a),point(*b)).Edge())
        def arc(a,m,b):
            c = GC_MakeArcOfCircle(point(*a),point(*m),point(*b)).Value()
            wire.Add(BRepBuilderAPI_MakeEdge(c).Edge())
        line((-40,-4),(0,-4))
        arc((0,-4),(4/sqrt(2),-4/sqrt(2)),(4,0))
        line((4,0),(4,22))
        line((4,22),(2,22))
        line((2,22),(2,0))
        arc((2,0),(2/sqrt(2),-2/sqrt(2)),(0,-2))
        line((0,-2),(-40,-2))
        line((-40,-2),(-40,-4))
        shape = BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(wire.Wire()).Face(),gp_Vec(0,0,60)).Shape()
        w = STEPControl_Writer()
        w.Transfer(shape,STEPControl_AsIs)
        w.Write(str(self.step))
        rule = dict(material='SPCC', thickness=2,flat=False,single_bend=True,radius=2,deduction=3.2)
        self.client.put('/api/rules',json={'rules':[rule],'revision':1})
        job = self.upload('SPCC')
        self.assertEqual(job['parts'][0]['status'],'ready',job['parts'][0]['reason'])
        self.assertEqual(len(job['parts'][0]['bends']),1)
        self.assertEqual(sorted(job['parts'][0]['size']),[60,66.8])


class LegacyRulesTest(unittest.TestCase):
    def test_merge_preserves_history_and_never_overwrites_later_edits(self):
        from app import create_app
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bend = dict(material='镀锌板', thickness=1, radius=.5, deduction=1.7, flat=True)
            with closing(sqlite3.connect(root/'workshop.sqlite')) as db, db:
                db.execute('CREATE TABLE shops(id TEXT PRIMARY KEY,name TEXT UNIQUE,revision INTEGER,rules TEXT)')
                for key, customer, extra in [('a','甲',3.4), ('b','乙',3.6)]:
                    rows = [dict(bend,customer=customer),dict(bend,customer=customer,thickness=2,deduction=extra)]
                    db.execute('INSERT INTO shops VALUES (?,?,?,?)',(key,key,7,json.dumps(rows)))
            client = create_app(root,synchronous=True).test_client()
            response = client.get('/api/rules')
            self.assertEqual(response.status_code,200)
            current = response.json
            merged = [r for r in current['rules'] if r['material']=='镀锌板']
            self.assertEqual([(r['thickness'],r['deduction']) for r in merged],[(1,1.7)])
            self.assertFalse(merged[0]['flat'])
            self.assertNotIn('customer',merged[0])
            self.assertGreater(current['revision'],7)
            self.assertEqual(client.put('/api/rules',json=dict(current,rules=[])).status_code,200)
            restarted = create_app(root,synchronous=True).test_client()
            self.assertEqual(restarted.get('/api/rules').json['rules'],[])
            with closing(sqlite3.connect(root/'workshop.sqlite')) as db:
                original = json.loads(db.execute("SELECT rules FROM shops WHERE id='b'").fetchone()[0])
                self.assertEqual(original[1]['deduction'],3.6)


if __name__ == '__main__':
    unittest.main()
