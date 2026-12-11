import tempfile
import unittest
from pathlib import Path

import ezdxf
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPCAFControl import STEPCAFControl_Writer
from OCP.STEPControl import STEPControl_AsIs
from OCP.TCollection import TCollection_ExtendedString as Name, TCollection_HAsciiString as Text
from OCP.TDataStd import TDataStd_Name
from OCP.TDocStd import TDocStd_Document
from OCP.TopLoc import TopLoc_Location
from OCP.XCAFDoc import XCAFDoc_DocumentTool

from app import create_app
from intake_hardware import associate
from intake_parts import sheet_recognition


def write_fitted_plate(path):
    doc=TDocStd_Document(Name('BinXCAF'))
    shapes=XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    materials=XCAFDoc_DocumentTool.MaterialTool_s(doc.Main())
    assembly=shapes.NewShape()
    TDataStd_Name.Set_s(assembly,Name('TEST-ASSEMBLY'))

    def add(shape,name):
        label=shapes.AddShape(shape,False)
        TDataStd_Name.Set_s(label,Name(name))
        shapes.AddComponent(assembly,label,TopLoc_Location())
        return label

    axis=gp_Ax2(gp_Pnt(18,13,0),gp_Dir(0,0,1))
    plate=BRepAlgoAPI_Cut(BRepPrimAPI_MakeBox(80,40,2).Shape(),
                          BRepPrimAPI_MakeCylinder(axis,1.5,2).Shape()).Shape()
    label=add(plate,'PL-001')
    materials.SetMaterial(label,Text('SPCC'),Text('sheet'),7.85,Text('density'),Text('g/cm3'))
    add(BRepPrimAPI_MakeCylinder(axis,2.2,6).Shape(),'BSO-M3-6')
    shapes.UpdateAssemblies()
    writer=STEPCAFControl_Writer()
    writer.SetNameMode(True)
    writer.SetMaterialMode(True)
    writer.Transfer(doc,STEPControl_AsIs)
    writer.Write(str(path))


class FittedPlateTest(unittest.TestCase):
    def test_confirmed_guide_changes_one_hole_and_material_change_withdraws_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/'scoped.step'
            write_fitted_plate(source)
            client=create_app(root,synchronous=True).test_client()
            rules=client.get('/api/rules').json
            rules['guides']=[dict(kind='press_hole',name='BSO-M3-6',material='SPCC',condition='验收样件',
                source='合成工单的试验规格',value='4.4',auto_match=True,thickness=2,face='正面',account='fixture')]
            self.assertEqual(client.put('/api/rules',json=rules).status_code,200)
            with source.open('rb') as fh:
                created=client.post('/api/jobs',data=dict(file=(fh,'renamed.step'),account='fixture',order_sets='3'))
            url='/api/jobs/'+created.json['id']

            def verify(diameter):
                job=client.get(url+'?brief=1').json
                self.assertEqual(job['state'],'done',job['error'])
                path=root/job['id']/job['run']/'1-cut.dxf'
                holes=ezdxf.readfile(path).modelspace().query('CIRCLE[layer=="CUT"]')
                self.assertEqual(len(holes),1)
                self.assertAlmostEqual(holes[0].dxf.radius*2,diameter,places=3)
                return job

            job=verify(4.4)
            self.assertEqual(job['parts'][0]['material'],'SPCC')
            self.assertEqual(job['parts'][0]['recognition']['category'],'recognized_sheet_metal')
            self.assertEqual(job['parts'][1]['recognition']['category'],'non_sheet_metal')
            self.assertEqual(job['parts'][0]['checks'][0]['state'],'match')
            self.assertEqual(job['parts'][0]['processes'][0]['face'],'正面')
            purchase,=job['intake']['purchases']
            self.assertEqual((purchase['per_set'],purchase['quantity'],purchase['installed_per_set']),(1,3,1))
            # Leave the physical fastener in procurement when the sheet changes stock.
            res=client.post(url+'/answers',json=dict(run=job['run'],parts=[1],
                question='revise:material',value='SUS304',evidence='本工单换材'))
            self.assertEqual(res.status_code,200)
            job=verify(3.0)
            self.assertEqual(job['parts'][0]['processes'],[])
            self.assertEqual(job['parts'][0]['checks'],[])
            question=next(q for q in job['intake']['questions'] if q['kind']=='hardware')
            self.assertEqual(question['options'],[])
            self.assertEqual(client.post(url+'/answers',json=dict(run=job['run'],parts=[1],
                question=question['id'],value=4.4,face='反面')).status_code,400)

    def test_two_fasteners_competing_for_one_hole_stay_unresolved(self):
        plate=dict(n=1,thickness=2,hole_features=[dict(id='h',diameter=3,world_center=[0,0,0],world_axis=[0,0,1])])
        fitting=dict(fitting_model='BSO-M3-6',fitting_axis=dict(origin=[0,0,0],axis=[0,0,1],limits=[0,6],radius=2.2))
        associate([plate,dict(fitting,n=2,supply_unit='A'),dict(fitting,n=3,supply_unit='B')])
        self.assertFalse(plate.get('hardware_links'))

    def test_procurement_or_names_alone_do_not_prove_non_sheet_geometry(self):
        part=dict(kind='采购件',fitting_model='BSO-M3-6')
        confirmed=dict(supply='buy',model='BSO-M3-6',supply_source='本单紧固件明细 V1')
        self.assertEqual(sheet_recognition(part,confirmed)['category'],'undetermined')
        part['fitting_axis']=dict(axis=[0,0,1],limits=[0,6],radius=2.2)
        self.assertEqual(sheet_recognition(part,{})['category'],'undetermined')
        self.assertEqual(sheet_recognition(part,confirmed)['category'],'non_sheet_metal')
        self.assertEqual(sheet_recognition(dict(thickness_evidence={'confidence':'candidate'}),{})['category'],
                         'suspected_sheet_metal')
