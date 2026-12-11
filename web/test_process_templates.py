"""Immutable process evidence and template-driven bend selection."""
from contextlib import closing
from datetime import date
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

from flask import Flask
from werkzeug.exceptions import Conflict

import shared_rules


MATERIAL = dict(id='stock-spcc', name='冷轧钢', grade='SPCC', source='测试板材记录 A',
                min_thickness_mm=.8, max_thickness_mm=2)
MACHINE = dict(id='press-a', name='折弯机 A', source='测试设备铭牌 A',
               min_thickness_mm=.8, max_thickness_mm=2, max_bend_length_mm=1600)
TOOLING = dict(id='die-a', name='模具 A', source='测试工装规格 A',
                min_thickness_mm=1, max_thickness_mm=1.5, max_bend_length_mm=1500)
LOCAL = dict(material='SPCC', thickness=1.2, radius=.5, deduction=2.04, flat=False, approved=True,
             source='本地另有扣除值')
TEMPLATE = dict(id='trial', name='试算工艺', revision=1, effective_from='2026-01-01', source='测试工艺表 A',
                material_id='stock-spcc', machine_id='press-a', tooling_id='die-a',
                rules=[dict(thickness_mm=1.2, radius_mm=.5, angle_deg=90, deduction_mm=2)])
TODAY = date(2026, 12, 9)
ROOT = Path(__file__).resolve().parents[1]


