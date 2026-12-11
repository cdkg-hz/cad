import io
import math
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPCAFControl import STEPCAFControl_Writer
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDocStd import TDocStd_Document
from OCP.TopLoc import TopLoc_Location
from OCP.XCAFDoc import XCAFDoc_DocumentTool
from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec

from app import create_app
from assembly_groups import build, material_conflicts


class AssemblyGroupIdentityTest(unittest.TestCase):
    def setUp(self):
        self.parts = []
        self.inventory = dict(identity_basis='xcaf-label-path', occurrences=[])
        self.config = dict(materials={}, decisions={}, part_edits={})

    def occurrence(self, key, definition, *numbers, mirror=False, **part_info):
        place = dict(matrix=[[-1 if mirror else 1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]])
        self.inventory['occurrences'].append(dict(occurrence_key=key, definition_id=definition,
            part_numbers=list(numbers), solid_count=len(numbers), placement=place))
        for sub_solid, n in enumerate(numbers, 1):
            self.parts.append(dict(n=n, occurrence_key=key, definition_id=definition, sub_solid=sub_solid,
                placement=place, kind='平板', state='material', thickness=2, size=[80, 40], material='',
                definition_name='PRODUCT 001', thickness_evidence={'confidence': 'flat_solid_verified'},
                **part_info))

    def groups(self, questions=(), aliases=None):
        return build('source', self.parts, self.inventory, self.config, questions, aliases)

    def test_repeated_definition_subsolid_and_mirror_are_independent(self):
        self.occurrence('1', 'a', 1, 2)
        self.occurrence('2', 'a', 3, 4)
        self.occurrence('3', 'a', 5, 6, mirror=True)
        self.occurrence('4', 'b', 7, 8)
        groups = self.groups()
        self.assertEqual([g['parts'] for g in groups], [[1, 3], [2, 4], [5], [6], [7], [8]])
        self.assertTrue(all(g['category'] == 'sheet' and '平板' in g['title'] and '80' in g['title']
                            for g in groups))
        self.assertEqual(len({g['id'] for g in groups}), 6)

    def test_partition_respects_manufacturing_and_does_not_reassign_aliases(self):
        self.occurrence('1', 'a', 1)
        self.occurrence('2', 'a', 2)
        self.occurrence('3', 'a', 3)
        original, = self.groups()
        aliases = {original['id']: '门板'}
        self.assertEqual(self.groups(aliases=aliases)[0]['alias'], '门板')
        self.config['decisions']['1'] = dict(operations=['mark'])
        self.config['part_edits']['3'] = dict(hole_diameters=[2])
        self.assertEqual([g['parts'] for g in self.groups(aliases=aliases)], [[1], [2], [3]])
        self.assertTrue(all(not g['alias'] for g in self.groups(aliases=aliases)))

    def test_legacy_and_partial_identity_never_merge_unmatched_or_synthetic_parts(self):
        self.occurrence('1', 'a', 1)
        self.occurrence('2', 'a', 2)
        self.occurrence('3', 'a', 3)
        self.inventory['occurrences'][2]['part_numbers'] = []
        self.parts.append(dict(self.parts[0], n=1000001, source_n=1, view_source_n=1))
        questions = [dict(kind='material', parts=[1], compatible_parts=[1, 2, 3, 1000001])]
        groups = self.groups(questions)
        self.assertEqual([g['parts'] for g in groups], [[1, 2], [3], [1000001]])
        self.assertEqual([g['material_parts'] for g in groups], [[1], [], []])
        self.assertEqual(build('source', self.parts, None, self.config, questions), [])

    def test_contradictory_source_and_supply_candidates_are_not_bulk_eligible(self):
        self.occurrence('1', 'a', 1, source_materials=['SPCC', 'SUS304'])
        self.occurrence('2', 'b', 2, supply_candidate='buy')
        self.occurrence('3', 'c', 3, supply_candidate='outsource')
        self.occurrence('4', 'd', 4)
        self.config['part_edits']['4'] = dict(local_edges={'changes': [1]})
        groups = self.groups([dict(kind='material', parts=[1, 2, 3, 4])])
        self.assertEqual([g['category'] for g in groups], ['sheet', 'purchase', 'outsource', 'sheet'])
        self.assertTrue(all(not g['material_parts'] for g in groups))

    def test_selected_material_must_agree_with_existing_source_evidence(self):
        self.occurrence('1', 'a', 1, source_materials=['SPCC'])
        self.occurrence('2', 'b', 2)
        groups = self.groups([dict(kind='material', parts=[1, 2])])
        self.assertEqual(material_conflicts(self.parts, self.config, groups, [1, 2], 'SUS304'), [1])
        self.assertEqual(material_conflicts(self.parts, self.config, groups, [1, 2], 'SPCC'), [])

    def test_shared_or_scaled_placement_identity_degrades_to_singletons(self):
        self.occurrence('1', 'a', 1)
        self.occurrence('2', 'a', 2)
        self.occurrence('3', 'a', 3)
        self.occurrence('4', 'a', 4)
        self.inventory['occurrences'][2]['part_numbers'] = [2, 3]
        self.inventory['occurrences'][3]['placement']['matrix'][0][0] = 2
        groups = self.groups([dict(kind='material', parts=[1, 2, 3, 4])])
        self.assertEqual([g['parts'] for g in groups], [[1], [2], [3], [4]])
        self.assertEqual([g['material_parts'] for g in groups], [[1], [], [], []])

    def test_placeholder_export_filenames_use_measured_titles(self):
        names = ('____.stp', 'CM______.stp', 'CM______-901.stp', '测试封板 CM-901.step')
        for n, name in enumerate(names, 1):
            self.occurrence(str(n), f'def-{n}', n)
            self.parts[-1].update(definition_name=name, occurrence_name=name, part_name=name)
        self.assertEqual([g['title'] for g in self.groups()],
                         ['平板 · 80 × 40 mm'] * 3 + ['测试封板 CM-901'])

    def test_unnamed_unfold_pending_ribs_show_a_measured_model_dimension(self):
        for n, length in enumerate((1484.0, 725.0), 1):
            self.occurrence(str(n), f'def-{n}', n)
            self.parts[-1].update(size=None, kind='折弯件', definition_name='____.stp',
                                  occurrence_name='NAUO23', part_name='____.stp',
                                  formed_bends=[dict(points=[[4, 16, -2], [4, 16-length, -2]],
                                                     angle=90, radius=1.2)])
        titles = [g['title'] for g in self.groups()]
        self.assertIn('1484 mm', titles[0])
        self.assertIn('725 mm', titles[1])


