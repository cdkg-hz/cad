import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import intake_recipes
from app import create_app
from guided_settings import setup_row




class OperationSuggestionsTest(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(part_edits={}, decisions={}, rules=[])
        self.part = dict(n=1, part_name='面板', occurrence_key='board', classification='make',
                         kind='平板', size=[50, 30], thickness=2, material='')

    def row(self, digest='a' * 64):
        return setup_row(self.cfg, self.part, digest)

    def test_generic_holes_and_unassociated_hardware_leave_operation_unknown(self):
        self.part['hole_features'] = [dict(id='H001', diameter=3), dict(id='H002', diameter=3)]
        self.cfg['reference_decisions'] = {'ref': dict(supply='buy', model='BSO-M3')}
        self.cfg['requirements'] = {'1': [dict(kind='hole', label='圆孔', count=2, diameter=3, source='本件图')]}
        row = self.row()
        self.assertIsNone(row['operations'])
        self.assertEqual(row['operation_evidence'], [])

    def test_only_current_punch_sites_and_compatible_host_links_are_suggested(self):
        self.part['punch_sites'] = [dict(id='old', status='needs_confirmation'),
                                   dict(id='bridge', status='needs_confirmation'), dict(id='ambiguous', status='ambiguous')]
        self.part['hardware_links'] = [dict(unit='fixture1', model='BSO-M3', hole_id='H001', fitting_parts=[2]),
                                     dict(unit='fixture2', model='BSO-M3', hole_id='H002', fitting_parts=[3])]
        self.cfg['decisions'] = {'1': dict(punch_sites={'old': dict(choice='skip'), 'absent': dict(choice='tool:1')}),
                                 '3': dict(supply='make')}
        row = self.row()
        self.assertEqual(row['required_operations'], [])
        self.assertEqual([(e['kind'], e['targets']) for e in row['operation_evidence'] if e['status'] == 'suggested'],
                         [('press', ['H001']), ('punch', ['bridge'])])

    def test_current_requirements_and_drawing_have_scope_and_stale_records_stay_locked(self):
        mark = dict(kind='mark', label='图纸打标', face='内侧', x=1, y=2, x2=3, y2=4)
        self.cfg.update(drawing_workflow={'1': dict(number='P01', revision='B', source='本单出图', processes=[mark])},
                        part_edits={'1': dict(processes=[mark])}, requirements={'1': [
                            dict(kind='punch', count=2, label='冲桥', source='工单附件 A'),
                            dict(kind='hole', count=1, hole_ids=['H001'], label='BSO 安装底孔', source='工单附件 B')]})
        row = self.row()
        self.assertEqual(row['required_operations'], ['mark'])
        self.assertEqual({e['kind'] for e in row['operation_evidence'] if e['status'] == 'confirmed'},
                         {'press', 'punch', 'mark'})
        self.part['drawing_workflow_problem'] = '图纸已换版'
        new_row = self.row()
        self.assertEqual(new_row['required_operations'], ['mark'])
        self.assertTrue(any(e['kind'] == 'mark' and e['status'] == 'review' for e in new_row['operation_evidence']))
        self.assertFalse(any(e['kind'] == 'mark' and e['status'] == 'confirmed' for e in new_row['operation_evidence']))

    def test_explicit_zero_punch_requirement_suppresses_geometric_suggestion(self):
        self.part['punch_sites'] = [dict(id='bridge', status='needs_confirmation')]
        self.cfg['requirements'] = {'1': [dict(kind='punch', count=0, label='整件数冲工位', source='本单工序表')]}
        row = self.row()
        self.assertIsNone(row['operations'])
        self.assertEqual([(e['kind'], e['status']) for e in row['operation_evidence']], [('punch', 'review')])

    def test_explicit_shop_plan_treatment_is_current_unless_the_plan_is_stale(self):
        self.cfg['shop_plans'] = {'1': dict(plan=dict(number='P01', revision='B', source='本单车间工艺', operations=[
            dict(kind='finish', treatment='激光打标'), dict(kind='finish', treatment='喷涂'), dict(kind='tap')]))}
        row = self.row()
        self.assertEqual([(e['kind'], e['status']) for e in row['operation_evidence']], [('mark', 'confirmed')])
        self.part['shop_problem'] = '图号已换版'
        row = self.row()
        self.assertEqual([(e['kind'], e['status']) for e in row['operation_evidence']], [('mark', 'review')])

if __name__ == '__main__':
    unittest.main()