class ProcessTemplateTest(unittest.TestCase):
    def test_explicit_template_cannot_fall_back_to_local_rules(self):
        snapshot = {**TEMPLATE, 'material': MATERIAL, 'machine': MACHINE, 'tooling': TOOLING}
        config = dict(rules=[LOCAL], intake_version=1, process_template=snapshot)
        rows = shared_rules.material_rules(config, 'SPCC')
        self.assertEqual([row['deduction'] for row in rows], [2])
        config['process_template'] = {**snapshot, 'rules': []}
        self.assertEqual(shared_rules.material_rules(config, 'SPCC'), [])
        config.pop('process_template')
        self.assertEqual(shared_rules.material_rules(config, 'SPCC'), [LOCAL])

    def catalog(self):
        import process_templates
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

        def connect():
            db = sqlite3.connect(folder/'catalog.db')
            db.row_factory = sqlite3.Row
            return db

        app = Flask(__name__)
        process_templates.register(app, connect, threading.RLock())
        api = app.test_client()
        self.assertEqual(api.get('/api/process-catalog').json,
                         {'materials': [], 'machines': [], 'tooling': []})
        for route, row in [('materials', MATERIAL), ('machines', MACHINE), ('tooling', TOOLING)]:
            self.assertEqual(api.post('/api/process-catalog/' + route, json=row).status_code, 201)
        return process_templates, api, connect

    def test_freezes_effective_version_and_catalog_evidence(self):
        templates, api, connect = self.catalog()
        url = '/api/process-templates'
        self.assertEqual(api.post(url, json=TEMPLATE).status_code, 201)
        self.assertEqual(api.post(url, json=TEMPLATE).status_code, 409)
        rules = [{**TEMPLATE['rules'][0], 'deduction_mm': 2.04}]
        upcoming = {**TEMPLATE, 'revision': 2, 'effective_from': '2027-01-01', 'rules': rules}
        self.assertEqual(api.post(url, json=upcoming).status_code, 201)
        self.assertEqual(api.post('/api/process-catalog/machines', json=MACHINE).status_code, 409)
        with closing(connect()) as db:
            config = {'rules': [LOCAL], 'account': ''}
            result = templates.freeze(db, config, 'trial', today=TODAY)
            self.assertEqual(result['revision'], 1)
            self.assertEqual(result['machine']['source'], '测试设备铭牌 A')
            self.assertFalse(templates.stale(db, config, today=TODAY))
            self.assertTrue(templates.stale(db, config, today=date(2027, 1, 1)))
            self.assertEqual(shared_rules.material_rules(config, 'SPCC')[0]['deduction'], 2)
            self.assertEqual(templates.freeze(db, config, 'trial', today=date(2027, 1, 1))['revision'], 2)
            self.assertEqual(shared_rules.material_rules(config, 'SPCC')[0]['deduction'], 2.04)

    def test_material_category_is_frozen_and_legacy_snapshots_keep_their_shape(self):
        templates, api, connect = self.catalog()
        catalog_url = '/api/process-catalog/materials'
        template_url = '/api/process-templates'
        classified = {**MATERIAL, 'id': 'stock-classified', 'name': '标准冷轧板', 'category': ' 冷轧钢 '}
        for invalid in ('  ', None, 7, '钢' * 101):
            self.assertEqual(api.post(catalog_url, json={**classified, 'category': invalid}).status_code, 400)
        stored = api.post(catalog_url, json=classified)
        self.assertEqual(stored.status_code, 201)
        self.assertEqual(stored.json['category'], '冷轧钢')
        rows = {row['id']: row for row in api.get('/api/process-catalog').json['materials']}
        self.assertNotIn('category', rows[MATERIAL['id']])
        self.assertEqual(rows[classified['id']], stored.json)

        legacy = api.post(template_url, json=TEMPLATE).json
        self.assertNotIn('category', legacy['material'])
        current = api.post(template_url, json={
            **TEMPLATE, 'id': 'classified', 'material_id': classified['id'],
        }).json
        self.assertEqual(current['material'], stored.json)
        listed = {row['id']: row for row in api.get(template_url).json['templates']}
        self.assertNotIn('category', listed['trial']['material'])
        self.assertEqual(listed['classified']['material']['category'], '冷轧钢')

        with closing(connect()) as db:
            legacy_job = {'process_template': legacy}
            self.assertFalse(templates.stale(db, legacy_job, today=TODAY))
            self.assertEqual(templates.freeze(db, {}, 'trial', today=TODAY), legacy)
            self.assertEqual(templates.freeze(db, {}, 'classified', today=TODAY), current)

    def test_rejects_unknown_catalog_refs_out_of_scope_rules_and_account(self):
        templates, api, connect = self.catalog()
        url = '/api/process-templates'
        for changed in [dict(machine_id='missing'), dict(rules=[{**TEMPLATE['rules'][0], 'thickness_mm': 1.6}]),
                        dict(rules=[*TEMPLATE['rules'], {**TEMPLATE['rules'][0], 'radius_mm': .5004}])]:
            self.assertEqual(api.post(url, json={**TEMPLATE, **changed}).status_code, 400)
        self.assertEqual(api.post(url, json={**TEMPLATE, 'account': 'A'}).status_code, 201)
        with closing(connect()) as db, self.assertRaises(Conflict):
            templates.freeze(db, {'account': 'B'}, 'trial', today=TODAY)

    def test_actual_bend_rating_is_checked_before_release(self):
        templates, api, connect = self.catalog()
        self.assertEqual(api.post('/api/process-templates', json=TEMPLATE).status_code, 201)
        with closing(connect()) as db:
            config = {'rules': [LOCAL]}
            templates.freeze(db, config, 'trial', today=TODAY)
        joint = dict(points=[[0, 0], [1001, 0]], radius=.5, angle=90, deduction_mm=2)
        part = dict(n=4, material='SPCC', thickness=1.2, bends=[joint])
        self.assertEqual(templates.part_issues(config, part), [])
        for modified, code in [({'material': 'SUS304'}, 'template_material'),
                               ({'thickness': 1.6}, 'template_thickness'),
                               ({'bends': [{**joint, 'angle': 91}]}, 'template_bend'),
                               ({'bends': [{**joint, 'deduction_mm': 1.75}]}, 'template_compensation'),
                               ({'bends': [{**joint, 'points': [[0, 0], [1501, 0]]}]}, 'template_length')]:
            self.assertIn(code, {f['code'] for f in templates.part_issues(config, {**part, **modified})})
        config['part_edits'] = {'4': {'native_unfold': {'k': .4}}}
        self.assertIn('template_override', {row['code'] for row in templates.part_issues(config, part)})


if __name__ == '__main__':
    unittest.main()
