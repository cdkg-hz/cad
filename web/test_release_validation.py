import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

from app import create_app


def order_spec_fixture(width, length, material='SPCC', thickness=2):
    """An explicit software fixture. No factory acceptance is implied."""
    return dict(drawing='自动化测试图 A01', drawing_revision='V1', material=material,
                thickness_mm=thickness, short_side_mm=width, long_side_mm=length,
                size_tolerance_mm=.02, thickness_tolerance_mm=.01,
                process_source='自动化测试工艺卡 V1', machine='测试切割工位', tooling='测试切割头')


class ReleaseValidationTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.client = create_app(self.root / 'orders', synchronous=True).test_client()
        source = self.root / 'plate.stp'
        writer = STEPControl_Writer()
        writer.Transfer(BRepPrimAPI_MakeBox(80, 40, 2).Shape(), STEPControl_AsIs)
        writer.Write(str(source))
        with source.open('rb') as stream:
            result = self.client.post('/api/jobs', data={'file': (stream, source.name), 'material': 'SPCC'})
        self.assertEqual(result.status_code, 201)
        self.job_id = result.json['id']
        self.url = '/api/jobs/' + self.job_id
        self.job = self.client.get(self.url).json
        self.folder = self.root / 'orders' / self.job_id / self.job['run']

    def test_named_review_keeps_return_and_approval_alongside_automatic_checks(self):
        form = dict(run=self.job['run'], part=1, reviewer='数字验收员', note='核对原图要求',
                    basis='独立测试基准图 A01', checked=True)
        self.assertEqual(self.client.post(self.url+'/approve',json={**form,'reviewer':''}).status_code,400)
        self.assertEqual(self.client.post(self.url+'/return-review',json=form).status_code,200)
        current = self.client.get(self.url).json['parts'][0]
        self.assertEqual(current['part_stage'],'REJECTED')
        self.assertTrue(current['dxf_validation']['passed'])
        self.assertEqual(self.client.post(self.url+'/approve',json=form).status_code,200)
        report = self.client.get(self.url+'/quality-report',query_string=dict(run=form['run'])).json
        self.assertEqual([r['result'] for r in report['parts'][0]['review_records']],['returned','approved'])
        self.assertTrue(all(r['reviewer']==form['reviewer'] and r['basis']==form['basis'] and r['recorded_at']
                            for r in report['parts'][0]['review_records']))
        self.assertEqual(report['metrics']['manual_approval']['rate'],.5)
        self.assertEqual(report['parts'][0]['quality_level'],'B')

    def test_uncertain_source_units_cannot_be_signed(self):
        for filename in ('summary.json', 'result.json'):
            path = self.folder / filename
            result = json.loads(path.read_text(encoding='utf8'))
            result['source_units'] = {'status': 'unknown', 'automatic_release_allowed': False}
            path.write_text(json.dumps(result), encoding='utf8')
        brief = self.client.get(self.url + '?brief=1').json
        self.assertEqual(brief['source_units']['status'], 'unknown')
        self.assertFalse(brief['parts'][0]['reviewable'])
        response = self.client.post(self.url + '/approve', json={'run': self.job['run'], 'part': 1, 'checked': True})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.client.get(self.url + '/package').status_code, 409)

    def test_order_spec_and_approval_are_both_required_for_grade_a(self):
        def post(action, **fields):
            active = self.client.get(self.url + '?brief=1').json['run']
            return self.client.post(self.url + '/' + action, json=dict(run=active, part=1, **fields))

        self.assertEqual(post('approve', checked=True, reviewer='回归测试', basis='独立样板轮廓').status_code, 200)
        self.assertFalse(self.client.get(self.url).json['production_ready'])
        self.assertEqual(post('release', checked=True).status_code, 409)
        self.assertEqual(post('requirements', requirements=[], acceptance=order_spec_fixture(35, 80)).status_code, 200)
        part = self.client.get(self.url).json['parts'][0]
        self.assertEqual(part['quality_level'], 'C')
        self.assertEqual(post('approve', checked=True).status_code, 409)
        self.assertEqual(post('requirements', requirements=[], acceptance=order_spec_fixture(40, 80)).status_code, 200)
        self.assertEqual(self.client.get(self.url).json['parts'][0]['quality_level'], 'B')
        self.assertEqual(post('approve', checked=True, reviewer='回归测试', basis='独立样板轮廓').status_code, 200)
        accepted = self.client.get(self.url).json
        self.assertEqual(accepted['parts'][0]['quality_level'], 'A')
        self.assertTrue(accepted['production_ready'])
        with self.client.get(self.url + '/parts/1/qualified-dxf', query_string={'run': accepted['run']}) as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(hashlib.sha256(response.data).hexdigest(), accepted['parts'][0]['dxf_validation']['sha256'])
        receipt, = self.client.get(self.url + '/downloads').json
        self.assertEqual((receipt['version'], receipt['part'], receipt['sha256']),
                         (accepted['run'], 1, accepted['parts'][0]['dxf_validation']['sha256']))
        with (self.folder.parent/'source.stp').open('ab') as stream:
            stream.write(b'\n/* changed after verification */\n')
        changed=self.client.get(self.url).json
        self.assertFalse(changed['production_ready'])
        self.assertEqual(self.client.get(self.url + '/parts/1/qualified-dxf',query_string={'run':changed['run']}).status_code,409)

    def test_changed_cut_invalidates_approval_and_checked_download(self):
        part = self.job['parts'][0]
        candidate = self.folder / '1-cut.dxf'
        proof = part['dxf_validation']
        self.assertTrue(proof['passed'], proof)
        self.assertEqual(proof['source_dxf_sha256'], hashlib.sha256(candidate.read_bytes()).hexdigest())
        approval = dict(run=self.job['run'], part=1, checked=True, reviewer='回归测试', basis='独立样板轮廓')
        self.assertEqual(self.client.post(self.url + '/approve', json=approval).status_code, 200)
        with self.client.get(self.url + '/package') as response:
            self.assertEqual(response.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                dxf = next(name for name in archive.namelist() if name.endswith('.dxf'))
                self.assertEqual(hashlib.sha256(archive.read(dxf)).hexdigest(), proof['sha256'])
        import ezdxf
        doc = ezdxf.readfile(candidate)
        doc.units = 1
        doc.saveas(candidate)
        changed = self.client.get(self.url + '?brief=1').json
        self.assertFalse(changed['parts'][0]['signed'])
        self.assertFalse(changed['production_ready'])
        self.assertEqual(changed['parts'][0]['quality_level'], 'C')
        self.assertEqual(self.client.post(self.url + '/approve', json=approval).status_code, 409)
        self.assertEqual(self.client.get(self.url + '/package').status_code, 409)

    def test_rounded_final_mark_must_still_match_the_order(self):
        def post(action, **fields):
            run = self.client.get(self.url).json['run']
            return self.client.post(self.url+'/'+action,json=dict(run=run,part=1,**fields))
        self.assertEqual(post('settings',order_sets=1,output_profile={'decimal_places':3}).status_code,200)
        edit = dict(part_name='测试定位板',per_set=1,evidence='数字测试',classification='make',
                    processes=[dict(kind='mark',label='定位',view='flat',x=10.00049,y=10,x2=20.00049,y2=10)])
        self.assertEqual(post('edit',edit=edit,material='SPCC').status_code,200)
        rows = [dict(kind='mark',label='定位线',source='独立工单',count=1,segments=[[10.00145,10,20.00145,10]])]
        self.assertEqual(post('requirements',requirements=rows,acceptance=order_spec_fixture(40,80)).status_code,200)
        current = self.client.get(self.url).json
        check, = current['parts'][0]['checks']
        self.assertEqual(check['state'],'blocked')
        self.assertEqual(post('approve',checked=True,confirmed=[check['id']]).status_code,409)
        self.assertEqual(self.client.get(self.url+'/parts/1/qualified-dxf',query_string={'run':current['run']}).status_code,409)
        self.assertEqual(post('release',checked=True).status_code,409)

    def test_settings_to_qualified_inch_dxf_keeps_physical_size(self):
        import ezdxf
        from ezdxf import bbox
        def post(action,**fields):
            run = self.client.get(self.url).json['run']
            return self.client.post(self.url+'/'+action,json=dict(run=run,part=1,**fields))
        profile = dict(units='inch',decimal_places=7,layers={'CUT':'LASER'})
        self.assertEqual(post('settings',order_sets=1,output_profile=profile).status_code,200)
        self.assertEqual(post('requirements',requirements=[],acceptance=order_spec_fixture(40,80)).status_code,200)
        self.assertEqual(post('approve',checked=True,reviewer='回归测试',basis='英寸输出样板基准').status_code,200)
        job = self.client.get(self.url).json
        with self.client.get(self.url+'/parts/1/qualified-dxf',query_string={'run':job['run']}) as response:
            self.assertEqual(response.status_code,200)
            path = self.root/'download.dxf'
            path.write_bytes(response.data)
        doc = ezdxf.readfile(path)
        self.assertEqual(doc.units,1)
        self.assertEqual({e.dxf.layer for e in doc.modelspace()},{'LASER'})
        box = bbox.extents(doc.modelspace())
        for length,expected in zip(sorted((box.size.x,box.size.y)),(40,80)):
            self.assertAlmostEqual(length*25.4,expected,places=5)

    def test_signoff_identifies_both_source_and_delivered_cut_bytes(self):
        import work_orders
        job = dict(id='order',digest='source',revision=1)
        part = {'n':1,'material':'SPCC','classification':'make','geometry_signature':'same geometry'}
        def key(source,delivered):
            proof = {'source_dxf_sha256': source,'sha256': delivered}
            return work_orders.signed_part_key(job,{},dict(part,dxf_validation=proof),'engine')
        self.assertNotEqual(key('a','b'),key('x','b'))
        self.assertNotEqual(key('a','b'),key('a','y'))
