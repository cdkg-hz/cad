import json
from contextlib import closing
import math
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import ezdxf

from app import create_app
from batch_process import check_segments,cut_lines,cut_references,prepare
from dxf_validation import _measure
from test_drawing_workflow import new_design


class BatchCutTest(unittest.TestCase):
    def test_slanted_open_cut_cannot_retrace_the_stock_after_rounding(self):
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        path=root/'sloped.dxf'
        doc=ezdxf.new(units=4)
        doc.layers.new('CUT')
        doc.layers.new('CUT_OPEN')
        ms=doc.modelspace()
        ms.add_lwpolyline([(0,0),(100,33),(100,100),(0,67)],close=True,dxfattribs={'layer':'CUT'})
        doc.saveas(path)
        refs=cut_references(doc,[])
        seed=next(r for r in refs if r['points'][0]==[0,0] and r['points'][1]==[100,33])
        line=cut_lines({'cut_refs':refs},dict(refs=[seed['id']],anchor='middle',angle=0,length=5))[0]
        line['selected']=True
        check_segments([line],'cut_open',[],path)
        self.assertIn('重叠',line['problem'])
        ms.add_line(*line['points'],dxfattribs={'layer':'CUT_OPEN'})
        report={'failures':[]}
        _measure(doc,report,'source')
        self.assertIn('duplicate_cut',[issue['code'] for issue in report['failures']])

    def test_preview_overlap_and_replace_only_owned_lines(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        step, *_ = new_design(root)
        data = root / 'jobs'
        client = create_app(data, synchronous=True).test_client()
        with step.open('rb') as stream:
            job = client.post('/api/jobs', data=dict(file=(stream, step.name), material='SPCC',
                                                     intake='1', reuse='no')).get_json()
        url = '/api/jobs/' + job['id']
        endpoint = url + '/parts/1/batch-process'
        def state():
            return client.get(url).get_json()
        run = state()['run']
        response = client.get(endpoint, query_string={'run':run})
        self.assertEqual(response.status_code, 200, response.data)
        refs = response.json['cut_refs']
        ref = next(edge for edge in refs if math.isclose(math.dist(*edge['points']),110,abs_tol=.01))
        params = dict(run=run, kind='cut_open', refs=[ref['id']], anchor='middle', angle=0, length=5)
        preview = client.post(endpoint+'/preview', json=params)
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertIn('重叠', preview.json['lines'][0]['problem'])
        self.assertFalse(preview.json['token'])
        for angle in (90,-90):
            params['angle']=angle
            preview = client.post(endpoint+'/preview', json=params)
            if preview.json['token']:
                break
        self.assertTrue(preview.json['token'],preview.json)
        self.assertEqual(state()['run'],run)
        tampered = dict(params, length=6, token=preview.json['token'])
        self.assertEqual(client.post(endpoint+'/apply', json=tampered).status_code,409)

        def change_order_during_check(*args):
            checked = prepare(*args)
            with closing(sqlite3.connect(data/'workshop.sqlite')) as db, db:
                config=json.loads(db.execute('SELECT config FROM jobs WHERE id=?',(job['id'],)).fetchone()[0])
                config['assembly_note']='另一位操作者刚补充的备注'
                db.execute('UPDATE jobs SET config=? WHERE id=?',(json.dumps(config),job['id']))
            return checked

        with patch('batch_process.prepare',side_effect=change_order_during_check):
            raced=client.post(endpoint+'/apply',json=dict(params,token=preview.json['token']))
        self.assertEqual(raced.status_code,409,raced.data)
        self.assertEqual(state()['assembly_note'],'另一位操作者刚补充的备注')
        result = client.post(endpoint+'/apply', json=dict(params,token=preview.json['token']))
        self.assertEqual(result.status_code,200,result.data)
        run = state()['run']
        self.assertNotEqual(params['run'],run)
        self.assertEqual(client.post(endpoint+'/preview',json=params).status_code,409)
        model = client.get(endpoint,query_string={'run':run}).json
        record = model['saved'][0]
        self.assertEqual(record['kind'],'cut_open')
        params.update(run=run,group_id=record['id'])
        preview = client.post(endpoint+'/preview',json=params)
        self.assertTrue(preview.json['token'],preview.json)
        repeat = client.post(endpoint+'/apply',json=dict(params,token=preview.json['token']))
        self.assertTrue(repeat.json['unchanged'])
        params.update(length=8)
        preview = client.post(endpoint+'/preview',json=params)
        result = client.post(endpoint+'/apply',json=dict(params,token=preview.json['token']))
        self.assertEqual(result.status_code,200,result.data)
        path = data / job['id'] / state()['run'] / '1-cut.dxf'
        lines = ezdxf.readfile(path).modelspace().query('LINE[layer=="CUT_OPEN"]')
        self.assertEqual(len(lines),1)
        self.assertAlmostEqual(lines[0].dxf.start.distance(lines[0].dxf.end),8)

        # Simulate an older saved group's witness after the fixed plane changed.
        with closing(sqlite3.connect(data/'workshop.sqlite')) as db, db:
            config=json.loads(db.execute('SELECT config FROM jobs WHERE id=?',(job['id'],)).fetchone()[0])
            config['batch_processes']['1'][record['id']]['basis']='earlier fixed plane'
            db.execute('UPDATE jobs SET config=? WHERE id=?',(json.dumps(config),job['id']))
        current=state()
        self.assertIn('展开基准',current['parts'][0]['batch_process_problem'])
        self.assertFalse(current['parts'][0]['test_cut']['ready'])
