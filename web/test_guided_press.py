import io
import json
from pathlib import Path
import tempfile
import unittest

import ezdxf

from app import create_app
from guided_press import projection
from test_drawing_workflow import new_design


class GuidedPressTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        step, _, _, _ = new_design(root)
        self.data = root / 'workbench'
        self.client = create_app(self.data, synchronous=True).test_client()
        with step.open('rb') as file:
            response = self.client.post('/api/jobs', data=dict(file=(file, step.name), intake='1', material='SPCC', reuse='no'))
        self.assertEqual(response.status_code, 201, response.data)
        self.job_id = response.json['id']
        self.url = '/api/jobs/' + self.job_id
        self.flow = self.url + '/parts/1/guided-press'

    def job(self):
        return self.client.get(self.url).json

    def fetch(self):
        response = self.client.get(self.flow, query_string=dict(run=self.job()['run']))
        self.assertEqual(response.status_code, 200, response.data)
        return response.json

    def payload(self, ids, **fields):
        return dict(dict(run=self.job()['run'], hole_ids=ids, diameter=6.4, model='BSO-M4', face='内侧', source='分件图 A 版'), **fields)

    def submit(self, payload):
        preview = self.client.post(self.flow+'/preview', json=payload)
        self.assertEqual(preview.status_code, 200, preview.data)
        return self.client.post(self.flow+'/apply', json=dict(payload, token=preview.json['token'], confirmed=True))

    def test_preview_confirm_persists_individual_holes_and_preserves_unrelated_edits(self):
        initial = self.fetch()
        first, second, third = initial['groups'][0]['hole_ids'][:3]
        base = dict(part=1, run=initial['run'], edit=dict(classification='make', part_name='测试安装板', evidence='原图',
                    hole_diameters={third: 5}, processes=[dict(kind='note', view='flat', label='保留原备注')]))
        saved = self.client.post(self.url+'/edit', json=base)
        self.assertEqual(saved.status_code, 200, saved.data)
        payload = self.payload([first, second])
        preview = self.client.post(self.flow+'/preview', json=payload)
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertEqual(preview.json['status'], 'ready')
        self.assertEqual(self.job()['run'], payload['run'])
        self.assertEqual(self.client.post(self.flow+'/apply', json=payload).status_code, 409)
        self.assertEqual(self.client.post(self.flow+'/apply', json=dict(payload, token=preview.json['token'], diameter=6, confirmed=True)).status_code, 409)
        result = self.submit(payload)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(self.client.post(self.flow+'/preview', json=payload).status_code, 409)
        current = self.job()
        saved = current['parts'][0]
        self.assertEqual(saved['edit']['hole_diameters'], {first: 6.4, second: 6.4, third: 5})
        self.assertEqual([op['hole_id'] for op in saved['processes'] if op['kind']=='press'], [first, second])
        self.assertEqual(saved['processes'][0]['label'], '保留原备注')
        repeated = self.submit(self.payload([second, first]))
        self.assertEqual(repeated.status_code, 200, repeated.data)
        self.assertTrue(repeated.json['unchanged'])
        self.assertEqual(self.job()['run'], current['run'])
        self.assertEqual(self.client.post(self.flow+'/preview', json=self.payload([first], model='另一规格')).status_code, 409)
        self.assertEqual(self.client.post(self.flow+'/preview', json=self.payload([first, third])).status_code, 409)
        dxf = ezdxf.readfile(self.data/self.job_id/current['run']/'1-cut.dxf')
        self.assertEqual(sorted(circle.dxf.radius for circle in dxf.modelspace().query('CIRCLE')), [2, 2, 2.5, 3.2, 3.2])

    def test_diameter_only_can_be_completed_and_external_changes_require_recheck(self):
        hole = self.fetch()['groups'][0]['hole_ids'][0]
        saved = self.submit(self.payload([hole], model='', face=''))
        self.assertEqual(saved.status_code, 200, saved.data)
        pending = self.job()['parts'][0]
        self.assertEqual(pending['guided_press_pending'], 1)
        self.assertFalse(pending['reviewable'])
        self.assertFalse(pending['processes'])
        self.assertEqual(self.fetch()['saved'][hole]['status'], 'pending')
        done = self.submit(self.payload([hole]))
        self.assertEqual(done.status_code, 200, done.data)
        current = self.job()
        part = current['parts'][0]
        self.assertEqual(part['guided_press_pending'], 0)
        note = dict(kind='note',view='flat',label='一般编辑追加工艺说明')
        edit = dict(part['edit'], processes=[*part['processes'], note])
        changed = self.client.post(self.url+'/edit', json=dict(run=current['run'], part=1, edit=edit))
        self.assertEqual(changed.status_code, 200, changed.data)
        current = self.job()
        part = current['parts'][0]
        self.assertEqual(part['guided_press_pending'], 0)
        self.assertIn(note,part['processes'])
        edit = dict(part['edit'], processes=[])
        changed = self.client.post(self.url+'/edit', json=dict(run=current['run'], part=1, edit=edit))
        self.assertEqual(changed.status_code, 200, changed.data)
        self.assertEqual(self.job()['parts'][0]['guided_press_pending'], 1)
        restored = self.submit(self.payload([hole]))
        self.assertEqual(restored.status_code, 200, restored.data)
        self.assertEqual(len(self.job()['parts'][0]['processes']), 1)
        previous = self.job()
        changed_material = self.client.post(self.url+'/material', json=dict(run=previous['run'], part=1, material='SECC', evidence='更换材料复测'))
        self.assertEqual(changed_material.status_code, 200, changed_material.data)
        self.assertEqual(self.job()['parts'][0]['guided_press_pending'], 1)
        rechecked = self.submit(self.payload([hole], source='SECC 的新版工艺图'))
        self.assertEqual(rechecked.status_code, 200, rechecked.data)
        self.assertEqual(self.job()['parts'][0]['guided_press_pending'], 0)

    def test_cut_only_keeps_diameter_and_clears_only_selected_pending_rows(self):
        first, second, pressed = self.fetch()['groups'][0]['hole_ids'][:3]
        self.assertEqual(self.submit(self.payload([first, second], diameter_only=True)).status_code, 200)
        self.assertEqual(self.submit(self.payload([pressed])).status_code, 200)
        payload = self.payload([first], model='', face='', cut_only=True)
        preview = self.client.post(self.flow+'/preview', json=payload)
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertEqual(preview.json['status'], 'cut')
        mismatch = self.client.post(self.flow+'/apply',
            json=dict(payload, cut_only=False, token=preview.json['token'], confirmed=True))
        self.assertEqual(mismatch.status_code, 409)
        self.assertEqual(self.submit(payload).status_code, 200)
        part = self.job()['parts'][0]
        self.assertEqual(part['edit']['hole_diameters'], {first: 6.4, second: 6.4, pressed: 6.4})
        self.assertEqual(part['guided_press_pending'], 1)
        self.assertEqual(set(self.fetch()['saved']), {second, pressed})
        response = self.client.post(self.flow+'/preview', json=self.payload([pressed], cut_only=True))
        self.assertEqual(response.status_code, 409)

    def test_cut_only_can_be_approved_and_downloaded_as_qualified_dxf(self):
        hole = self.fetch()['groups'][0]['hole_ids'][0]
        self.assertEqual(self.submit(self.payload([hole], diameter_only=True)).status_code, 200)
        self.assertEqual(self.submit(self.payload([hole], model='', face='', cut_only=True)).status_code, 200)
        self.assertFalse(self.fetch()['saved'])
        answer = self.client.post(self.url+'/answers', json=dict(
            run=self.job()['run'], question='revise:operations', parts=[1], value=[]))
        self.assertEqual(answer.status_code, 200, answer.data)
        # Ordinary cutting remains available with the part explicitly set to have no added operations.
        repeat = self.submit(self.payload([hole], cut_only=True))
        self.assertTrue(repeat.json['unchanged'])
        job = self.job()
        part = job['parts'][0]
        short, long = sorted(part['dxf_validation']['measured']['size_mm'])
        acceptance = dict(drawing='试件图', drawing_revision='A', material='SPCC', process_source='测试工艺卡',
                          machine='测试激光机', tooling='测试工具', short_side_mm=short, long_side_mm=long,
                          thickness_mm=part['thickness'], size_tolerance_mm=.01, thickness_tolerance_mm=.01)
        result = self.client.post(self.url+'/requirements', json=dict(
            run=job['run'], part=1, requirements=[], acceptance=acceptance))
        self.assertEqual(result.status_code, 200, result.data)
        job = self.job()
        cut_url = self.url+'/parts/1/qualified-dxf'
        query = dict(run=job['run'])
        self.assertEqual(self.client.get(cut_url, query_string=query).status_code, 409)
        approval = self.client.post(self.url+'/approve', json=dict(
            **query, part=1, checked=True, reviewer='回归测试', basis='只切孔的试件图'))
        self.assertEqual(approval.status_code, 200, approval.data)
        with self.client.get(cut_url, query_string=query) as response:
            self.assertEqual(response.status_code, 200, response.data[:100])
            doc = ezdxf.read(io.TextIOWrapper(io.BytesIO(response.data), encoding='utf8'))
            self.assertEqual(sorted(round(c.dxf.radius * 2, 4) for c in doc.modelspace().query('CIRCLE')),
                             [4, 4, 4, 4, 6.4])

    def test_unknown_ambiguous_and_invalid_inputs(self):
        initial = self.fetch()
        hole, other = initial['groups'][0]['hole_ids'][:2]
        self.assertEqual(self.client.get(self.flow).status_code, 409)
        for change, code in [({'hole_ids': ['H999']}, 409), ({'hole_ids': [hole, hole]}, 400),
                             ({'diameter': 10000}, 422), ({'diameter': 6.40001}, 400), ({'source': ''}, 400)]:
            self.assertEqual(self.client.post(self.flow+'/preview', json=self.payload([hole], **change)).status_code, code)
        detail = self.data/self.job_id/initial['run']/'1-detail.json'
        data = json.loads(detail.read_text(encoding='utf8'))
        feature = next(item for item in data['hole_features'] if item['id']==hole)
        neighbor = next(item for item in data['hole_features'] if item['id']==other)
        normal = feature['world_axis']
        feature['world_axis'] = [-value for value in normal]
        detail.write_text(json.dumps(data), encoding='utf8')
        denied = self.client.post(self.flow+'/preview', json=self.payload([hole,other]))
        self.assertEqual(denied.status_code, 422, denied.data)
        self.assertIn('朝向',denied.json['error'])
        feature['world_axis'] = normal
        center = feature['world_center']
        feature['world_center'] = neighbor['world_center']
        detail.write_text(json.dumps(data), encoding='utf8')
        denied = self.client.post(self.flow+'/preview', json=self.payload([hole]))
        self.assertEqual(denied.status_code, 422, denied.data)
        self.assertIn('重叠',denied.json['error'])
        feature['world_center'] = center
        feature.pop('world_axis')
        detail.write_text(json.dumps(data), encoding='utf8')
        denied = self.client.post(self.flow+'/preview', json=self.payload([hole]))
        self.assertEqual(denied.status_code, 422, denied.data)
        saved = self.submit(self.payload([hole], diameter_only=True))
        self.assertEqual(saved.status_code, 200, saved.data)

    def test_operations_and_foreign_proc_conflicts(self):
        initial = self.fetch()
        first, second = initial['groups'][0]['hole_ids'][:2]
        hole = next(item for item in initial['holes'] if item['id']==first)
        x,y,z = hole['world_center']
        unowned = dict(kind='press',model='其他五金',face='外侧',label='已有压铆工位',view='front',x=x,y=z)
        saved = self.client.post(self.url+'/edit', json=dict(run=initial['run'],part=1,edit=dict(processes=[unowned])))
        self.assertEqual(saved.status_code, 200, saved.data)
        conflict = self.client.post(self.flow+'/preview', json=self.payload([first,second]))
        self.assertEqual(conflict.status_code, 409, conflict.data)
        self.assertIn(first,conflict.json['error'])
        mislabeled = dict(unowned, hole_id=second, view='top', x=x, y=y)
        replaced = self.client.post(self.url+'/edit', json=dict(run=self.job()['run'],part=1,edit=dict(processes=[mislabeled])))
        self.assertEqual(replaced.status_code, 200, replaced.data)
        conflict = self.client.post(self.flow+'/preview', json=self.payload([first]))
        self.assertEqual(conflict.status_code, 409, conflict.data)
        self.assertIn(first,conflict.json['error'])
        current = self.job()
        removed = self.client.post(self.url+'/edit', json=dict(run=current['run'],part=1,edit={}))
        self.assertEqual(removed.status_code, 200, removed.data)
        answer = self.client.post(self.url+'/answers', json=dict(run=self.job()['run'],question='revise:operations',parts=[1],value=[]))
        self.assertEqual(answer.status_code, 200, answer.data)
        blocked = self.client.post(self.flow+'/preview', json=self.payload([first]))
        self.assertEqual(blocked.status_code, 409, blocked.data)

    def test_enlarged_hole_cannot_enter_bend_allowance(self):
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
        from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
        from OCP.gp import gp_Ax2, gp_Pnt, gp_Dir
        from test_guided_settings import uneven_channel

        axis = gp_Ax2(gp_Pnt(8, -1, 35), gp_Dir(0, 1, 0))
        hole = BRepPrimAPI_MakeCylinder(axis, 1, 4).Shape()
        step = self.data.parent/'formed.step'
        writer = STEPControl_Writer()
        writer.Transfer(BRepAlgoAPI_Cut(uneven_channel(), hole).Shape(), STEPControl_AsIs)
        writer.Write(str(step))
        with step.open('rb') as file:
            created = self.client.post('/api/jobs', data=dict(file=(file, step.name), intake='1', material='SPCC'))
        self.url = '/api/jobs/'+created.json['id']
        self.flow = self.url+'/parts/1/guided-press'
        response = self.client.post(self.url+'/guided-settings', json=dict(run=self.job()['run'], evidence='工艺表',
            rows=[dict(part=1, operations=['press'], bends=[dict(radius=1, thickness=2, deduction=2.5),
                                                            dict(radius=2, thickness=2, deduction=3.25)])]))
        self.assertEqual(response.status_code, 200, response.json)
        hid = self.fetch()['holes'][0]['id']
        for diameter in (9, 13.75):
            preview = self.client.post(self.flow+'/preview', json=self.payload([hid], diameter=diameter))
            self.assertEqual(preview.status_code, 422, preview.json)
            self.assertIn('折弯', preview.json['error'])
        self.assertEqual(self.client.post(self.flow+'/preview', json=self.payload([hid], diameter=5)).status_code, 200)

    def test_h002_top_uses_positive_world_y_with_svg_inversion_left_to_renderer(self):
        witness = dict(id='H002', x=241.7, y=252.2, diameter=3, world_center=[-450,641,0], world_axis=[0,0,-1])
        self.assertEqual(projection(witness, {'top','front','right'}), dict(view='top', x=-450, y=641))


if __name__ == '__main__':
    unittest.main()
