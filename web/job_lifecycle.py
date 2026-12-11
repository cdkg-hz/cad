"""Durable work claims and cooperative cancellation for geometry runs."""
from contextlib import contextmanager
import errno
import json
import os
import signal
import subprocess
import time


SCHEMA = '''
CREATE TABLE IF NOT EXISTS job_attempts (
    job TEXT NOT NULL, run TEXT NOT NULL, previous_run TEXT, worker TEXT,
    PRIMARY KEY(job, run));
CREATE TABLE IF NOT EXISTS job_trash (
    job TEXT PRIMARY KEY, removed_at TEXT NOT NULL);
'''
CANCELLED = '已取消计算。可使用原文件和工艺配置重试。'


class Interrupted(Exception):
    pass


def reserve(db, job, run, config, previous_run, ready):
    """Publish a prepared run and its pending worker record together."""
    state = 'done' if ready else 'processing'
    contents = json.dumps(config, ensure_ascii=False)
    db.execute('BEGIN IMMEDIATE')
    with db:
        if job['state'] == 'new':
            db.execute('''INSERT INTO jobs (id,shop,filename,customer,digest,created,revision,config,run,state,error,demo)
                          VALUES (?,'local',?,'',?,?,?,?,?,?,'',?)''',
                       (job['id'], job['filename'], job['digest'], job['created'], config['revision'],
                        contents, run, state, int(job['demo'])))
        else:
            result = db.execute('''UPDATE jobs SET state=?, run=?, config=?, revision=?, error=''
                                   WHERE id=? AND run=? AND state=?
                                   AND NOT EXISTS (SELECT 1 FROM job_trash WHERE job=jobs.id)''',
                                (state, run, contents, config['revision'], job['id'], job['run'], job['state']))
            if not result.rowcount:
                return False
        if not ready:
            db.execute('INSERT INTO job_attempts(job,run,previous_run) VALUES (?,?,?)',
                       (job['id'], run, previous_run))
    return True


@contextmanager
def run_lock(root, job_id, run):
    """A live process holds this lock while it owns writes for the run."""
    with (root/job_id/(run+'.lock')).open('a+b') as stream:
        if os.name == 'nt':
            import msvcrt

            def lock(acquire):
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK if acquire else msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            def lock(acquire):
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB if acquire else fcntl.LOCK_UN)

        try:
            lock(True)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            yield False
            return
        try:
            yield True
        finally:
            lock(False)


def attempt(db, job_id, run):
    return db.execute('SELECT previous_run,worker FROM job_attempts WHERE job=? AND run=?', (job_id, run)).fetchone()


def claim(db, job_id, run, worker):
    return bool(db.execute('''UPDATE job_attempts SET worker=? WHERE job=? AND run=? AND worker IS NULL
                             AND EXISTS (SELECT 1 FROM jobs WHERE id=? AND run=? AND state='processing')''',
                           (worker, job_id, run, job_id, run)).rowcount)


def active(db, job_id, run, worker):
    return db.execute('''SELECT 1 FROM jobs JOIN job_attempts ON job_attempts.job=jobs.id
                         AND job_attempts.run=jobs.run WHERE jobs.id=? AND jobs.run=?
                         AND jobs.state='processing' AND job_attempts.worker=?''',
                      (job_id, run, worker)).fetchone() is not None


def finish(db, job_id, run, worker, config, error):
    db.execute('''UPDATE jobs SET state=?, config=COALESCE(?,config), error=?
                  WHERE id=? AND run=? AND state='processing' AND EXISTS
                  (SELECT 1 FROM job_attempts WHERE job=? AND run=? AND worker=?)''',
               ('failed' if error else 'done', json.dumps(config, ensure_ascii=False) if not error else None,
                error or '', job_id, run, job_id, run, worker))


def cancel(db, job_id, run):
    return bool(db.execute('''UPDATE jobs SET state='cancelled',error=?
                             WHERE id=? AND run=? AND state='processing' ''',
                           (CANCELLED, job_id, run)).rowcount)


def require_active(is_active):
    if not is_active():
        raise Interrupted


def _stop_process(process):
    if process.poll() is not None:
        return
    if os.name == 'nt':
        try:
            # Stop only the subprocess started for this run and its native geometry helpers.
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], timeout=5,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=subprocess.CREATE_NO_WINDOW, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
        if process.poll() is None:
            process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def run_worker(command, log, is_active, *, timeout=480):
    require_active(is_active)
    options = (dict(creationflags=subprocess.CREATE_NO_WINDOW) if os.name == 'nt'
               else dict(start_new_session=True))
    deadline = time.monotonic() + timeout
    with subprocess.Popen(command, stdout=log, stderr=log, stdin=subprocess.DEVNULL, **options) as process:
        try:
            while True:
                require_active(is_active)
                delay = deadline - time.monotonic()
                if delay <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                try:
                    status = process.wait(timeout=min(.2, delay))
                    break
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            _stop_process(process)
            raise
    require_active(is_active)
    if status:
        raise subprocess.CalledProcessError(status, command)