class AssemblyMeshTest(unittest.TestCase):
    def test_large_assembly_keeps_the_complete_faces_of_a_simple_panel(self):
        from OCP.BRep import BRep_Builder
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeTorus
        from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
        from OCP.TopoDS import TopoDS_Compound
        from model_view import mesh

        builder, compound = BRep_Builder(), TopoDS_Compound()
        builder.MakeCompound(compound)
        builder.Add(compound, BRepPrimAPI_MakeBox(30, 40, 2).Shape())
        torus = BRepPrimAPI_MakeTorus(12, 3).Shape()
        for index in range(100):
            placement = gp_Trsf()
            placement.SetTranslationPart(gp_Vec(40*(1+index%10),40*(index//10),0))
            builder.Add(compound, torus.Moved(TopLoc_Location(placement)))
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp)/'assembly.step'
            writer = STEPControl_Writer()
            writer.Transfer(compound,STEPControl_AsIs)
            self.assertEqual(writer.Write(str(file)),IFSelect_RetDone)
            assembled = mesh(file,0)
        self.assertEqual(len({triangle[3] for triangle in assembled['triangles']}),101)
        self.assertEqual(sum(t[3]==1 for t in assembled['triangles']),12)


class AssemblyGroupApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = tempfile.TemporaryDirectory()
        cls.addClassCleanup(fixture.cleanup)
        step = Path(fixture.name)/'Assembly.stp'
        doc = TDocStd_Document(TCollection_ExtendedString('BinXCAF'))
        tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
        assembly = tool.NewShape()
        for name, dimensions, placements in [
            ('门板 A', (80, 40, 2), [(0, 0), (150, 1)]),
            ('隔板 B', (60, 32, 1), [(300, 0)]),
            ('螺栓', (6, 6, 12), [(450, 0)]),
        ]:
            label = tool.AddShape(BRepPrimAPI_MakeBox(*dimensions).Shape(), False)
            TDataStd_Name.Set_s(label, TCollection_ExtendedString(name, True))
            for offset, rotated in placements:
                transform = gp_Trsf()
                if rotated:
                    transform.SetRotation(gp_Ax1(gp_Pnt(), gp_Dir(0, 0, 1)), math.radians(37))
                transform.SetTranslationPart(gp_Vec(offset, 0, 0))
                tool.AddComponent(assembly, label, TopLoc_Location(transform))
        tool.UpdateAssemblies()
        writer = STEPCAFControl_Writer()
        assert writer.Transfer(doc)
        assert writer.Write(str(step)) == IFSelect_RetDone
        cls.step = step.read_bytes()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.client = create_app(self.root, synchronous=True).test_client()
        self.url = self.upload()

    def upload(self):
        response = self.client.post('/api/jobs', data={
            'file': (io.BytesIO(self.step), '装配.step'), 'intake': '1',
        })
        self.assertEqual(response.status_code, 201, response.json)
        return '/api/jobs/' + response.json['id']

    def read(self, url=None):
        response = self.client.get((url or self.url) + '?brief=1')
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json['state'], 'done', response.json.get('error'))
        return response.json

    def post_material(self, run, numbers, **extra):
        payload = dict(run=run, parts=numbers, material='SPCC', evidence='工单 Rev.B', **extra)
        return self.client.post(self.url + '/group-material', json=payload)

    def test_alias_is_job_local_and_survives_recalculation(self):
        job = self.read()
        group = next(g for g in job['assembly_groups'] if len(g['parts']) == 2)
        self.assertEqual(group['title'], '门板 A')
        self.assertEqual(self.client.get(self.url).json['assembly_groups'], job['assembly_groups'])
        alias = dict(run=job['run'], group=group['id'], alias='左侧门板', expected_alias='')
        response = self.client.post(self.url + '/group-alias', json=alias)
        self.assertEqual(response.status_code, 200, response.json)
        conflict = self.client.post(self.url + '/group-alias', json=dict(alias, alias='旧窗口输入'))
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json['alias'], '左侧门板')
        renamed = self.read()
        self.assertEqual(renamed['run'], job['run'])
        self.assertEqual([p['signoff_key'] for p in renamed['parts']], [p['signoff_key'] for p in job['parts']])
        self.assertEqual(self.client.post(self.url + '/recalculate', json={'run': job['run']}).status_code, 200)
        recalculated = self.read()
        self.assertEqual(next(g for g in recalculated['assembly_groups'] if g['id'] == group['id'])['alias'], '左侧门板')
        self.assertEqual(self.client.post(self.url + '/group-alias', json=alias).status_code, 409)
        self.assertTrue(all(not g['alias'] for g in self.read(self.upload())['assembly_groups']))

    def test_group_answer_checks_the_live_membership_after_a_same_run_review(self):
        job = self.read()
        group = next(g for g in job['assembly_groups'] if len(g['parts']) == 2)
        first, second = group['parts']
        question = next(q for q in job['intake']['questions'] if q['kind'] == 'material' and first in q['parts'])
        result = self.client.post(self.url+'/return-review',json=dict(
            part=second,run=job['run'],reviewer='复核员',basis='本单复测',note='此位置需单独核对'))
        self.assertEqual(result.status_code, 200, result.json)
        answer = dict(run=job['run'], question=question['id'], parts=[first,second], value='SPCC',
                      evidence='工单 Rev.B', assembly_group=group['id'])
        rejected = self.client.post(self.url+'/answers',json=answer)
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(rejected.json['reason'], 'group')
        self.assertEqual(self.read()['run'], job['run'])
        conflict = self.post_material(job['run'], [first, second])
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json['conflicts'], [second])
        current_group = next(g for g in self.read()['assembly_groups'] if first in g['parts'])
        missing_basis = dict(answer,parts=[first],assembly_group=current_group['id'],evidence='')
        self.assertEqual(self.client.post(self.url+'/answers',json=missing_basis).status_code, 400)
        accepted = self.client.post(self.url+'/answers',json=dict(answer,parts=[first],assembly_group=current_group['id']))
        self.assertEqual(accepted.status_code, 200, accepted.json)

    def test_bulk_material_validates_all_and_schedules_a_single_partial_run(self):
        job = self.read()
        groups = job['assembly_groups']
        repeated = next(g for g in groups if len(g['parts']) == 2)
        other_sheet = next(g for g in groups if g['category'] == 'sheet' and g is not repeated)
        buy = next(g for g in groups if g['category'] == 'purchase')['parts'][0]
        selected = [repeated['material_parts'][0], other_sheet['material_parts'][0]]
        unselected = repeated['material_parts'][1]
        assert len({next(p['thickness'] for p in job['parts'] if p['n'] == n) for n in selected}) == 2
        invalid = self.post_material(job['run'], selected + [buy, 918])
        self.assertEqual(invalid.status_code, 409, invalid.json)
        self.assertEqual(invalid.json['conflicts'], [buy, 918])
        self.assertEqual(invalid.json['reason'], 'material')
        self.assertEqual(self.read()['run'], job['run'])
        result = self.post_material(job['run'], selected)
        self.assertEqual(result.status_code, 200, result.json)
        new = self.read()
        self.assertNotEqual(new['run'], job['run'])
        self.assertEqual(new['run'], result.json['run'])
        with closing(sqlite3.connect(self.root/'workshop.sqlite')) as db:
            attempts = db.execute('SELECT run,previous_run FROM job_attempts WHERE job=?', (job['id'],)).fetchall()
        self.assertCountEqual(attempts, [(job['run'], None), (new['run'], job['run'])])
        for n in selected:
            self.assertEqual(new['intake']['decisions'][str(n)]['material_source'], '工单 Rev.B')
        self.assertEqual(next(p['material'] for p in new['parts'] if p['n'] == unselected), '')
        retry = self.post_material(job['run'], selected)
        self.assertEqual(retry.status_code, 409, retry.json)
        self.assertEqual(retry.json['reason'], 'run')
        self.assertEqual(self.post_material(new['run'], [unselected, selected[0]]).status_code, 409)
        self.assertEqual(self.read()['run'], new['run'])
