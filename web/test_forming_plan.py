import io
import json
import os
from pathlib import Path
from shutil import copyfile
import tempfile
import unittest
import zipfile
from shapely.geometry import Polygon,box


class FormingGeometryTests(unittest.TestCase):
    def test_seams_share_stock_and_preserve_holes(self):
        from forming_parts import divide
        stock=Polygon(box(0,0,100,60).exterior.coords,[box(7,8,11,12).exterior.coords])
        pieces=divide(stock,[dict(points=[[40,0],[40,60]],gap_mm=1),dict(points=[[40.5,30],[100,30]],gap_mm=0)])
        self.assertEqual(len(pieces),3)
        self.assertAlmostEqual(sum(p.area for p in pieces),stock.area-60)
        self.assertEqual(sum(len(p.interiors) for p in pieces),1)
        for seam in [[[9,0],[9,60]],[[20,2],[20,60]],[[0,0],[100,0]]]:
            with self.assertRaises(ValueError):
                divide(stock,[dict(points=seam,gap_mm=0)])

    def test_hem_changes_only_terminal_edge(self):
        from forming_parts import apply_hem
        stock=box(0,0,80,60)
        bend=dict(points=[[0,53],[80,53]],angle=180)
        out=apply_hem(stock,bend,dict(side='left',flat_mm=6.4))
        self.assertEqual(out.bounds,(0,0,80,59.4))
        self.assertAlmostEqual(out.area,80*59.4)

    def test_gap_only_cuts_the_selected_arm_of_a_concave_blank(self):
        from forming_parts import divide
        stock=box(0,0,80,40).difference(box(10,10,85,15))
        parts=divide(stock,[dict(points=[[40,0],[40,10]],gap_mm=2)])
        self.assertAlmostEqual(sum(p.area for p in parts),stock.area-20)

    def test_separate_station_and_order_for_each_clipped_fold(self):
        from forming_plan import assess,normalize
        from test_brake_clearance import bend,fixture,corners
        b=bend('B1',50)
        b['points'][1][1]=40
        base=dict(bends=[b],formed_bends=[],outline=[corners(0,0,100,40)],thickness=1)
        seq=[dict(id='P2-B1',flip=False,moving_side='left'),dict(id='P1-B1',flip=False,moving_side='right')]
        plan=normalize(dict(number='T',revision='A',source='夹具',order_source='夹具折序',
            seams=[dict(points=[[0,20],[100,20]],gap_mm=0)],assembly=dict(status='independent',source='数字板坯'),
            setup_source='数字工位',setup_verified=True,sequence=seq,brake=fixture(*seq)))
        def report():
            return assess(base,plan,{'n':1},{'part_edits':{}},{},None)[2]
        result=report()
        self.assertEqual(result['issues'],[],result)
        self.assertEqual([r['steps'][0]['moving_side'] for r in result['brake_members']],['right','left'])
        plan['sequence'][1]['id']='B1'
        self.assertEqual(report()['status'],'blocked')


