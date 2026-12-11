import io
import tempfile
import unittest
from pathlib import Path
import json

from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

from app import create_app
from intake import release_choices
from intake_bom import match
from test_guided_settings import bend_prism


class IntakeScopeTest(unittest.TestCase):
    def test_repeat_with_conflicting_released_materials_requires_order_decision(self):
        def issued(job,mat):
            return dict(job=job,config=json.dumps(dict(materials={'1':mat})))
        # Rows come from the newest signed edition first. Older editions of one order are superseded.
        records=[issued('latest','SPCC'),issued('latest','SUS304'),issued('second','SPCC')]
        self.assertEqual(release_choices(records),[records[0]])
        records.insert(0,issued('other-customer-order','SUS304'))
        self.assertEqual(len(release_choices(records)),2)

    def test_overlapping_bom_aliases_cannot_override_one_part(self):
        part=dict(n=1,part_name='封板',definition_name='PL-001',definition_id='A',sub_solid=1,thickness=2)
        rows=[dict(name='封板',material='SPCC',sheet='材料',row=2),dict(number='PL-001',material='SUS304',sheet='工艺',row=3)]
        result=match(rows,dict(parts=[part],references=[]),dict(decisions={}))
        self.assertEqual(len(result['conflicts']),2)
        self.assertEqual(result['matched'],[])


class IntakeFlowTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.client = create_app(self.root, synchronous=True).test_client()
        step = self.root / 'plate.step'
        writer = STEPControl_Writer()
        writer.Transfer(BRepPrimAPI_MakeBox(80, 40, 2).Shape(), STEPControl_AsIs)
        writer.Write(str(step))
        response = self.client.post('/api/jobs', data={
            'file': (io.BytesIO(step.read_bytes()), '门板.step'), 'intake': '1',
        })
        self.assertEqual(response.status_code, 201)
        self.url = '/api/jobs/' + response.json['id']

    def job(self):
        return self.client.get(self.url + '?brief=1').json

    def answer(self, kind, value, **extra):
        job = self.job()
        question = next(q for q in job['intake']['questions'] if q['kind'] == kind)
        return self.client.post(self.url + '/answers', json=dict(
            run=job['run'], question=question['id'], parts=[1], value=value,
            evidence='工单 A01 同版分件图', **extra))

    def test_one_step_then_only_missing_decisions(self):
        job = self.job()
        self.assertEqual(job['order_sets'], 1)
        self.assertEqual(job['parts'][0]['size'], [80.0, 40.0])
        self.assertTrue(job['parts'][0]['definition_id'])
        self.assertIn('material', [q['kind'] for q in job['intake']['questions']])
        self.assertEqual(self.answer('material','SPCC').status_code, 200)
        self.assertEqual(self.answer('operations',['mark']).status_code, 200)
        job = self.job()
        self.assertIn('mark', [q['kind'] for q in job['intake']['questions']])
        self.assertFalse(job['parts'][0]['reviewable'])
        stale = self.client.post(self.url+'/answers', json=dict(run='old',question='revise:operations',parts=[1],value=[]))
        self.assertEqual(stale.status_code, 409)
        edit = dict(part_name='门板',evidence='工单 A01 内侧定位',processes=[
            dict(kind='mark',label='内侧定位',face='内侧',view='flat',x=3,y=3,x2=9,y2=3)])
        res = self.client.post(self.url+'/edit',json=dict(run=job['run'],part=1,material='SPCC',edit=edit))
        self.assertEqual(res.status_code,200,res.json)
        result = self.job()
        self.assertEqual(result['intake']['questions'], [])
        self.assertTrue(result['parts'][0]['reviewable'])

    def test_procurement_counts_and_outsource_drawing(self):
        job = self.job()
        data = dict(run=job['run'],question='revise:supply',parts=[1],value='outsource',
                    model='PC-01',evidence='A01 采购单')
        self.assertEqual(self.client.post(self.url+'/answers',json=data).status_code,400)
        data['drawing_reference']='PC-01 Rev.B'
        self.assertEqual(self.client.post(self.url+'/answers',json=data).status_code,200)
        job=self.job()
        self.assertEqual(job['intake']['questions'],[])
        self.assertEqual(job['parts'][0]['classification'],'buy')
        self.assertEqual(job['intake']['purchases'][0]['quantity'],1)
        self.assertEqual(job['intake']['purchases'][0]['drawing_reference'],'PC-01 Rev.B')

    def test_order_bom_preview_and_apply(self):
        job=self.job()
        name=job['parts'][0]['definition_name']
        def send(material,apply):
            data=f'零件名称,材料,单套用量\n{name},{material},1\n不属本单,铝板,1\n'.encode('utf-8-sig')
            return self.client.post(self.url+'/intake-bom',data=dict(file=(io.BytesIO(data),'BOM.csv'),
                edition='A01 Rev.B',run=self.job()['run'],apply=apply))
        preview=send('SUS304','0')
        self.assertEqual([len(preview.json[k]) for k in ('matched','unmatched','conflicts')],[1,1,0])
        self.assertEqual(self.job()['run'],job['run'])
        self.assertEqual(send('SUS304','1').status_code,200)
        self.assertEqual(self.job()['parts'][0]['material'],'SUS304')
        self.assertEqual(len(send('SPCC','1').json['conflicts']),1)
        self.assertEqual(self.job()['parts'][0]['material'],'SUS304')
        self.assertEqual(len(list((self.root/job['id']/'order-documents').iterdir())),1)


class IntakeBendTest(unittest.TestCase):
    def test_missing_official_rule_then_order_only_deduction(self):
        with tempfile.TemporaryDirectory() as tmp:
            step = Path(tmp) / 'bend.step'
            writer = STEPControl_Writer()
            writer.Transfer(bend_prism([90]), STEPControl_AsIs)
            writer.Write(str(step))
            c=create_app(Path(tmp),synchronous=True).test_client()
            cfg=c.get('/api/rules').json
            cfg['rules']=[dict(material='SPCC',thickness=2,radius=2,deduction=2.0,flat=False,
                               single_bend=False,approved=False,source='旧样表试算')]
            self.assertEqual(c.put('/api/rules',json=cfg).status_code,200)
            with step.open('rb') as f:
                created=c.post('/api/jobs',data={'file':(f,'折弯件.step'),'intake':'1','material':'SPCC'}).json
            url='/api/jobs/'+created['id']
            j=c.get(url+'?brief=1').json
            self.assertFalse(j['parts'][0].get('size'))
            self.assertTrue(j['parts'][0]['formed_bends'])
            q=next(q for q in j['intake']['questions'] if q['kind']=='bend')
            self.assertEqual(c.post(url+'/answers',json=dict(run=j['run'],question=q['id'],parts=[1],value=2,
                evidence='工单正式试折记录 A01')).status_code,200)
            self.assertTrue(c.get(url+'?brief=1').json['parts'][0].get('size'))
            self.assertFalse(c.get('/api/rules').json['rules'][0]['approved'])
