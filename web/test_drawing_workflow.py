"""An independent shop drawing and STEP for a new, asymmetric panel."""
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
import zipfile

import ezdxf
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
import numpy as np

from app import create_app


NUMBER = 'DK-110-07'
CENTERS = [(14, 11), (37, 15), (19, 48), (83, 39), (94, 58)]
DIAMETERS = [6.4, 4, 4, 6.4, 4]
MARKS = [(28, 28, 62, 28), (62, 28, 62, 40)]


def save_evidence(name, record):
    target=os.environ.get('DRAWING_WORKFLOW_PROOF')
    if target:
        path=Path(target)
        path.mkdir(exist_ok=True,parents=True)
        (path/name).write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf8')


def new_design(directory):
    """Create two inputs separately from the dimensions, without using any program output."""
    directory.mkdir(exist_ok=True, parents=True)
    solid = BRepPrimAPI_MakeBox(110, 70, 1.5).Shape()
    for x, y in CENTERS:
        axis = gp_Ax2(gp_Pnt(x, y, -1), gp_Dir(0, 0, 1))
        solid = BRepAlgoAPI_Cut(solid, BRepPrimAPI_MakeCylinder(axis, 2, 4).Shape()).Shape()
    writer = STEPControl_Writer()
    writer.Transfer(solid, STEPControl_AsIs)
    step = directory / (NUMBER + '.step')
    writer.Write(str(step))
    manual = ezdxf.new(units=4)
    sheet = manual.modelspace()
    sheet.add_lwpolyline([(0, 0), (110, 0), (110, 70), (0, 70)], close=True)
    circles = [sheet.add_circle(xy, d / 2).dxf.handle for xy, d in zip(CENTERS, DIAMETERS)]
    manual.layers.new('SCRIBE', dxfattribs={'color': 3})
    marks = [sheet.add_line(line[:2], line[2:], dxfattribs={'layer': 'SCRIBE'}).dxf.handle for line in MARKS]
    ref = directory / (NUMBER + '-A.dxf')
    manual.saveas(ref)
    return step, ref, circles, marks


def matching_holes(holes):
    # Distances to all four other holes identify each center even after a mirrored unfold.
    reference = np.asarray(CENTERS)
    actual = np.asarray([(h['x'], h['y']) for h in holes])
    def keys(points):
        return [tuple(sorted(np.linalg.norm(points - p, axis=1).round(3))) for p in points]
    observed = keys(actual)
    return [holes[observed.index(key)]['id'] for key in keys(reference)]


