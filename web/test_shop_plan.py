import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import ezdxf
from flask import Flask
from openpyxl import load_workbook
from app import create_app
from shop_plan import normalize, weld_contexts
from shop_plan_export import annotate, workbook
from test_drawing_workflow import new_design
from test_release_validation import order_spec_fixture


class ShopPlanTest(unittest.TestCase):
    def test_grouped_weld_retains_ownership_and_exports_every_selected_segment(self):
        manual = dict(id='manual', kind='weld', face='内侧', view='flat',
                      points=[[0, 0], [0, 10]], method='点焊', requirement='两端')
        contacts = [
            dict(id='a', group='supports', member=2, family='long-edge', points=[[10, 10], [10, 30]]),
            dict(id='b', group='supports', member=3, family='long-edge', points=[[30, 10], [30, 30]]),
        ]
        batch = dict(id='group', kind='weld', face='内侧', view='flat',
                     contacts=contacts, method='断续焊', requirement='各 20 mm')
        draft = dict(number='批焊测试', revision='A', source='装配接触边', require_first_article=False,
                     operations=[manual, batch])
        part = dict(n=1, size=[50, 50])
        cfg = {}
        with Flask(__name__).app_context():
            plan, _ = normalize(draft, part, {}, cfg, catalog=lambda: {'contacts': contacts})
            self.assertEqual(plan['operations'][0], manual)
            self.assertEqual(plan['operations'][1]['contacts'], contacts)
            part.update(shop_plan=plan, shop_inspection=[])
            doc = ezdxf.new()
            annotate(doc, part, {})
            lines = doc.modelspace().query('LINE[layer=="OP_WELD"]')
            self.assertEqual({(tuple(e.dxf.start)[:2], tuple(e.dxf.end)[:2]) for e in lines},
                             {((0,0),(0,10)), ((10,10),(10,30)), ((30,10),(30,30))})
            book = load_workbook(io.BytesIO(workbook(part)))
            rows = list(book['工艺卡'].values)
            self.assertEqual(len(rows), 3)
            self.assertIn('断续焊', rows[2][7])
            self.assertIn('3', rows[2][6])
            cfg['shop_plans'] = {'1': dict(plan=plan, weld_contexts=weld_contexts(plan,part,{},cfg))}
            reversed_batch = {**batch, 'contacts': contacts[::-1]}
            repeated, _ = normalize({**draft, 'operations': [manual, reversed_batch]}, part, {}, cfg,
                                    catalog=lambda: self.fail('unexpected geometry read'))
            self.assertEqual(repeated, plan)
            # Exact saved contacts remain editable when the read-only geometry is partial.
            modified = {**batch, 'contacts': contacts[1:], 'requirement': '全长'}
            updated, _ = normalize({**draft, 'operations': [manual, modified]}, part, {}, cfg,
                                   catalog=lambda: {'contacts': []})
            self.assertEqual(updated['operations'][0], manual)
            self.assertEqual(updated['operations'][1], modified)
            cfg['shop_plans']['1']['plan'] = updated
            cfg['shop_plans']['1']['weld_contexts'] = weld_contexts(updated,part,{},cfg)
            repeated, _ = normalize(updated, part, {}, cfg, catalog=lambda: self.fail('unexpected geometry read'))
            self.assertEqual(repeated, updated)

    def test_grouped_weld_rejects_a_forged_contact(self):
        contact = dict(id='known', group='supports', member=2, family='edge', points=[[5, 5], [5, 25]])
        changed = {**contact, 'points': [[7, 5], [7, 25]]}
        batch = dict(id='group', kind='weld', face='内侧', view='flat', method='点焊',
                     requirement='两端', contacts=[changed])
        draft = dict(number='批焊测试', revision='A', source='装配接触边', require_first_article=False, operations=[batch])
        with Flask(__name__).app_context(), self.assertRaisesRegex(Exception, '接触边'):
            normalize(draft, dict(n=1, size=[50, 50]), {}, {}, catalog=lambda: {'contacts': [contact]})

    def test_weld_retry_requires_current_catalog_only_when_relevant_geometry_changes(self):
        contact = dict(id='edge-2', group='supports', member=2, family='edge', points=[[5, 5], [5, 25]])
        group = dict(id='group', kind='weld', face='内侧', view='flat', method='点焊',
                     requirement='两端', contacts=[contact])
        plan = dict(number='批焊测试', revision='A', source='装配接触边', require_first_article=False, operations=[group])
        part = dict(n=1, size=[50, 50], contact_basis='original')
        parts = {1:part, 2:dict(n=2, occurrence_key='support'), 3:dict(n=3, occurrence_key='unrelated')}
        cfg = {}
        cfg['shop_plans'] = {'1': dict(plan=plan, weld_contexts=weld_contexts(plan,part,parts,cfg))}
        cfg['decisions'] = {'3': {'supply':'buy'}}
        with Flask(__name__).app_context():
            kept, _ = normalize(plan,part,{},cfg,parts_by_number=parts,
                                catalog=lambda: self.fail('unrelated member caused a catalog lookup'))
            self.assertEqual(kept,plan)
            moved = dict(part,contact_basis='changed')
            moved_contact = dict(contact,points=[[6, 5], [6, 25]])
            catalog = lambda: {'contacts':[moved_contact]}
            with self.assertRaisesRegex(Exception,'接触边'):
                normalize(plan,moved,{},cfg,parts_by_number=parts,catalog=catalog)
            corrected = dict(plan,operations=[dict(group,contacts=[moved_contact])])
            verified, _ = normalize(corrected,moved,{},cfg,parts_by_number=parts,catalog=catalog)
            self.assertEqual(verified,corrected)
            cfg['shop_plans']['1'].pop('weld_contexts')
            with self.assertRaisesRegex(Exception,'接触边'):
                normalize(plan,part,{},cfg,parts_by_number=parts,catalog=lambda: {'contacts':[]})
            migrated, _ = normalize(plan,part,{},cfg,parts_by_number=parts,catalog=lambda: {'contacts':[contact]})
            self.assertEqual(migrated,plan)

    def test_current_revision_and_measured_outputs(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        step, _, _, _ = new_design(root)
        client = create_app(root/'orders', synchronous=True).test_client()
        with step.open('rb') as f:
            job = client.post('/api/jobs', data=dict(file=(f, step.name), material='SPCC')).json
        order='/api/jobs/'+job['id']
        spec=dict(order_spec_fixture(70,110,thickness=1.5),drawing='DK-110',drawing_revision='A')
        response=client.post(order+'/requirements',json=dict(run=client.get(order).json['run'],part=1,requirements=[],acceptance=spec))
        self.assertEqual(response.status_code,200,response.data)
        url = order+'/parts/1/shop-plan'
        res = client.get(url)
        self.assertEqual(res.status_code, 200, res.data)
        meta = res.json
        def key():
            return {k:meta[k] for k in ('run','version')}
        h = meta['holes'][0]
        ops = [dict(id='T1',kind='tap',holes=[h['id']],face='正面',base_diameter_mm=3.3,
                    thread='M4',pitch_mm=.7,through=True),
               dict(id='S1',kind='countersink',holes=[meta['holes'][1]['id']],face='反面',
                    base_diameter_mm=4,diameter_mm=6,angle_deg=90),
               dict(id='C1',kind='counterbore',holes=[meta['holes'][2]['id']],face='正面',
                    base_diameter_mm=4,diameter_mm=6,depth_mm=.6),
               dict(id='W1',kind='weld',face='内侧',view='flat',points=[[0,0],[0,15]],method='点焊',requirement='两端'),
               dict(id='F1',kind='finish',face='外侧',treatment='喷粉',requirement='黑色'),
               dict(id='D1',kind='dimension',view='flat',axis='x',points=[[0,0],[20,0]],
                    label='定位距离',nominal=20,minus=.1,plus=.2,unit='mm')]
        plan=dict(number='DK-110',revision='A',source='独立软件试件 A 版',require_first_article=True,operations=ops)
        old=key()
        for field,value in [('holes',['missing']),('face',''),('pitch_mm',0)]:
            invalid=[{**ops[0],field:value},*ops[1:]]
            r=client.put(url,json=dict(**old,plan=dict(plan,operations=invalid)))
            self.assertIn(r.status_code,(400,422))
        self.assertEqual(client.put(url,json=dict(**old,plan=dict(plan,revision='B'))).status_code,409)
        saved=client.put(url,json=dict(**old,plan=plan))
        self.assertEqual(saved.status_code,200,saved.data)
        meta=client.get(url).json
        self.assertFalse(meta['problem'],meta)
        self.assertEqual(client.put(url,json=dict(**old,plan=plan)).status_code,409)
        self.assertEqual(next(i['diameter'] for i in meta['holes'] if i['id']==h['id']),3.3)
        values={r['id']:(r['nominal'] if r['kind']=='numeric' else 'pass') for r in meta['inspection']}
        values['D1']=20.2
        def article(trial):
            return client.post(url+'/article',json=dict(**key(),trial=trial,values=values,inspector='测试',sample='试样 01',note='回归'))
        self.assertEqual(article(True).status_code,200)
        meta=client.get(url).json
        self.assertEqual(meta['article']['status'],'pass')
        recorded=next(r for r in meta['inspection'] if r.get('hole') and r['kind']=='numeric')
        self.assertEqual(meta['article']['results'][recorded['id']],'recorded')
        self.assertTrue(meta['article']['trial'])
        info=client.get(url.split('/parts/')[0]).json['parts'][0]
        self.assertFalse(info['reviewable'])
        self.assertEqual(client.post(order+'/release',json=dict(run=meta['run'],checked=True)).status_code,409)
        exported=client.get(url+'/download',query_string=key())
        self.assertEqual(exported.status_code,200,exported.data[:500])
        with zipfile.ZipFile(io.BytesIO(exported.data)) as z:
            for fname in [n for n in z.namelist() if n.endswith('.dxf')]:
                file=root/fname.split('/')[-1]
                file.write_bytes(z.read(fname))
                doc=ezdxf.readfile(file)
                ms=doc.modelspace()
                if '工程' in fname:
                    self.assertEqual(doc.header['$DWGCODEPAGE'],'ANSI_936')
                    self.assertTrue(any('定位距离' in e.dxf.text for e in ms.query('TEXT[layer=="QC_DIM"]')))
                    self.assertTrue(any('底孔 Ø4' in e.plain_text() for e in ms.query('TEXT[layer=="OP_CSINK"]')))
                    self.assertTrue(ms.query('CIRCLE[layer=="OP_CSINK"]'))
                    self.assertTrue(ms.query('LINE[layer=="OP_WELD"]'))
                    self.assertTrue(ms.query('TEXT[layer=="QC_DIM"]'))
                else:
                    self.assertFalse(ms.query('*[layer=="OP_CSINK"]'))
            book=load_workbook(io.BytesIO(z.read(next(n for n in z.namelist() if n.endswith('.xlsx')))))
            self.assertIn('检验表',book.sheetnames)
            self.assertIn('工艺卡',book.sheetnames)
            self.assertIn('20.2',str(list(book['检验表'].values)))
        values['D1']=20.21
        self.assertEqual(article(False).status_code,200)
        meta=client.get(url).json
        self.assertEqual(meta['article']['status'],'fail')
        self.assertEqual(len(meta['history']),2)
        def approve():
            return client.post(order+'/approve',json=dict(part=1,run=meta['run'],checked=True,reviewer='软件夹具',basis=plan['source']))
        self.assertEqual(approve().status_code,409)
        values['D1']=19.9
        self.assertEqual(article(False).status_code,200)
        meta=client.get(url).json
        self.assertEqual(meta['article']['status'],'pass')
        self.assertEqual(approve().status_code,200)
        values['D1']=21
        self.assertEqual(article(True).status_code,200)
        meta=client.get(url).json
        issued=client.post(order+'/release',json=dict(run=meta['run'],checked=True))
        self.assertEqual(issued.status_code,201,issued.data)
        with client.get(order+'/issues/'+issued.json['id']) as file:
            with zipfile.ZipFile(io.BytesIO(file.data)) as z:
                proof=json.loads(z.read('零件001/后工序与首件.json'))
                self.assertFalse(proof['shop_article']['trial'])
                self.assertEqual(proof['shop_article']['values']['D1'],19.9)
                self.assertIn('零件001/工艺卡与检验表.xlsx',z.namelist())
        values['D1']=20.01
        self.assertEqual(article(False).status_code,200)
        meta=client.get(url).json
        self.assertEqual(approve().status_code,200)
        self.assertEqual(client.get(order).json['task_stage'],'READY_TO_EXPORT')
        self.assertEqual(client.post(order+'/release',json=dict(run=meta['run'])).status_code,409)
        plan['source']+=' 修订加工说明'
        self.assertEqual(client.put(url,json=dict(**key(),plan=plan)).status_code,200)
        meta=client.get(url).json
        self.assertIsNone(meta['article'])
        self.assertEqual(len(meta['history']),5)
        self.assertEqual(client.post(order+'/release',json=dict(run=meta['run'],checked=True)).status_code,409)
        plan['operations']=[op for op in ops if op['kind']!='tap']
        self.assertEqual(client.put(url,json=dict(**key(),plan=plan)).status_code,200)
        meta=client.get(url).json
        self.assertEqual(next(i['diameter'] for i in meta['holes'] if i['id']==h['id']),4)
