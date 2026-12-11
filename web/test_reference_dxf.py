import io
from pathlib import Path
import tempfile
import unittest

import ezdxf
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox,BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax2,gp_Pnt,gp_Dir
from OCP.STEPControl import STEPControl_Writer,STEPControl_AsIs

from app import create_app
from reference_dxf import compare_files,profile


class ReferenceDxfTest(unittest.TestCase):
    def test_ambiguous_and_non_mm_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'reference.dxf'
            doc=ezdxf.new(units=4)
            ms=doc.modelspace()
            ms.add_lwpolyline([(0,0),(80,0),(80,60),(0,60)],close=True)
            for x,y in [(10,10),(70,10),(10,50),(70,50)]:ms.add_circle((x,y),2)
            doc.saveas(p)
            report=compare_files(p,p,[])
            self.assertFalse(report['unique'])
            self.assertFalse(report['changes'])
            doc.units=1;doc.saveas(p)
            with self.assertRaises(ValueError):profile(p)

    def test_web_comparison_apply_and_stale_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            client=create_app(root/'jobs',synchronous=True).test_client()
            solid=BRepPrimAPI_MakeBox(80,60,1).Shape()
            for x,y in [(10,12),(33,15),(22,43),(61,36)]:
                axis=gp_Ax2(gp_Pnt(x,y,-1),gp_Dir(0,0,1))
                solid=BRepAlgoAPI_Cut(solid,BRepPrimAPI_MakeCylinder(axis,2,3).Shape()).Shape()
            writer=STEPControl_Writer();writer.Transfer(solid,STEPControl_AsIs)
            writer.Write(str(root/'plate.step'))
            result=client.post('/api/jobs',data=dict(file=(io.BytesIO((root/'plate.step').read_bytes()),'plate.step'),
                               shop='local',customer='test',material='SPCC'))
            self.assertEqual(result.status_code,201,result.data)
            id_=result.json['id'];url='/api/jobs/'+id_
            job=client.get(url).json;run=job['run']
            filename=root/'jobs'/id_/run/'1-cut.dxf'
            manual=ezdxf.readfile(filename);circles=list(manual.modelspace().query('CIRCLE'))
            self.assertEqual(len(circles),4)
            circles[0].dxf.radius=3;reference=root/'drawing.dxf';manual.saveas(reference)
            def compare(version,**data):
                return client.post(url+'/parts/1/reference-dxf',data=dict(run=version,file=(io.BytesIO(reference.read_bytes()),'版二.dxf'),**data))
            r=compare(run);self.assertEqual(r.status_code,200,r.data)
            self.assertTrue(r.json['unique']);self.assertEqual(list(r.json['changes'].values()),[6])
            self.assertEqual(compare(run,apply='yes').status_code,409)
            self.assertEqual(compare(run,apply='yes',checked='yes').status_code,200)
            self.assertEqual(compare(run).status_code,409)
            job=client.get(url).json
            self.assertTrue(job['parts'][0]['checks'])
            self.assertIn('SHA256',job['parts'][0]['checks'][0]['requirement']['source'])
            self.assertFalse(compare(job['run']).json['changes'])