class DrawingWorkflowTest(unittest.TestCase):
    def test_signed_order_requires_consistent_drawing_edition(self):
        from test_release_validation import order_spec_fixture
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        step,ref,_,_=new_design(root)
        client=create_app(root/'workbench',synchronous=True).test_client()
        with step.open('rb') as f:
            job=client.post('/api/jobs',data=dict(file=(f,step.name),material='SPCC'))
        url='/api/jobs/'+job.json['id']
        flow=url+'/parts/1/drawing-workflow'
        meta=client.get(flow).json
        with ref.open('rb') as f:
            doc=client.post(flow+'/document',data=dict(file=(f,ref.name),number=NUMBER,revision='A',run=meta['run'])).json
        circles=doc['drawing']['circles']
        anchors=[dict(drawing=next(c['id'] for c in circles if (c['x'],c['y'])==xy),model=hid)
                 for xy,hid in zip(CENTERS[:3],matching_holes(meta['model']['holes']))]
        result=client.post(flow+'/apply',json=dict(run=meta['run'],document=doc['document']['id'],anchors=anchors,
                 circles=[anchors[0]['drawing']],lines=[],source='A 版数字试件',scope='order',confirmed=True))
        self.assertEqual(result.status_code,200,result.data)
        def post(action,**fields):
            run=client.get(url).json['run']
            return client.post(url+'/'+action,json=dict(run=run,part=1,**fields))
        def approve():
            p=client.get(url).json['parts'][0]
            return post('approve',checked=True,reviewer='软件回归',basis='数字试件',
                        confirmed=[c['id'] for c in p['checks']])
        spec=dict(order_spec_fixture(70,110,thickness=1.5),drawing=NUMBER,drawing_revision='B')
        self.assertEqual(post('requirements',requirements=[],acceptance=spec).status_code,200)
        denied=approve()
        self.assertEqual(denied.status_code,409,denied.data)
        self.assertIn('版次',denied.json['error'])
        spec['drawing_revision']='A'
        self.assertEqual(post('requirements',requirements=[],acceptance=spec).status_code,200)
        self.assertEqual(approve().status_code,200)
        issued=post('release',checked=True)
        self.assertEqual(issued.status_code,201,issued.data)
        with client.get(url+'/issues/'+issued.json['id']) as response:
            with zipfile.ZipFile(io.BytesIO(response.data)) as package:
                proof=json.loads(package.read('图纸工艺/零件001.json'))
                self.assertEqual(proof['revision'],'A')
                self.assertEqual(proof['hole_diameters'],{anchors[0]['model']:6.4})
        same_run=client.get(url).json['run']
        with ref.open('rb') as f:
            res=client.post(flow+'/document',data=dict(file=(f,ref.name),number=NUMBER,revision='B',run=same_run))
        self.assertEqual(res.status_code,200)
        single=client.get(url+'/parts/1/qualified-dxf',query_string=dict(run=same_run))
        batch=post('release',checked=True)
        self.assertEqual(single.status_code,409)
        self.assertEqual(batch.status_code,409)
        save_evidence('签发后换版.json',dict(number=NUMBER,original_revision='A',conflicting_acceptance='B',
                      conflicting_approval=dict(status=denied.status_code,reason=denied.json['error']),
                      signed_package=issued.status_code,prior_rule=proof,changed_to='B',
                      download_status=single.status_code,release_status=batch.status_code,
                      reason=client.get(url).json['parts'][0]['drawing_workflow_problem']))

    def test_import_select_apply_revision_and_reuse(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        step, ref, _, _ = new_design(root)
        client = create_app(root/'workbench', synchronous=True).test_client()
        def new_order():
            with step.open('rb') as f:
                job = client.post('/api/jobs', data=dict(file=(f, step.name), intake='1',
                                  material='SPCC', reuse='no'))
            self.assertEqual(job.status_code, 201, job.data)
            url = '/api/jobs/'+job.json['id']
            return url, url+'/parts/1/drawing-workflow', client.get(url).json['run']
        def upload(url, run, revision):
            with ref.open('rb') as f:
                res = client.post(url+'/document', data=dict(file=(f,ref.name), number=NUMBER,
                                  revision=revision, run=run))
            self.assertEqual(res.status_code, 200, res.data)
            return res.json
        url, flow, run = new_order()
        info = client.get(flow)
        self.assertEqual(info.status_code, 200, info.data)
        self.assertFalse(info.json['reusable'])
        doc = upload(flow, run, 'A')
        self.assertTrue(client.get(url).json['parts'][0]['drawing_workflow_problem'])
        drawing = doc['drawing']
        ids = [next(c['id'] for c in drawing['circles'] if abs(c['x']-x)<.001 and abs(c['y']-y)<.001) for x,y in CENTERS]
        model = matching_holes(info.json['model']['holes'])
        payload = dict(run=run, document=doc['document']['id'], source='新图号 A 版下料图', face='内侧',
                       scope='same_revision', anchors=[dict(drawing=d, model=m) for d,m in zip(ids[:3],model[:3])],
                       circles=[ids[0],ids[3]], lines=[l['id'] for l in drawing['lines'] if l['layer']=='SCRIBE'])
        no_basis=client.post(flow+'/preview',json=dict(payload,source=''))
        self.assertEqual(no_basis.status_code,400)
        self.assertGreaterEqual(client.post(flow+'/apply', json=payload).status_code,400)
        ambiguous = [payload['anchors'][0], *payload['anchors'][:2]]
        ambiguous_result=client.post(flow+'/preview',json=dict(payload,anchors=ambiguous))
        self.assertGreaterEqual(ambiguous_result.status_code,400)
        preview = client.post(flow+'/preview', json=payload)
        self.assertEqual(preview.status_code,200,preview.data)
        self.assertEqual(preview.json['hole_diameters'], {model[0]:6.4, model[3]:6.4})
        self.assertEqual(len(preview.json['processes']),2)
        applied = client.post(flow+'/apply',json=dict(payload, confirmed=True))
        self.assertEqual(applied.status_code,200,applied.data)
        updated = client.get(url).json
        self.assertFalse(updated['parts'][0]['drawing_workflow_problem'])
        self.assertEqual(updated['parts'][0]['check_blockers'],0)
        saved = root/'workbench'/updated['id']/updated['run']/'1-validated.dxf'
        cut = ezdxf.readfile(saved)
        self.assertEqual(sorted(round(c.dxf.radius*2,4) for c in cut.modelspace().query('CIRCLE')), sorted(DIAMETERS))
        self.assertEqual(len(cut.modelspace().query('LINE[layer=="MARK"]')),2)
        self.assertEqual(client.post(flow+'/apply',json=dict(payload,confirmed=True)).status_code,409)
        url2, flow2, run2 = new_order()
        d2 = upload(flow2, run2, 'A')['document']['id']
        rule, = client.get(flow2).json['reusable']
        used = client.post(flow2+'/reuse',json=dict(id=rule['id'], document=d2, run=run2, confirmed=True))
        self.assertEqual(used.status_code,200,used.data)
        two = client.get(url2).json
        self.assertFalse(two['parts'][0]['drawing_workflow_problem'])
        b = upload(flow2,two['run'],'B')['document']['id']
        self.assertNotEqual(b,d2)
        self.assertTrue(client.get(url2).json['parts'][0]['drawing_workflow_problem'])
        self.assertFalse(client.get(flow2).json['reusable'])
        self.assertEqual(client.post(flow2+'/reuse',json=dict(id=rule['id'], document=b,run=two['run'],confirmed=True)).status_code,409)
        self.assertEqual(client.post(url2+'/release',json=dict(run=two['run'],checked=True)).status_code,409)
        with self.subTest('supplemental process-table revision requires reconfirmation'):
            form=dict(run=updated['run'],role='工艺表',revision='A',
                      file=(io.BytesIO(b'process version A'),'process.csv'))
            res=client.post(flow+'/attachment',data=form)
            self.assertEqual(res.status_code,200,res.data)
            self.assertTrue(client.get(url).json['parts'][0]['drawing_workflow_problem'])
            self.assertEqual(client.get(flow+'/attachment/'+res.json['document']['id']).data,b'process version A')
            apply=client.post(flow+'/apply',json=dict(payload,run=updated['run'],scope='order',confirmed=True))
            self.assertEqual(apply.status_code,200,apply.data)
            self.assertFalse(client.get(url).json['parts'][0]['drawing_workflow_problem'])
            fresh, third, r3=new_order()
            upload(third,r3,'A')
            self.assertFalse(client.get(third).json['reusable'])
        with self.subTest('punch lines carry tooling and never move into laser cuts'):
            run=client.get(url).json['run']
            selection=dict(payload,run=run,scope='order',line_kind='punch',direction='内凸',tool='桥模 T1',
                           face='',circles=[],confirmed=True)
            self.assertEqual(client.post(flow+'/preview',json=dict(selection,tool='')).status_code,400)
            preview=client.post(flow+'/preview',json=selection)
            self.assertEqual(preview.json['restored_holes'],{model[0]:4,model[3]:4})
            self.assertEqual(len(preview.json['removed_processes']),2)
            res=client.post(flow+'/apply',json=selection)
            self.assertEqual(res.status_code,200,res.data)
            now=client.get(url).json
            self.assertEqual(now['parts'][0]['check_blockers'],0)
            self.assertEqual(now['parts'][0]['drawing_process']['processes'][0]['tool'],'桥模 T1')
            document=ezdxf.readfile(root/'workbench'/now['id']/now['run']/'1-validated.dxf')
            self.assertEqual(len(document.modelspace().query('LINE[layer=="PUNCH"]')),2)
            self.assertEqual(len(document.modelspace().query('LINE[layer=="MARK"]')),0)
            self.assertEqual([c.dxf.radius for c in document.modelspace().query('CIRCLE')],[2]*5)
            save_evidence('工艺反例和数冲回读.json',dict(no_source=dict(status=no_basis.status_code,reason=no_basis.json['error']),
                          ambiguous_anchors=dict(status=ambiguous_result.status_code,reason=ambiguous_result.json['error']),
                          punch_checks=now['parts'][0]['checks'],processes=now['parts'][0]['drawing_process']['processes'],
                          final_punch_count=2,final_mark_count=0,cutting_hole_diameters_mm=[2*c.dxf.radius for c in document.modelspace().query('CIRCLE')]))