class OrderFormingTests(unittest.TestCase):
    def test_source_assembly_intersection_and_edited_assembly_hold(self):
        from app import create_app
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from OCP.STEPControl import STEPControl_AsIs,STEPControl_Writer
        from OCP.gp import gp_Pnt
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        step=root/'assembly.step'
        writer=STEPControl_Writer()
        for x in (0,15,70):
            writer.Transfer(BRepPrimAPI_MakeBox(gp_Pnt(x,0,0),20,10,2).Shape(),STEPControl_AsIs)
        writer.Write(str(step))
        client=create_app(root/'orders',synchronous=True).test_client()
        with step.open('rb') as stream:
            job=client.post('/api/jobs',data=dict(file=(stream,step.name),material='SPCC')).json
        base='/api/jobs/'+job['id']+'/parts/1/forming-plan'
        meta=client.get(base).json
        def preview(mate,seams):
            plan=dict(meta['plan'],number='ASSEMBLY',revision='A',source='数字装配尺寸',
                      assembly=dict(status='checked',source='源件标称装配位置',parts=[mate]),seams=seams)
            return client.post(base+'/preview',json=dict(run=meta['run'],version=meta['version'],plan=plan)).json['report']
        hit=preview(2,[])
        self.assertEqual(hit['status'],'blocked',hit)
        pair,=hit['assembly_pairs']
        self.assertAlmostEqual(pair['overlap_mm3'],100)
        for actual,expected in zip(pair['center_mm'],[17.5,5,1]):
            self.assertAlmostEqual(actual,expected)
        self.assertEqual(preview(3,[])['status'],'clear')
        w,h=meta['size']
        changed=preview(3,[dict(points=[[w/2,0],[w/2,h]],gap_mm=0)])
        self.assertEqual(changed['status'],'blocked')
        self.assertTrue(any('成形实体' in msg for msg in changed['issues']))

    def test_recompute_from_original_split_release_and_block_missing_hem_basis(self):
        from app import create_app
        from test_drawing_workflow import new_design
        from reference_dxf import profile
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        step,*_=new_design(root)
        client=create_app(root/'orders',synchronous=True).test_client()
        with step.open('rb') as src:
            job=client.post('/api/jobs',data=dict(file=(src,step.name),material='SPCC',intake='1')).json
        url='/api/jobs/'+job['id']
        base=url+'/parts/1/forming-plan'
        def action(plan,preview=False):
            meta=client.get(base).json
            post=client.post if preview else client.put
            return post(base+('/preview' if preview else ''),json=dict(run=meta['run'],version=meta['version'],plan=plan))
        meta=client.get(base).json
        w,h=meta['size']
        old=meta['run']
        plan=dict(meta['plan'],number='SPLIT',revision='A',source='数字夹具',assembly=dict(status='independent',source='独立板坯'),
                  seams=[dict(points=[[w/2,0],[w/2,h]],gap_mm=1)])
        check=action(plan,True)
        self.assertEqual(check.status_code,200,check.data)
        self.assertEqual(check.json['report']['status'],'clear',check.json)
        res=action(plan)
        self.assertEqual(res.status_code,200,res.data)
        info=client.get(url).json
        self.assertEqual(info['state'],'done',info.get('error'))
        self.assertEqual(len(info['parts']),2,[(p['n'],p.get('forming_error')) for p in info['parts']])
        self.assertTrue(all(p['forming_count']==2 and p.get('dxf_validation',{}).get('passed') for p in info['parts']))
        self.assertEqual(sum(p['holes'] for p in info['parts']),5)
        self.assertEqual(client.get(base+'/download',query_string=dict(run=old)).status_code,409)
        download=client.get(base+'/download',query_string=dict(run=info['run']))
        self.assertEqual(download.status_code,200,download.data[:200])
        with zipfile.ZipFile(io.BytesIO(download.data)) as z:
            for i in (1,2):
                dxf=root/f'piece{i}.dxf'
                dxf.write_bytes(z.read(f'板坯{i:02}/切割.dxf'))
                self.assertAlmostEqual(profile(dxf)['envelope_mm'][0],(w-1)/2)
        from test_release_validation import order_spec_fixture
        child=info['parts'][1]['n']
        def order_action(name,part=1,**fields):
            return client.post(url+'/'+name,json=dict(part=part,run=client.get(url).json['run'],**fields))
        self.assertTrue(all(p.get('intake_pending') for p in info['parts']))
        operation=next(q for q in info['intake']['questions'] if q['kind']=='operations')
        answered=order_action('answers',question=operation['id'],parts=[1],value=[],evidence='数字件无附加工序')
        self.assertEqual(answered.status_code,200,answered.data)
        order_action('settings',order_sets=1,assembly_note='数字试件的两块板坯独立交付')
        for num in [1,child]:
            spec=dict(order_spec_fixture(*sorted([(w-1)/2,h]),thickness=1.5),drawing='SPLIT',drawing_revision='A')
            reply=order_action('requirements',num,requirements=[],acceptance=spec)
            self.assertEqual(reply.status_code,200,reply.data)
        self.assertTrue(client.get(base).json['context_stale'])
        self.assertEqual(action(plan).status_code,200)
        for num in [1,child]:
            result=order_action('approve',num,checked=True,reviewer='数字夹具',basis='独立板坯尺寸及孔位')
            self.assertEqual(result.status_code,200,result.data)
        issued=order_action('release',checked=True)
        self.assertEqual(issued.status_code,201,issued.data)
        official=next((root/'orders'/job['id']/'issued').glob('*.zip'))
        with zipfile.ZipFile(official) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(len([path for path in z.namelist() if path.endswith('/成形方案.json') or path.endswith('/拆缝与折弯.json')]),2,z.namelist())
            from openpyxl import load_workbook
            self.assertIn('板坯与折序',load_workbook(io.BytesIO(z.read(next(name for name in z.namelist() if name.endswith('.xlsx'))))).sheetnames)
        if dest:=os.environ.get('FORMING_ISSUE_PROOF'):
            copyfile(official,dest)
            copyfile(step,Path(dest).with_name('数字两板坯原件.step'))
        order_action('requirements',requirements=[],acceptance=None)
        plan.update(seams=[],added_bends=[dict(points=[[0,h-3],[w,h-3]],angle=180,radius=0,direction='UP')],
                    sequence=[dict(id='A1',flip=False,moving_side='left')],order_source='夹具工序一',
                    hems=[dict(bend='A1',side='left',flat_mm=2.5,return_mm=3,deduction_mm=.4,source='',datum='',verified=False)])
        r=action(plan)
        self.assertEqual(r.status_code,200,r.data)
        info=client.get(url).json
        self.assertEqual(len(info['parts']),1)
        part=info['parts'][0]
        self.assertEqual(part['size'],[w,h-.5])
        self.assertIn('压死边',part['forming_problem'])
        self.assertIn('刀模',part['forming_problem'].replace('下模','刀模'))
        self.assertEqual(client.post(url+'/approve',json=dict(part=1,run=info['run'],checked=True)).status_code,409)
        self.assertEqual(client.post(url+'/release',json=dict(run=info['run'],checked=True)).status_code,409)
        plan['added_bends']=[]
        plan['sequence']=[]
        plan['hems']=[]
        self.assertEqual(action(plan).status_code,200)
        self.assertEqual(client.get(url).json['parts'][0]['size'],[w,h])
