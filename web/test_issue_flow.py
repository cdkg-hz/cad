import io
import hashlib
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from openpyxl import load_workbook
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
from app import create_app
from test_release_validation import order_spec_fixture


class IssueFlowTest(unittest.TestCase):
    def test_immutable_revision_repeat_order_and_stale_updates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            client = create_app(root/'data',synchronous=True).test_client()
            writer = STEPControl_Writer()
            writer.Transfer(BRepPrimAPI_MakeBox(80,40,2).Shape(),STEPControl_AsIs)
            writer.Write(str(root/'part.stp'))
            source = (root/'part.stp').read_bytes()
            def upload(sets, reuse='yes'):
                response = client.post('/api/jobs',data=dict(file=(io.BytesIO(source),'样板.stp'),
                    material='SPCC',order_sets=str(sets),reuse=reuse))
                self.assertEqual(response.status_code,201,response.data)
                return '/api/jobs/'+response.json['id']
            def job(url):
                return client.get(url+'?brief=1').json
            def action(url,name,**data):
                payload = dict(run=job(url)['run'],**data)
                return client.post(url+'/'+name,json=payload)
            first = upload(2)
            self.assertEqual(action(first,'release',checked=True).status_code,409)
            before = job(first)
            edit = dict(part_name='装配底板',per_set=3,evidence='工艺单 A01',classification='make',
                        processes=[dict(kind='mark',label='安装定位',view='flat',x=3,y=3,x2=9,y2=3)])
            self.assertEqual(action(first,'edit',part=1,material='SPCC',edit=edit).status_code,200)
            requirements=[dict(kind='mark',label='安装定位线',source='试制工单 A01',count=1,segments=[[3,3,9,3]])]
            self.assertEqual(action(first,'requirements',part=1,requirements=requirements,
                                    acceptance=order_spec_fixture(40,80)).status_code,200)
            confirmations=[row['id'] for row in job(first)['parts'][0]['checks']]
            stale = client.post(first+'/approve',json=dict(run=before['run'],part=1,checked=True))
            self.assertEqual(stale.status_code,409)
            self.assertEqual(action(first,'approve',part=1,checked=True,note='首件核准',confirmed=confirmations,
                                    reviewer='回归测试',basis='试制工单 A01').status_code,200)
            self.assertTrue(job(first)['production_ready'])
            issue = action(first,'release',checked=True)
            self.assertEqual(issue.status_code,201,issue.data)
            self.assertEqual(job(first)['task_stage'],'EXPORTED')
            self.assertEqual(job(first)['parts'][0]['part_stage'],'EXPORTED')
            archive_url=first+'/issues/'+issue.json['id']
            response=client.get(archive_url)
            archived=response.data
            response.close()
            with zipfile.ZipFile(io.BytesIO(archived)) as package:
                self.assertEqual(package.testzip(),None)
                for ext in ('.dxf','.dwg','.pdf','.xlsx'):
                    self.assertTrue(any(n.endswith(ext) for n in package.namelist()))
                workbook=load_workbook(io.BytesIO(package.read('生产清单.xlsx')),read_only=True)
                proof=json.loads(package.read('零件001/DXF校验.json'))
                self.assertEqual(proof['source_step_sha256'],hashlib.sha256(source).hexdigest())
                self.assertEqual(proof['review_records'][-1]['reviewer'],'回归测试')
                self.assertIn('自动化测试工艺卡 V1',list(workbook['工艺卡'].values)[1])
                self.assertEqual(workbook['零件清单']['H2'].value,6)
                self.assertEqual(workbook['工艺核对']['C2'].value,'试制工单 A01')
                self.assertIn('端点匹配 1/1',workbook['工艺核对']['D2'].value)
                workbook.close()
            if destination := os.environ.get('ISSUE_BENCHMARK_OUTPUT'):
                out=Path(destination)
                out.mkdir(parents=True,exist_ok=True)
                (out/'fixture-issue.zip').write_bytes(archived)
                (out/'source.step').write_bytes(source)
                version=job(first)['run']
                (out/'quality-report.json').write_bytes(client.get(first+'/quality-report',query_string=dict(run=version)).data)
                (out/'downloads.json').write_bytes(client.get(first+'/downloads').data)
            self.assertEqual(action(first,'release',checked=True).json['id'],issue.json['id'])
            second=upload(5)
            repeat=job(second)
            self.assertTrue(repeat['repeat_verified'])
            self.assertEqual(repeat['task_stage'],'READY_TO_EXPORT')
            self.assertEqual(repeat['parts'][0]['checks'][0]['id'],confirmations[0])
            self.assertEqual(repeat['parts'][0]['per_set'],3)
            self.assertEqual(action(second,'release',checked=False).status_code,201)
            separate=job(upload(5,reuse='no'))
            self.assertFalse(separate['production_ready'])
            self.assertEqual(separate['parts'][0]['per_set'],1)
            edit['per_set']=4
            self.assertEqual(action(first,'edit',part=1,edit=edit,material='SPCC').status_code,200)
            self.assertFalse(job(first)['production_ready'])
            self.assertEqual(action(first,'release',checked=True).status_code,409)
            response=client.get(archive_url)
            self.assertEqual(response.data,archived)
            response.close()
            issued_path = root/'data'/first.split('/')[-1]/'issued'/(issue.json['id']+'.zip')
            issued_path.write_bytes(b'replaced archive')
            prior_count = len(client.get(first+'/downloads').json)
            self.assertEqual(client.get(archive_url).status_code,409)
            self.assertEqual(len(client.get(first+'/downloads').json),prior_count)
