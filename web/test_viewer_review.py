"""Review downloads never open a different order's historical revision."""
import io
from datetime import datetime
from pathlib import Path
import tempfile
import unittest

from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

from app import create_app


class ViewerReviewTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        self.client = create_app(root / 'orders', synchronous=True).test_client()
        step = root / 'review.stp'
        writer = STEPControl_Writer()
        writer.Transfer(BRepPrimAPI_MakeBox(80, 40, 2).Shape(), STEPControl_AsIs)
        writer.Write(str(step))
        self.source = step.read_bytes()

    def upload(self):
        response = self.client.post('/api/jobs', data={
            'file': (io.BytesIO(self.source), 'review.stp'), 'material': 'SPCC', 'intake': '1', 'reuse': 'no',
        })
        self.assertEqual(response.status_code, 201)
        return '/api/jobs/' + response.json['id']

    def test_read_only_history_keeps_earlier_blank_after_manual_recalculation(self):
        url = self.upload()
        previous = self.client.get(url).json['run']
        response = self.client.post(url + '/edit', json={
            'run': previous, 'part': 1, 'material': 'SPCC',
            'edit': {
                'classification': 'make', 'part_name': '测试板', 'per_set': 1, 'evidence': '软件验收',
                'thickness': 2, 'contours': [[[0, 0], [81, 0], [81, 40], [0, 40], [0, 0]]],
                'basis': {'origin': [0, 0, 0], 'x_axis': [1, 0, 0], 'y_axis': [0, 1, 0]},
            },
        })
        self.assertEqual(response.status_code, 200, response.json)
        current = self.client.get(url).json['run']
        self.assertNotEqual(previous, current)
        history_url = url + '/parts/1/review-versions'
        versions = self.client.get(history_url, query_string={'run': current})
        self.assertEqual(versions.status_code, 200)
        self.assertEqual([row['run'] for row in versions.json['versions']], [current, previous])
        compare = self.client.get(history_url, query_string={'run': current, 'compare': previous})
        self.assertEqual(compare.status_code, 200)
        self.assertEqual(sorted(compare.json['comparison']['size']), [40, 80])
        self.assertEqual(compare.json['comparison']['preview'][0][0], compare.json['comparison']['preview'][0][-1])
        self.assertEqual(self.client.get(url).json['parts'][0]['size'], [81, 40])
        self.assertEqual(self.client.get(history_url, query_string={'run': previous}).status_code, 409)
        self.assertEqual(self.client.post(url + '/edit', json={'run': previous, 'part': 1}).status_code, 409)
        with self.client.get(url + '/parts/1', query_string={'run': previous}) as response:
            self.assertEqual(response.status_code, 409)
        foreign_url = self.upload()
        foreign = self.client.get(foreign_url).json['run']
        self.assertEqual(self.client.get(history_url, query_string={'run': current, 'compare': foreign}).status_code, 404)
        self.assertEqual(self.client.get(history_url, query_string={'run': current, 'compare': '..'}).status_code, 404)

    def test_flat_faces_have_source_ids_and_geometric_edge_endpoints(self):
        url = self.upload()
        run = self.client.get(url).json['run']
        with self.client.get(url + '/parts/1', query_string={'run': run}) as detail:
            features = detail.json['review_features']
        self.assertEqual(len(features['faces']), 1)
        face = features['faces'][0]
        with self.client.get(url + '/parts/1/mesh', query_string={'run': run}) as response:
            model = response.json
            self.assertIn(face['face'], model['planes'])
            vertices = {tuple(p) for p in model['vertices']}
        self.assertEqual(len(features['edges']), 4)
        for edge in features['edges']:
            self.assertTrue(all(tuple(p) in vertices for p in edge['world']))
        self.assertEqual(features['bends'], [])

    def test_assembly_mesh_labels_triangles_with_current_order_positions(self):
        url = self.upload()
        run = self.client.get(url).json['run']
        with self.client.get(url + '/assembly-mesh', query_string={'run': run}) as response:
            self.assertEqual(response.status_code, 200)
            triangles = response.json['triangles']
        self.assertTrue(triangles)
        self.assertEqual({row[-1] for row in triangles}, {1})
        self.assertEqual(self.client.get(url + '/assembly-mesh', query_string={'run': 'old'}).status_code, 409)

    def test_review_records_keep_previous_runs_and_do_not_mix_identical_orders(self):
        url = self.upload()
        initial = self.client.get(url).json['run']
        made = self.client.post(url + '/return-review', json={
            'part': 1, 'run': initial, 'reviewer': '测试员', 'basis': '图纸 A01', 'note': '核对定位孔',
        })
        self.assertEqual(made.status_code, 200)
        self.assertEqual(self.client.post(url + '/recalculate', json={'run': initial}).status_code, 200)
        self.assertNotEqual(self.client.get(url).json['run'], initial)
        response = self.client.get(url + '/review-records')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json), 1)
        record = response.json[0]
        self.assertIsNotNone(datetime.fromisoformat(record.pop('recorded_at')).tzinfo)
        self.assertEqual(record, {
            'part': 1, 'run': initial, 'reviewer': '测试员', 'basis': '图纸 A01', 'note': '核对定位孔',
            'result': 'returned',
        })
        self.assertEqual(self.client.get(self.upload() + '/review-records').json, [])
