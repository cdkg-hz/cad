import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from app import create_app
from test_drawing_workflow import new_design
from test_intake_hardware import write_fitted_plate
from test_release_validation import order_spec_fixture


class TrialCutTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.client = create_app(self.root/'orders', synchronous=True).test_client()

    def upload(self, step, material):
        with step.open('rb') as stream:
            result = self.client.post('/api/jobs', data={
                'file': (stream, step.name), 'intake': '1', 'material': material, 'reuse': 'no'})
        self.assertEqual(result.status_code, 201, result.json)
        self.url = '/api/jobs/' + result.json['id']
        return self.job()

    def job(self):
        return self.client.get(self.url+'?brief=1').json

    def save(self, action, **fields):
        return self.client.post(self.url+'/'+action, json=dict(run=self.job()['run'], **fields))

    def download(self, part=None, run=None, name='test-dxf'):
        path = self.url + (f'/parts/{part}' if part is not None else '')
        return self.client.get(path+'/'+name, query_string=dict(run=run or self.job()['run']))

    def test_plain_holes_do_not_require_operations_or_formal_acceptance(self):
        source, *_ = new_design(self.root)
        job = self.upload(source, 'SPCC')
        part = job['parts'][0]
        self.assertTrue(part['dxf_validation']['passed'])
        self.assertTrue(part['test_cut']['ready'])
        self.assertTrue(job['test_cut']['ready'])
        self.assertFalse(part['signed'])
        self.assertEqual(self.download(1,name='qualified-dxf').status_code,409)
        with self.download(1) as cut:
            self.assertEqual(cut.status_code,200,cut.data[:200])
            self.assertEqual(hashlib.sha256(cut.data).hexdigest(),part['dxf_validation']['sha256'])
            self.assertIn('Content-Disposition',cut.headers)
        with self.download() as bundle, zipfile.ZipFile(io.BytesIO(bundle.data)) as archive:
            self.assertEqual(bundle.status_code,200)
            manifest=json.loads(archive.read('测试切割清单.json'))
            self.assertEqual((manifest['run'],len(manifest['parts'])),(job['run'],1))
            self.assertEqual([f for f in archive.namelist() if f.endswith('.dxf')],['零件001-测试切割.dxf'])
        accepted=self.save('requirements',part=1,requirements=[],acceptance=order_spec_fixture(1,1))
        self.assertEqual(accepted.status_code,200,accepted.json)
        self.assertEqual(self.job()['parts'][0]['quality_level'],'C')
        self.assertEqual(self.download(1).status_code,200)
        self.assertEqual(self.download(1,run=job['run']).status_code,409)
        active=self.job()
        path=self.root/'orders'/active['id']/active['run']/'1-validated.dxf'
        with path.open('ab') as stream:
            stream.write(b'\nmodified')
        self.assertEqual(self.download(1).status_code,409)

    def test_wrong_required_hole_blocks_test_cut(self):
        source, *_ = new_design(self.root)
        self.upload(source,'SPCC')
        saved=self.save('requirements',part=1,requirements=[
            dict(kind='hole',label='图纸指定孔',count=1,hole_ids=['H001'],diameter=7.2,source='核对图 A')])
        self.assertEqual(saved.status_code,200,saved.json)
        self.assertTrue(self.job()['parts'][0]['check_blockers'])
        self.assertFalse(self.job()['parts'][0]['test_cut']['ready'])
        self.assertEqual(self.download(1).status_code,409)

    def test_detected_punch_site_requires_an_associated_process_or_an_explicit_skip(self):
        source, *_ = new_design(self.root)
        self.upload(source,'SPCC')
        site=dict(id='P'+'a'*24,kind='formed_bridge',status='needs_confirmation',
                  footprint=[8,2],normal=[0,0,1],offset=2,world_center=[14,13,1],
                  flat_center=[14,13],flat_direction=[1,0],evidence='试验夹具的候选工位')

        def install_candidate():
            # Isolate a recognized-site gate on an already validated electronic blank.
            job=self.job()
            folder=self.root/'orders'/job['id']/job['run']
            for name in ('summary.json','result.json'):
                path=folder/name
                record=json.loads(path.read_text(encoding='utf8'))
                record['parts'][0]['punch_sites']=[site]
                path.write_text(json.dumps(record,ensure_ascii=False),encoding='utf8')
            return self.job()

        job=install_candidate()
        part=job['parts'][0]
        self.assertTrue(part['dxf_validation']['passed'])
        question=next(q for q in job['intake']['questions'] if q['kind']=='punch_site')
        self.assertEqual(self.download(1).status_code,409)
        missing_reason=self.save('answers',parts=[1],question=question['id'],value='skip')
        self.assertEqual(missing_reason.status_code,400)
        self.assertEqual(self.download(1).status_code,409)
        manual=self.save('answers',parts=[1],question=question['id'],value='manual',evidence='试验工位图')
        self.assertEqual(manual.status_code,200,manual.json)
        self.assertEqual(self.download(1).status_code,409)
        operation=dict(kind='punch',view='flat',label='试验数冲轴线',tool='试验模具',
                       direction='外侧凸',x=10,y=13,x2=18,y2=13)
        placed=self.save('edit',part=1,edit=dict(evidence='试验工位图',processes=[operation]))
        self.assertEqual(placed.status_code,200,placed.json)
        install_candidate()
        self.assertEqual(self.download(1).status_code,409)
        operation['site_id']=question['site_ids'][0]
        placed=self.save('edit',part=1,edit=dict(evidence='试验工位图',processes=[operation]))
        self.assertEqual(placed.status_code,200,placed.json)
        install_candidate()
        self.assertEqual(self.download(1).status_code,200)

    def test_hardware_candidate_can_be_explicitly_declined_with_a_reason(self):
        source=self.root/'fit.step'
        write_fitted_plate(source)
        job=self.upload(source,'SPCC')
        question=next(q for q in job['intake']['questions'] if q['kind']=='hardware')
        self.assertEqual(self.download(1).status_code,409)
        self.assertEqual(self.save('answers',parts=[1],question=question['id'],value='skip').status_code,400)
        handled=self.save('answers',parts=[1],question=question['id'],value='skip',
                          evidence='本独立试件此次仅切割，配合实体为参考')
        self.assertEqual(handled.status_code,200,handled.json)
        self.assertFalse(self.job()['parts'][0]['processes'])
        self.assertEqual(self.download(1).status_code,200)
        reconsidered=self.save('guided-settings',rows=[dict(part=1,operations=['press'])],
                               evidence='改为测试这组压铆')
        self.assertEqual(reconsidered.status_code,200,reconsidered.json)
        self.assertEqual(self.download(1).status_code,409)
