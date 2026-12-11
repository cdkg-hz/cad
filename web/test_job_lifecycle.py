"""Upload, interruption, and publication through the normal workbench routes."""
from contextlib import closing
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

from app import create_app
import job_lifecycle


class JobLifecycleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as source:
            file = Path(source) / 'plate.step'
            writer = STEPControl_Writer()
            writer.Transfer(BRepPrimAPI_MakeBox(80, 40, 2).Shape(), STEPControl_AsIs)
            writer.Write(str(file))
            cls.step = file.read_bytes()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def get(self, client, url):
        response = client.get(url+'?brief=1')
        self.assertEqual(response.status_code, 200, response.json)
        return response.json

    def upload(self, client):
        response = client.post('/api/jobs', data=dict(file=(io.BytesIO(self.step), 'plate.step'), material='SPCC'))
        self.assertEqual(response.status_code, 201, response.json)
        return '/api/jobs/'+response.json['id']

    def test_delete_restore_keeps_source_and_checks_current_version(self):
        client = create_app(self.root, synchronous=True).test_client()
        url = self.upload(client)
        job = self.get(client,url)
        self.assertEqual(client.delete(url,json={'run':'obsolete'}).status_code,409)
        response = client.delete(url,json={'run':job['run']})
        self.assertEqual(response.status_code,200)
        self.assertEqual(client.get('/api/jobs').json,[])
        self.assertEqual(client.get(url).status_code,410)
        self.assertEqual(client.post(url+'/recalculate',json={'run':job['run']}).status_code,410)
        self.assertEqual([j['id'] for j in client.get('/api/jobs/trash').json],[job['id']])
        self.assertEqual(client.post(url+'/restore',json={'run':job['run']}).status_code,200)
        self.assertEqual(self.get(client,url)['run'],job['run'])
        self.assertEqual((self.root/job['id']/'source.stp').read_bytes(),self.step)
        self.assertEqual(client.get('/api/jobs/trash').json,[])

    def test_deleting_a_queued_job_stops_its_run_until_explicit_retry(self):
        client = create_app(self.root).test_client()
        with patch('app.ThreadPoolExecutor.submit') as queued:
            url = self.upload(client)
            current = self.get(client,url)
            self.assertEqual(current['state'],'processing')
            self.assertEqual(client.delete(url,json={'run':current['run']}).status_code,200)
            compute, job_id, run = queued.call_args.args
            compute(job_id,run)
        self.assertEqual(client.post(url+'/restore',json={'run':run}).status_code,200)
        self.assertEqual(self.get(client,url)['state'],'cancelled')
        self.assertFalse((self.root/job_id/run/'result.json').exists())

    def wait_for(self, client, url, state):
        deadline = time.monotonic()+30
        while time.monotonic() < deadline:
            job = self.get(client, url)
            if job['state'] == state:
                return job
            time.sleep(.05)
        self.fail(f'expected state {state}, got {job["state"]} ({job.get("error")})')

    def test_batch_accepts_valid_files_and_reports_invalid_file_by_name(self):
        client = create_app(self.root, synchronous=True).test_client()
        response = client.post('/api/jobs/batch', data=dict(material='SPCC', files=[
            (io.BytesIO(self.step), 'first.step'), (io.BytesIO(b'invalid'), 'bad.step'),
            (io.BytesIO(self.step), 'second.stp')]))
        self.assertEqual(response.status_code, 201, response.json)
        first, bad, second = response.json['results']
        self.assertEqual([row['filename'] for row in (first, bad, second)], ['first.step', 'bad.step', 'second.stp'])
        self.assertEqual([row['status'] for row in (first, bad, second)], [201, 400, 201])
        self.assertIn('error', bad)
        self.assertNotEqual(first['id'], second['id'])
        for row in (first, second):
            job = self.get(client, '/api/jobs/'+row['id'])
            self.assertEqual(job['state'], 'done')
            self.assertEqual((self.root/row['id']/'source.stp').read_bytes(), self.step)

    def test_report_counts_geometry_only_in_the_run_that_executed_it(self):
        client = create_app(self.root, synchronous=True).test_client()
        url = self.upload(client)

        def report():
            run = self.get(client,url)['run']
            response = client.get(url+'/quality-report',query_string={'run':run})
            self.assertEqual(response.status_code,200)
            return response.json

        original = report()
        measured = ('file_parse','automatic_unfold','part_processing_time')
        self.assertEqual([original['metrics'][m]['sample_count'] for m in measured],[1,1,1])
        for sets in (2,3):
            current = self.get(client,url)
            response = client.post(url+'/settings',json=dict(run=current['run'],order_sets=sets))
            self.assertEqual(response.status_code,200)
            derived = report()
            self.assertNotEqual(original['version'],derived['version'])
            self.assertEqual([derived['metrics'][m]['sample_count'] for m in measured],[0,0,0])
            self.assertIsNone(derived['metrics']['part_processing_time']['mean_ms'])
            self.assertEqual(derived['geometry_execution']['source_runs'],[original['version']])
            self.assertEqual(derived['geometry_execution']['status'],'reused')
            self.assertIsNone(derived['first_stage_at'])
            self.assertIsNone(derived['last_stage_at'])
            self.assertIsNone(derived['parts'][0]['calculation_ms'])
            self.assertTrue(derived['metrics']['digital_validation']['rate'])
        self.assertEqual(original['geometry_execution']['status'],'executed')
        self.assertEqual(original['parts'][0]['calculation_ms'],original['metrics']['part_processing_time']['mean_ms'])

    def test_failed_recalculation_retries_original_source_and_preserves_prior_artifacts(self):
        client = create_app(self.root, synchronous=True).test_client()
        url = self.upload(client)
        completed = self.get(client,url)
        folder = self.root/completed['id']
        older = folder/completed['run']
        summary = (older/'summary.json').read_bytes()
        cut = (older/'1-cut.dxf').read_bytes()
        with patch('job_lifecycle.run_worker',side_effect=subprocess.CalledProcessError(1,['geometry'])):
            response = client.post(url+'/recalculate',json=dict(run=completed['run']))
        self.assertEqual(response.status_code,200)
        failed = self.get(client,url)
        self.assertEqual(failed['state'],'failed')
        response = client.post(url+'/retry',json=dict(run=failed['run']))
        self.assertEqual(response.status_code,200,response.json)
        retried = self.get(client,url)
        self.assertEqual(retried['state'],'done')
        self.assertNotIn(retried['run'], (completed['run'],failed['run']))
        self.assertEqual((folder/'source.stp').read_bytes(),self.step)
        self.assertEqual((older/'summary.json').read_bytes(),summary)
        self.assertEqual((older/'1-cut.dxf').read_bytes(),cut)
        self.assertTrue((folder/failed['run']/'worker.log').is_file())

    def test_active_worker_is_not_recovered_and_cannot_publish_after_cancel(self):
        entered, release = threading.Event(), threading.Event()
        real_worker = job_lifecycle.run_worker

        def pause_after_geometry(command,log,is_active):
            real_worker(command,log,is_active)
            if not entered.is_set():
                entered.set()
                release.wait(20)

        first_client = create_app(self.root).test_client()
        with patch('job_lifecycle.run_worker',side_effect=pause_after_geometry) as worker:
            try:
                url = self.upload(first_client)
                self.assertTrue(entered.wait(15))
                first = self.get(first_client,url)
                self.assertEqual(first['state'],'processing')

                second_client = create_app(self.root).test_client()
                self.assertEqual(self.get(second_client,url)['run'],first['run'])
                self.assertEqual(worker.call_count,1)
                cancelled = second_client.post(url+'/cancel',json=dict(run=first['run']))
                self.assertEqual(cancelled.status_code,200,cancelled.json)
                self.assertEqual(self.get(second_client,url)['state'],'cancelled')
                retried = second_client.post(url+'/retry',json=dict(run=first['run']))
                self.assertEqual(retried.status_code,200,retried.json)
                final = self.wait_for(second_client,url,'done')
                self.assertNotEqual(final['run'],first['run'])
                self.assertEqual(second_client.post(url+'/cancel',json=dict(run=first['run'])).status_code,409)
            finally:
                release.set()
            deadline = time.monotonic()+10
            while time.monotonic() < deadline:
                with job_lifecycle.run_lock(self.root,first['id'],first['run']) as unlocked:
                    if unlocked:
                        break
                time.sleep(.05)
            self.assertTrue(unlocked)
            self.assertFalse((self.root/first['id']/first['run']/'summary.json').is_file())
            self.assertEqual(self.get(second_client,url)['run'],final['run'])

    def test_recovery_uses_saved_queued_run_but_isolates_claimed_interruption(self):
        for claimed in (False, True):
            with self.subTest(claimed=claimed):
                client = create_app(self.root).test_client()
                with patch.object(ThreadPoolExecutor,'submit'):
                    url = self.upload(client)
                pending = self.get(client,url)
                self.assertEqual(pending['state'],'processing')
                old = self.root/pending['id']/pending['run']
                if claimed:
                    with closing(sqlite3.connect(self.root/'workshop.sqlite')) as db, db:
                        db.execute('UPDATE job_attempts SET worker=? WHERE job=? AND run=?',
                                   ('interrupted-owner',pending['id'],pending['run']))
                    (old/'result.json').write_text('partial old result',encoding='utf8')
                resumed = create_app(self.root,synchronous=True).test_client()
                final = self.get(resumed,url)
                self.assertEqual(final['state'],'done',final['error'])
                self.assertEqual(final['run']!=pending['run'],claimed)
                self.assertEqual((old.parent/'source.stp').read_bytes(),self.step)
                if claimed:
                    self.assertEqual((old/'result.json').read_text(encoding='utf8'),'partial old result')

    def test_cancellation_terminates_the_running_subprocess(self):
        entered, finished = self.root/'entered', self.root/'finished'
        stopping = threading.Event()
        errors = []
        code = ('import sys,time; from pathlib import Path; Path(sys.argv[1]).touch(); '
                'time.sleep(60); Path(sys.argv[2]).touch()')

        def calculate():
            with (self.root/'test-worker.log').open('wb') as log:
                try:
                    job_lifecycle.run_worker([sys.executable,'-c',code,str(entered),str(finished)],log,
                                             lambda: not stopping.is_set(),timeout=15)
                except Exception as exc:
                    errors.append(exc)

        worker = threading.Thread(target=calculate)
        worker.start()
        try:
            deadline = time.monotonic()+10
            while not entered.is_file() and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertTrue(entered.is_file())
        finally:
            stopping.set()
            worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual([type(error) for error in errors],[job_lifecycle.Interrupted])
        self.assertFalse(finished.is_file())

    def test_retry_restores_only_complete_parts_from_the_interrupted_run(self):
        import geometry
        from OCP.BRep import BRep_Builder
        from OCP.TopoDS import TopoDS_Compound
        from OCP.gp import gp_Pnt

        compound = TopoDS_Compound()
        builder = BRep_Builder()
        builder.MakeCompound(compound)
        for x in (0,100):
            builder.Add(compound,BRepPrimAPI_MakeBox(gp_Pnt(x,0,0),80+x*.1,40,2).Shape())
        writer = STEPControl_Writer()
        writer.Transfer(compound,STEPControl_AsIs)
        source = self.root/'pair.stp'
        writer.Write(str(source))
        client = create_app(self.root/'orders',synchronous=True).test_client()
        publish = geometry.publish
        def interruption(folder,stage,**kwargs):
            if stage=='RECOGNIZING' and kwargs.get('part')==2:
                raise subprocess.SubprocessError('worker interrupted after first completed position')
            publish(folder,stage,**kwargs)
        def interrupted_worker(command,log,is_active):
            folder = Path(command[3])
            config = json.loads((folder/'input.json').read_text(encoding='utf8'))
            with patch.object(geometry,'publish',side_effect=interruption):
                geometry.analyze(command[2],folder,config)
        with patch.object(job_lifecycle,'run_worker',side_effect=interrupted_worker), source.open('rb') as stream:
            created = client.post('/api/jobs',data=dict(file=(stream,source.name),material='SPCC'))
        url = '/api/jobs/'+created.json['id']
        before = self.get(client,url)
        self.assertEqual(before['state'],'failed')
        self.assertEqual(client.post(url+'/retry',json={'run':before['run']}).status_code,200)
        resumed = self.get(client,url)
        self.assertEqual(resumed['state'],'done',resumed['error'])
        self.assertEqual(len(resumed['parts']),2)
        a,b = resumed['parts']
        self.assertEqual(a.get('checkpoint_run'),before['run'])
        self.assertIsNone(b.get('checkpoint_run'))
        self.assertEqual([p['dxf_validation']['passed'] for p in (a,b)],[True,True])

    def test_busy_progress_snapshot_keeps_order_polling_available(self):
        client = create_app(self.root, synchronous=True).test_client()
        url = self.upload(client)
        job_id = url.rsplit('/', 1)[1]
        with closing(sqlite3.connect(self.root/'workshop.sqlite')) as db, db:
            db.execute("UPDATE jobs SET state='processing' WHERE id=?", (job_id,))
        read_text = Path.read_text

        def busy_snapshot(path, *args, **kwargs):
            if path.name == 'progress.json':
                raise PermissionError('snapshot is being replaced')
            return read_text(path, *args, **kwargs)

        with patch.object(Path, 'read_text', busy_snapshot):
            job = self.get(client, url)
        self.assertEqual(job['state'], 'processing')
        self.assertNotIn('progress', job)

    def test_busy_progress_display_does_not_stop_geometry_or_lose_the_event(self):
        from worker_progress import publish
        with patch.object(Path,'replace',side_effect=PermissionError('snapshot open')):
            publish(self.root,'RECOGNIZING',part=1,total=2)
        publish(self.root,'VALIDATING',part=2,total=2)
        events = [json.loads(row) for row in (self.root/'progress.jsonl').read_text(encoding='utf8').splitlines()]
        self.assertEqual([row['stage'] for row in events],['RECOGNIZING','VALIDATING'])
        self.assertEqual(json.loads((self.root/'progress.json').read_text(encoding='utf8')),events[-1])


if __name__ == '__main__':
    unittest.main()
