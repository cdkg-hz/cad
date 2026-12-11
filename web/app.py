"""Local web workbench. Geometry runs in an isolated worker process."""
import csv
from copy import deepcopy
import hashlib
import html
import io
import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import tempfile
import traceback
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, abort, jsonify, request, send_file
from werkzeug.exceptions import HTTPException

import work_orders as work
import issue_orders
import release_quality
import trial_cut
import job_quality_report
import process_templates
from output_profile import clean_output_profile, is_default_profile
import drawing_checks
import drawing_workflow
import shop_plan
import forming_plan
import reference_dxf
import shared_rules
import intake
import intake_recipes
import intake_bom
import guided_settings
import guided_press
import batch_process
import job_lifecycle
import assembly_groups
import workbench_auth
from bend_parameters import RIGHT_ANGLE, deduction_allowance
from cad_runtime import EVIDENCE_ROOT
from intake_parts import sheet_recognition

HERE = Path(__file__).resolve().parent
SAMPLE = EVIDENCE_ROOT / 'test' / 'demo.step'
LIMIT = 160 * 1024 * 1024
BATCH_LIMIT = 4 * LIMIT + 1024 * 1024
STATUS = {'ready':'可下载','expert':'交给师傅','review':'待师傅核图','material':'待补材料','stale':'规则已更新'}


def token():
    return uuid.uuid4().hex


def set_cut_profile(config, value):
    try:
        profile = clean_output_profile(value)
    except ValueError as exc:
        abort(400,str(exc))
    if is_default_profile(profile):
        config.pop('output_profile',None)
    else:
        config['output_profile']=profile


def short(value, label, required=False):
    if not isinstance(value,str) or len(value.strip())>100 or (required and not value.strip()):
        abort(400, f'请检查{label}，最多 100 个字符。')
    return value.strip()


def get_rules(payload):
    rules = payload.get('rules')
    if not isinstance(rules,list) or len(rules)>500:
        abort(400,'规则表格式有误。')
    result, keys = [], set()
    for rule in rules:
        if not isinstance(rule,dict):
            abort(400,'规则格式有误。')
        def number(key, optional=False):
            value = rule.get(key)
            if optional and value in ('',None):
                return None
            try:
                if isinstance(value, bool):
                    raise ValueError
                value = float(value)
                if not math.isfinite(value) or not 0<=value<=1000:
                    raise ValueError
                return value
            except (TypeError,ValueError,OverflowError):
                abort(400,'请填写有效的板厚、内半径、折弯角度和扣除数值。')
        t, r, d = number('thickness'), number('radius', True), number('deduction', True)
        input_angle = number('angle', True) if r is not None else None
        angle = RIGHT_ANGLE if input_angle is None else input_angle
        if t<=0 or (r is None)!=(d is None) or (d is not None and deduction_allowance(r, t, angle, d) is None):
            abort(400,'板厚应大于零。普通折弯须填写内半径、折弯转角和能产生正展开长度的扣除值。')
        material = short(rule.get('material'), '材料', True)
        account=short(rule.get('account',''),'适用客户')
        scope=short(rule.get('step_sha256',''),'适用 STEP 摘要').lower()
        if scope and (len(scope)!=64 or any(c not in '0123456789abcdef' for c in scope)):
            abort(400,'适用原件须填写完整的 STEP SHA-256。')
        key = scope, account, material, t, r, angle
        if key in keys:
            abort(400,'同一材料、板厚、内半径和角度有重复规则。')
        keys.add(key)
        if rule.get('single_bend') is True and (r is None or angle != RIGHT_ANGLE):
            abort(400,'L 形件自动放行需要填写已验证的 90° 内半径和扣除值。')
        item=dict(material=material,thickness=t,radius=r,deduction=d,
                  flat=rule.get('flat') is True,single_bend=rule.get('single_bend') is True)
        if input_angle is not None:
            item['angle'] = input_angle
        if account:
            item['account']=account
        if scope:
            item['step_sha256']=scope
        if rule.get('approved') is True or rule.get('source'):
            item.update(approved=rule.get('approved') is True,
                        source=work.text_field(rule.get('source',''),'正式工艺表或核准依据',400,rule.get('approved') is True))
        result.append(item)
    return result


def guide(job, part):
    esc = lambda value: html.escape(str(value))
    w,h = part['size']
    paths = []
    for ring in part['preview']:
        points = ' '.join(f'{x},{h-y:.4f}' for x,y in ring)
        paths.append(f'<polygon points="{points}"/>')
    rows = []
    for i,line in enumerate(part['bends'],1):
        (x,y), (x2,y2) = line['points'][0],line['points'][-1]
        paths.append(f'<line x1="{x}" y1="{h-y}" x2="{x2}" y2="{h-y2}" stroke="#176bba" stroke-dasharray="5 3"/>')
        rows.append(f'<li>{i}号线　{line.get("angle",90)}°　{"向上" if line["direction"]=="UP" else "向下"}　内半径 {line["radius"]} mm　起止坐标 ({x:.2f}, {y:.2f}) → ({x2:.2f}, {y2:.2f})</li>')
    return (f'<!doctype html><meta charset="utf-8"><title>加工单</title><style>body{{font:16px system-ui;margin:4%}}'
            'svg{width:90%;height:340px}polygon,line{vector-effect:non-scaling-stroke;stroke-width:1.2}</style>'
            f'<h1>核对稿 · {"演示 · " if job["demo"] else ""}零件 {part["n"]:02d} 加工单</h1><p>{esc(job["filename"])} · 测试规则 V{job["revision"]}</p>'
            f'<p>{esc(part["material"])}　厚 {part["thickness"]} mm　展开 {w} × {h} mm　本位置每套 {part.get("per_set",1)} 件</p>'
            f'<svg viewBox="{-w*.03} {-h*.03} {w*1.06} {h*1.06}" fill="none" stroke="#262f36">{"".join(paths)}</svg>'
            f'<p>按本页展开视图判断上下方向，坐标原点在展开图左下角。黑线切割，蓝色虚线折弯。</p><ol>{"".join(rows)}</ol>'
            f'<p>工艺备注　{esc(part.get("note") or "无附加备注")}</p>')


def create_app(data=None, synchronous=False, *, login_credentials=None):
    root = Path(data or os.environ.get('FOLD_DESK_DATA',HERE/'data')).resolve()
    root.mkdir(exist_ok=True,parents=True)
    app = Flask(__name__,static_folder='static',static_url_path='/static')
    app.config['MAX_CONTENT_LENGTH'] = LIMIT+1024*1024
    pool = ThreadPoolExecutor(max_workers=1)
    mutex = threading.RLock()
    mesh_lock = threading.Lock()
    dbfile = root/'workshop.sqlite'
    engine = work.program_version()

    def connect():
        db = sqlite3.connect(dbfile,timeout=20,isolation_level=None)
        db.row_factory = sqlite3.Row
        return db

    with closing(connect()) as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS shops(id TEXT PRIMARY KEY,name TEXT NOT NULL UNIQUE,revision INTEGER,rules TEXT);
            CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,shop TEXT,filename TEXT,customer TEXT,digest TEXT,
              created TEXT,revision INTEGER,config TEXT,run TEXT,state TEXT,error TEXT,demo INTEGER);
            CREATE TABLE IF NOT EXISTS approvals(shop TEXT,revision INTEGER,customer TEXT,digest TEXT,n INTEGER,
              material TEXT,scope TEXT,note TEXT,PRIMARY KEY(shop,revision,customer,digest,n,material,scope));
        """)
        db.executescript(work.SCHEMA)
        db.executescript(drawing_workflow.SCHEMA)
        db.executescript(shop_plan.SCHEMA)
        db.executescript(job_lifecycle.SCHEMA)
        db.executescript(assembly_groups.SCHEMA)
        shared_rules.initialize(db)

    def one(db, table, key):
        row = db.execute(f'SELECT * FROM {table} WHERE id=?',(key,)).fetchone()
        if row is None:
            abort(404,'未找到记录。')
        if table=='jobs' and db.execute('SELECT 1 FROM job_trash WHERE job=?',(key,)).fetchone():
            abort(410,'这张订单在回收站，恢复后可继续操作。')
        return dict(row)

    def folder(job):
        return root/job['id']/job['run']

    def present(db, job, full=True, geometry=True, *, groups=False):
        job = dict(job)
        config = json.loads(job.pop('config'))
        job.pop('customer')
        job.pop('shop')
        job.update(material=config['material'], source_sha256=job['digest'], parts=[],counts={}, warnings=[], stale=(
            shared_rules.revision(db)!=job['revision'] or process_templates.stale(db,config)),
                   process_template=config.get('process_template'), output_profile=config.get('output_profile'), work_version=engine,
                   source_units=None, source_inventory=None, source_bounds_mm=None)
        job.update(order_sets=config.get('order_sets',1), assembly_note=config.get('assembly_note',''),
                   production_ready=False, repeat_verified=False, assembly_views=[], references=[],pending_references=0,issues=[], review_count=0,check_blockers=0)
        if job['state']=='processing' and job.get('run'):
            progress_file=folder(job)/'progress.json'
            try:
                job['progress']=json.loads(progress_file.read_text(encoding='utf8'))
            except (FileNotFoundError, PermissionError):
                # The worker can be publishing the next snapshot during a Windows poll.
                pass
        if full:
            job['guides'] = [{k:v for k,v in guide.items() if k!='customer'} for guide in config.get('guides',[])
                             if (not guide.get('customer') or guide['customer']==config.get('customer')) and
                             (not guide.get('account') or guide['account']==config.get('account'))]
            job['issues'] = [dict(row) for row in db.execute(
                'SELECT id,filename,created FROM production_releases WHERE job=? ORDER BY created DESC,rowid DESC',(job['id'],))]
        if config.get('account'):
            job['account']=config['account']
        staged = bool(config.get('intake_version'))
        if staged:
            job['guided_settings_saved'] = bool(config.get('guided_settings_saved'))
        if staged and job['state']!='done':
            job['intake']=dict(stage='recognising',questions=[],decisions=config['decisions'],purchases=[],notes=[])
            inventory=folder(job)/'inventory.json'
            if job['state']=='processing' and inventory.is_file():
                interim=json.loads(inventory.read_text(encoding='utf8'))
                job['parts']=interim['parts']
                job['references']=interim['references']
                job['source_units']=interim.get('source_units')
                job['source_inventory']=interim.get('source_inventory')
                job['intake']['stage']='recognised'
        if job['state']=='done':
            summary = folder(job)/'summary.json'
            report_file = summary if (not full or not geometry) and summary.is_file() else folder(job)/'result.json'
            report = json.loads(report_file.read_text(encoding='utf8'))
            job['work_version'] = report.get('work_version')
            try:
                job['source_integrity_verified'] = release_quality.file_digest(root/job['id']/'source.stp') == job['digest']
            except OSError:
                job['source_integrity_verified'] = False
            results = report['parts']
            job['source_units'] = report.get('source_units')
            job['source_inventory'] = report.get('source_inventory')
            job['source_bounds_mm'] = report.get('source_bounds_mm')
            units_verified = (job['source_units'] or {}).get('automatic_release_allowed') is True
            pending = {}
            process_questions = {}
            bound_pending = set()
            selected_ids = {r['id'] for r in config.get('recipe_bindings',[]) if r['digest']==job['digest']}
            if staged:
                job['intake'] = intake.build(config,job['digest'],results,folder(job),report.get('references',[]))
                for question in job['intake']['questions']:
                    for n in question['parts']:
                        pending.setdefault(n,[]).append(question['title'])
                        if question.get('recipe'):
                            process_questions.setdefault(n,[]).append(question['source'])
                            if question['recipe'] in selected_ids:
                                bound_pending.add(n)
            for ref in report.get('references',[]):
                decision = config.get('reference_decisions',{}).get(ref['id'],{})
                job['references'].append({**ref,**decision})
                if not decision:
                    job['pending_references'] += 1
            if full and geometry:
                job['assembly_views'] = report.get('assembly_views',[])
            current_format = report.get('work_version') == engine and job['source_units'] is not None
            job['needs_upgrade'] = not current_format
            job['warnings'] = report.get('warnings',[])
            if not job['source_integrity_verified']:
                job['warnings'].append('已存原 STEP 与上传记录不符，请重新上传原件。')
            scope = job['id'] if job['demo'] or not config.get('reuse',True) else ''
            approved = {(r['n'],r['material']):r['note'] for r in db.execute(
                "SELECT n,material,note FROM approvals WHERE shop='local' AND revision=? AND customer='' AND digest=? AND scope=?",
                (job['revision'],job['digest'],scope))}
            drawings = drawing_workflow.active_documents(db,job['id'])
            parts_by_number = {p['n']:p for p in results}
            for p in results:
                key = p['n'],p['material']
                status = {'auto':'ready','draft':'review'}.get(p['state'],p['state'])
                if key in approved and p['state']=='draft':
                    status = 'ready'
                    p.update(reason='此文件、材料和规则版本的核对稿已核准。',note=approved[key])
                edit = config.get('part_edits',{}).get(str(p['n']),{})
                work.decorate(p,edit)
                guided_press.decorate(p,config,folder(job))
                p['batch_process_problem'] = batch_process.geometry_problem(
                    config.get('batch_processes',{}).get(str(p['n']),{}),p,parts_by_number,config)
                p['recognition']=sheet_recognition(p,config.get('decisions',{}).get(str(p['n']),{}))
                if edit and key in approved:
                    status = {'auto':'ready','draft':'review'}.get(p['state'],p['state'])
                    p.pop('note',None)
                if p['classification']=='buy':
                    status = 'review'
                    p['reason'] = '请核对采购型号、来源和数量。'
                required=config.get('requirements',{}).get(str(p['n']),[])
                if staged:
                    required=[*required,*(note['manual_review'] for note in job['intake']['notes']
                                          if note.get('part')==p['n'] and note.get('manual_review') and note['manual_review'] not in required)]
                measured=None
                if any(row['kind'] not in ('manual','interference') for row in required) and current_format:
                    measured=(p.get('dxf_validation') or {}).get('drawing_facts')
                p['checks']=drawing_checks.evaluate(required,measured)
                authored = config.get('drawing_workflow',{}).get(str(p['n']))
                if authored:
                    p['drawing_process'] = {k:authored.get(k) for k in ('id','number','revision','sha256','source','scope','face','before','hole_diameters','processes','attachments')}
                p['drawing_workflow_problem'] = drawing_workflow.problem(db,drawings.get(str(p['n'])),authored,p,config)
                if authored:
                    facts = (p.get('dxf_validation') or {}).get('drawing_facts') if current_format else None
                    p['checks'].extend(drawing_workflow.measured_checks(authored,facts))
                p['check_blockers']=sum(c['state']=='blocked' for c in p['checks'])
                if p['drawing_workflow_problem']:
                    p['check_blockers']+=1
                shop_plan.decorate(db,job,p,config,parts_by_number=parts_by_number)
                parent=str(p.get('forming_parent') or p['n'])
                doc=drawings.get(parent)
                forming_plan.decorate(job,p,config,{k:doc[k] for k in ('id','number','revision','sha256')} if doc else None)
                if p.get('forming_problem'):
                    p['check_blockers']+=1
                if p.get('shop_problem') or (p.get('shop_physical') or {}).get('status')=='fail':
                    p['check_blockers']+=1
                intake_n=p.get('forming_parent') or p['n']
                p['unresolved_recipes'] = process_questions.get(intake_n,[])
                p['bound_recipe_pending'] = intake_n in bound_pending
                job['check_blockers']+=p['check_blockers']
                sign_key = work.signed_part_key(job, config, p, engine)
                sign = db.execute('SELECT note FROM part_signoffs WHERE fingerprint=?',(sign_key,)).fetchone()
                p['review_records'] = [dict(r) for r in db.execute(
                    'SELECT job,run,part,reviewer,recorded_at,result,note,basis FROM part_reviews WHERE fingerprint=? ORDER BY id',
                    (sign_key,))]
                returned = bool(p['review_records'] and p['review_records'][-1]['result']=='returned')
                if returned:
                    sign = None
                p['reviewable'] = p['classification']=='buy' or (p['state'] in ('draft','auto') and bool(p.get('size')) and bool(p['material']))
                if pending.get(intake_n):
                    p['reviewable']=False
                    if status=='ready':
                        status='review'
                    p['intake_pending']=pending[intake_n]
                    if p['unresolved_recipes']:
                        p['reason']=p['unresolved_recipes'][0]
                if p['check_blockers']:
                    p['reviewable']=False
                    if status=='ready':
                        status='review'
                    p['reason']=p['drawing_workflow_problem'] or '工单工艺要求与图纸有差异，请查看逐项核对结果。'
                if p.get('shop_problem') or p.get('shop_hold'):
                    p.update(reviewable=False,reason=p.get('shop_problem') or p['shop_hold'])
                    if status=='ready':
                        status='review'
                if p.get('forming_problem'):
                    p.update(reviewable=False,reason=p['forming_problem'])
                    if status=='ready':
                        status='review'
                if p.get('guided_press_pending'):
                    p.update(reviewable=False,reason=p['guided_press_problem'])
                    if status=='ready':
                        status='review'
                if p['batch_process_problem']:
                    p.update(reviewable=False,reason=p['batch_process_problem'])
                    if status=='ready':
                        status='review'
                if not units_verified or not current_format:
                    p['reviewable'] = False
                    if status == 'ready':
                        status = 'review'
                    p['reason'] = ('旧版计算缺少当前验证依据，请重新计算。' if not current_format
                                   else '原 STEP 的长度单位尚未核实，请核对源文件后重算。')
                cut_problem = None
                if current_format and p['classification'] == 'make' and p.get('size'):
                    cut_problem = release_quality.problem(folder(job), p)
                    if cut_problem:
                        p.update(reviewable=False, reason=cut_problem)
                        status = 'review'
                p['dxf_validation_problem']=cut_problem
                p['acceptance'] = config.get('acceptance', {}).get(str(p['n']))
                measured_spec = release_quality.check_order_spec(p, p['acceptance'], job['process_template'])
                p['acceptance_result'] = measured_spec
                outside_spec = measured_spec is not None and bool(measured_spec['failures'])
                if outside_spec:
                    p.update(reviewable=False, reason='。'.join(measured_spec['failures']))
                    status = 'review'
                if not job['source_integrity_verified']:
                    p.update(reviewable=False, reason='原 STEP 缺失或与上传记录不符，请重新上传原件。')
                    status = 'review'
                p['quality_level'] = 'C' if (not job['source_integrity_verified'] or cut_problem or outside_spec or p['check_blockers']
                    or (p['state']=='expert' and p['classification']=='make')) else 'B'
                p['signed'] = bool(current_format and sign and p['reviewable'])
                p['signoff_key'] = sign_key
                if p['signed']:
                    p.update(note=sign['note'],reason='此零件的几何、材料和工艺版本已核准。')
                    status = 'ready'
                    if p['classification']=='make' and measured_spec and measured_spec['passed'] and not job['stale']:
                        p['quality_level'] = 'A'
                    elif measured_spec and measured_spec['missing_process_template']:
                        p['reason'] = '折弯参数缺少本件适用的已生效设备与模具模板，须选定模板并重算。'
                    elif p['classification']=='make' and not p['acceptance']:
                        p['reason'] = '核对稿已确认。正式加工交付还需在本件工艺要求中登记版次、公差及工艺依据。'
                if not p['signed']:
                    job['review_count'] += 1
                if job['stale']:
                    status = 'stale'
                if p['quality_level']=='C':
                    p['part_stage']='UNFOLD_FAILED' if p.get('failure_code') else 'VALIDATION_FAILED'
                elif p['quality_level']=='A':
                    p['part_stage']='APPROVED'
                elif returned:
                    p.update(part_stage='REJECTED',reason=p['review_records'][-1]['note'])
                    status='review'
                elif p.get('dxf_validation') and p['dxf_validation'].get('passed'):
                    p['part_stage']='VALIDATED'
                else:
                    p['part_stage']='MANUAL_REVIEW'
                p['status'] = status
                if not full:
                    p.pop('preview',None)
                    p.pop('bends',None)
                job['counts'][status] = job['counts'].get(status,0)+1
                job['parts'].append(p)
            trial_cut.decorate(job,config)
            job['production_ready'] = bool(results and current_format and not job['stale'] and
                                           not job['review_count'] and not job['pending_references'] and
                                           all(p['quality_level']=='A' for p in results if p['classification']=='make') and
                                           (staged or any(p['classification']=='make' for p in results)))
            if job['production_ready'] and full and not (config.get('shop_plans') or config.get('forming_plans')):
                recipe = work.recipe_key(job,config,engine)
                with closing(db.execute('SELECT config FROM production_releases WHERE recipe_key=? AND job NOT IN (SELECT job FROM job_trash) ORDER BY rowid DESC',(recipe,))) as records:
                    for old in records:
                        previous = json.loads(old['config'])
                        if all(previous.get(k)==config.get(k) for k in ('part_edits','materials','extra_blanks','assembly_note','reference_decisions','requirements','acceptance','decisions','drawing_workflow','shop_plans','guided_press','batch_processes')):
                            job['repeat_verified'] = True
                            break
        if job['state']=='done':
            job['task_stage']='READY_TO_EXPORT' if job['production_ready'] else 'REVIEW_REQUIRED'
            issued = job['production_ready'] and db.execute('SELECT 1 FROM release_versions WHERE job=? AND run=? LIMIT 1',
                                                            (job['id'],job['run'])).fetchone()
            if issued and (config.get('shop_plans') or config.get('forming_plans')):
                fingerprint=work.digest([job['digest'],engine,job['revision'],config,work.review_snapshot(job['parts'])])
                issued=db.execute('SELECT 1 FROM production_releases WHERE job=? AND fingerprint=?',(job['id'],fingerprint)).fetchone()
            if issued:
                job['task_stage']='EXPORTED'
            downloads={r['part'] for r in db.execute(
                "SELECT DISTINCT part FROM artifact_downloads WHERE job=? AND version=? AND artifact='qualified_dxf'",
                (job['id'],job['run']))}
            for part in job['parts']:
                if issued or (part['quality_level']=='A' and part['n'] in downloads):
                    part['part_stage']='EXPORTED'
        elif job['state']=='processing':
            job['task_stage']=(job.get('progress') or {}).get('stage','CREATED')
        else:
            job['task_stage']=job['state'].upper()
        if groups:
            job['assembly_groups'] = []
            if job['source_inventory'] and (job['state']=='processing' or job.get('source_integrity_verified')):
                aliases = dict(db.execute('SELECT group_id,alias FROM assembly_group_aliases WHERE job=?',
                                          (job['id'],)))
                questions = () if job['stale'] or job.get('needs_upgrade') else job.get('intake',{}).get('questions',())
                job['assembly_groups'] = assembly_groups.build(job['digest'], job['parts'], job['source_inventory'],
                                                               config, questions, aliases)
        job.pop('digest')
        return job

    def compute(id_, run):
        with job_lifecycle.run_lock(root,id_,run) as acquired, closing(connect()) as db:
            claim = token()
            if not acquired or not job_lifecycle.claim(db,id_,run,claim):
                return
            job = db.execute("SELECT * FROM jobs WHERE id=? AND run=? AND state='processing'",(id_,run)).fetchone()
            if job is None:
                return
            job = dict(job)
            dest = root/id_/run
            source = root/id_/'source.stp'
            previous_run = job_lifecycle.attempt(db,id_,run)['previous_run']
            previous = root/id_/previous_run if previous_run else None
            cfg = None

            def active():
                return job_lifecycle.active(db,id_,run,claim)

            try:
                if release_quality.file_digest(source) != job['digest']:
                    job_lifecycle.finish(db,id_,run,claim,None,'原 STEP 文件已变化，请重新上传。')
                    return
                cfg = json.loads((dest/'input.json').read_text(encoding='utf8'))
                if cfg != json.loads(job['config']):
                    job_lifecycle.finish(db,id_,run,claim,None,'计算配置与保存的工单不一致，请重试本版。')
                    return

                def worker(target, base):
                    worker_config = json.loads((target/'input.json').read_text(encoding='utf8'))
                    (target/'checkpoint-context').write_text(work.digest([job['digest'],engine,worker_config]),encoding='ascii')
                    command=[sys.executable,str(HERE/'geometry.py'),str(source),str(target)]
                    if base:
                        command.append(str(base))
                    with (target/'worker.log').open('wb') as log:
                        job_lifecycle.run_worker(command,log,active)
                    job_lifecycle.require_active(active)
                worker(dest,previous)
                result = json.loads((dest/'result.json').read_text(encoding='utf8'))
                error = result.get('error','')
                if not error and cfg.get('intake_version'):
                    changed=intake.apply_verified_guides(cfg,result['parts'])
                    changed.update(intake.apply_bound_recipes(cfg,job['digest'],result['parts']))
                    if changed:
                        with tempfile.TemporaryDirectory(prefix='matched-',dir=dest) as tmp:
                            updated=Path(tmp)
                            (updated/'input.json').write_text(json.dumps(cfg,ensure_ascii=False),encoding='utf8')
                            (updated/'recompute.json').write_text(json.dumps({'parts':sorted(changed)}),encoding='utf8')
                            worker(updated,dest)
                            first_pass = {p['n']:p for p in result['parts']}
                            result=json.loads((updated/'result.json').read_text(encoding='utf8'))
                            error=result.get('error','')
                            if not error:
                                before = dest/'before-process'
                                before.mkdir(exist_ok=True)
                                for n in changed:
                                    initial = dest/f'{n}-cut.dxf'
                                    if initial.is_file():
                                        shutil.copyfile(initial,before/initial.name)
                                    if not (updated/f'{n}-cut.dxf').is_file():
                                        (dest/f'{n}-cut.dxf').unlink(missing_ok=True)
                                for part in result['parts']:
                                    elapsed = [v for v in (first_pass.get(part['n'],{}).get('calculation_ms'),
                                                           part.get('calculation_ms')) if v is not None]
                                    part['calculation_ms'] = round(sum(elapsed),3) if elapsed else None
                                for artifact in updated.iterdir():
                                    if artifact.is_file():
                                        target=dest/artifact.name
                                        if artifact.name in ('progress.jsonl','worker.log'):
                                            with target.open('ab') as log, artifact.open('rb') as additional:
                                                shutil.copyfileobj(additional,log)
                                            continue
                                        if target.exists() and os.path.samefile(artifact,target):
                                            continue
                                        os.replace(artifact,target)
                if not error:
                    job_lifecycle.require_active(active)
                    result['work_version'] = engine
                    from worker_progress import publish
                    total = len(result['parts'])
                    publish(dest,'VALIDATING',total=total)
                    for ordinal, part in enumerate(result['parts'],1):
                        job_lifecycle.require_active(active)
                        publish(dest,'VALIDATING',part=ordinal,total=total)
                        detail_fields = {k:part[k] for k in ('views','hole_features','bends','preview','fixed_faces','inner_cut_contours','review_features') if k in part}
                        (dest/f"{part['n']}-detail.json").write_text(json.dumps(detail_fields,separators=(',',':')),encoding='utf8')
                        part['bend_count'] = len(part.get('bends') or [])
                        part['has_hem']=any(abs(abs(b['angle'])-180)<.01 for b in part.get('bends',[]))
                        part['geometry_signature'] = work.digest({k:v for k,v in part.items()
                            if k not in ('reason','processes','geometry_signature','dxf_validation','unfold_reuse','calculation_ms','checkpoint_run','review_features','batch_basis','contact_basis','contact_native_frame')})
                        part['dxf_validation'] = release_quality.record(dest, part, cfg, job, run, engine)
                        part['batch_basis'] = batch_process.flat_basis(part)
                        part['contact_basis'] = part['batch_basis']
                        part['contact_native_frame'] = bool(part.get('kind')=='原生展开' and part.get('flat_frames'))
                    job_lifecycle.require_active(active)
                    (dest/'result.json').write_text(json.dumps(result,ensure_ascii=False),encoding='utf8')
                    result.pop('assembly_views',None)
                    for part in result['parts']:
                        part.pop('hole_features',None)
                        part.pop('inner_cut_contours',None)
                        part.pop('views',None)
                        part.pop('fixed_faces',None)
                        part.pop('preview',None)
                        part.pop('bends',None)
                        part.pop('review_features',None)
                        part.pop('flat_frames',None)
                    (dest/'summary.json').write_text(json.dumps(result),encoding='utf8')
            except job_lifecycle.Interrupted:
                return
            except subprocess.TimeoutExpired:
                error = '计算超时，请拆成较小的装配后重试，或交给师傅。'
            except (OSError,subprocess.SubprocessError,ValueError):
                error = '几何计算中断，请重新计算或联系师傅检查文件。'
                log_worker_failure(dest)
            except Exception:
                error = '本次工艺计算未完成，详情见工单运行记录。'
                log_worker_failure(dest)
            job_lifecycle.finish(db,id_,run,claim,cfg,error)

    def log_worker_failure(dest):
        detail = traceback.format_exc()
        try:
            with (dest/'worker.log').open('a',encoding='utf8') as log:
                log.write(detail)
        except OSError:
            app.logger.error('%s',detail)

    def submit_run(id_,run):
        if synchronous:
            compute(id_,run)
        else:
            pool.submit(compute,id_,run)

    def schedule(db, job, config, reuse=None, *, retry=False, submit=True):
        if any(r.get('step_sha256') for r in config['rules']):
            config['source_sha256']=job['digest']
        previous=None
        affected=set()
        if retry:
            old = job_lifecycle.attempt(db,job['id'],job['run'])
            base = root/job['id']/old['previous_run'] if old and old['previous_run'] else None
            if base:
                try:
                    prior = json.loads((base/'summary.json').read_text(encoding='utf8'))
                    if prior.get('work_version')==engine:
                        affected = json.loads((folder(job)/'recompute.json').read_text(encoding='utf8'))['parts']
                        previous = base
                except (OSError, ValueError, KeyError):
                    pass
        elif config.get('intake_version') and job.get('state')=='done' and job.get('revision')==config['revision']:
            base=folder(job)
            before=json.loads(job['config'])
            if (base/'summary.json').is_file() and json.loads((base/'summary.json').read_text(encoding='utf8')).get('work_version')==engine:
                affected=intake.changed_positions(before, config)
                if affected is not None:
                    if affected:
                        previous=base
                        reuse=None
                    else:
                        reuse=base
        run = token()
        dest = root/job['id']/run
        dest.mkdir()
        try:
            (dest/'input.json').write_text(json.dumps(config,ensure_ascii=False),encoding='utf8')
            if retry:
                (dest/'resume-from').write_text(job['run'],encoding='ascii')
            if reuse:
                for source in reuse.iterdir():
                    if source.is_file() and source.name not in ('input.json','recompute.json','resume-from','checkpoint-context'):
                        try:
                            os.link(source,dest/source.name)
                        except OSError:
                            shutil.copyfile(source,dest/source.name)
            if previous:
                (dest/'recompute.json').write_text(json.dumps({'parts':sorted(affected)}),encoding='utf8')
            if not job_lifecycle.reserve(db,job,run,config,previous.name if previous else None,bool(reuse)):
                abort(409,'工单运行状态已变，请刷新后重试。')
        except (OSError, sqlite3.Error, HTTPException):
            if dest.resolve().parent == root/job['id']:
                shutil.rmtree(dest,ignore_errors=True)
            raise
        if submit and not reuse:
            submit_run(job['id'],run)
        return run

    def recover_runs():
        with closing(connect()) as db:
            pending = db.execute("SELECT id,run FROM jobs WHERE state='processing' ORDER BY created,rowid").fetchall()
            for entry in pending:
                id_,run = entry['id'],entry['run']
                try:
                    with job_lifecycle.run_lock(root,id_,run) as locked:
                        if not locked:
                            continue
                        job = db.execute("SELECT * FROM jobs WHERE id=? AND run=? AND state='processing'",
                                         (id_,run)).fetchone()
                        if job is None:
                            continue
                        old = job_lifecycle.attempt(db,id_,run)
                        if old is None or old['worker'] is not None:
                            run = schedule(db,dict(job),json.loads(job['config']),retry=True,submit=False)
                    submit_run(id_,run)
                except HTTPException as exc:
                    if exc.code != 409:
                        raise
                except (OSError, ValueError, sqlite3.Error):
                    app.logger.exception('Could not resume job %s',id_)
                    db.execute("UPDATE jobs SET state='failed',error=? WHERE id=? AND run=? AND state='processing'",
                               ('重启后无法继续计算，请检查原 STEP 文件后重试。',id_,run))

    @app.before_request
    def local_only():
        if request.path == '/api/jobs/batch':
            request.max_content_length = BATCH_LIMIT
        if request.host.split(':')[0].lower() not in ('localhost','127.0.0.1'):
            abort(403,'请从本机访问。')
        origin = request.headers.get('Origin')
        if request.method not in ('GET','HEAD','OPTIONS') and origin and urlsplit(origin).netloc!=request.host:
            abort(403,'请从工作台页面提交。')

    if login_credentials is not None:
        workbench_auth.register(app, login_credentials)

    @app.errorhandler(HTTPException)
    def error(exc):
        if exc.code==413:
            limit = '批量上传合计上限为 640 MB。' if request.path == '/api/jobs/batch' else '单个文件上限为 160 MB。'
            return jsonify(error='上传内容太大。'+limit),413
        return jsonify(error=exc.description),exc.code

    @app.get('/')
    def home():
        return app.send_static_file('index.html')

    @app.get('/api/health')
    def health():
        return jsonify(app='fold-desk',drawing_workflow=1,work_version=engine,
                       login_required=login_credentials is not None)

    @app.get('/api/rules')
    def ruleset():
        with closing(connect()) as db:
            return jsonify(**shared_rules.read(db), recipe_catalog=intake_recipes.catalog())

    @app.get('/api/shops')
    def legacy_shops():
        with closing(connect()) as db:
            return jsonify([dict(id='local',name='测试规则',**shared_rules.read(db))])

    @app.put('/api/rules')
    @app.put('/api/shops/local')
    def save_rules():
        payload = request.get_json()
        rules = get_rules(payload)
        with mutex, closing(connect()) as db:
            guides = work.guides(payload['guides']) if 'guides' in payload else shared_rules.read(db)['guides']
            bindings = shared_rules.read(db)['recipe_bindings']
            if 'recipe_bindings' in payload:
                try:
                    bindings = intake_recipes.select_bindings(payload['recipe_bindings'])
                except ValueError as exc:
                    abort(400, str(exc))
            saved = db.execute('UPDATE workbench_rules SET revision=revision+1,rules=?,guides=?,recipe_bindings=? WHERE id=1 AND revision=?',
                               (json.dumps(rules,ensure_ascii=False),json.dumps(guides,ensure_ascii=False),
                                json.dumps(bindings,ensure_ascii=False),payload.get('revision')))
            if not saved.rowcount:
                abort(409,'规则已变更，请刷新后再编辑。')
            return jsonify(ok=True)

    @app.get('/api/jobs')
    def list_jobs():
        with closing(connect()) as db:
            rows = db.execute('SELECT * FROM jobs WHERE id NOT IN (SELECT job FROM job_trash) ORDER BY created DESC,rowid DESC')
            result = []
            for row in rows:
                summary = present(db,dict(row),False)
                summary['total'] = len(summary.pop('parts'))
                result.append(summary)
            return jsonify(result)

    @app.get('/api/jobs/trash')
    def trashed_orders():
        with closing(connect()) as db:
            rows = db.execute('''SELECT j.id,j.run,j.filename,t.removed_at FROM job_trash t
                JOIN jobs j ON j.id=t.job ORDER BY t.removed_at DESC,t.rowid DESC''')
            return jsonify([dict(row) for row in rows])

    @app.delete('/api/jobs/<id_>')
    @app.post('/api/jobs/<id_>/restore')
    def change_order_visibility(id_):
        payload = request.get_json(silent=True)
        with mutex, closing(connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            job = db.execute('SELECT run,state FROM jobs WHERE id=?',(id_,)).fetchone()
            if not job:
                abort(404,'未找到订单。')
            if not isinstance(payload,dict) or payload.get('run')!=job['run']:
                abort(409,'订单版本已变化，请刷新订单列表后重试。')
            if request.method=='DELETE':
                if job['state']=='processing':
                    job_lifecycle.cancel(db,id_,job['run'])
                db.execute('INSERT OR IGNORE INTO job_trash(job,removed_at) VALUES (?,?)',
                           (id_,datetime.now().isoformat(timespec='seconds')))
            else:
                db.execute('DELETE FROM job_trash WHERE job=?',(id_,))
        return jsonify(ok=True)

    def upload_settings(db,demo):
        material = shared_rules.SAMPLE_MATERIAL if demo else short(request.form.get('material',''),'材料')
        order_sets = work.quantity(request.form.get('order_sets','1'),'订单套数')
        config = shared_rules.read(db)
        config.update(material=material,materials={},order_sets=order_sets,part_edits={},extra_blanks=[],
                      assembly_note='',reuse=request.form.get('reuse','yes')=='yes')
        if request.form.get('intake','0' if demo or 'material' in request.form else '1')=='1':
            config.update(intake_version=1,decisions={},account=short(request.form.get('account',''),'客户'))
        if request.form.get('process_template_id'):
            process_templates.freeze(db,config,request.form['process_template_id'])
        if request.form.get('output_profile'):
            try:
                profile=json.loads(request.form['output_profile'])
            except ValueError:
                abort(400,'切割 DXF 输出设置格式有误。')
            set_cut_profile(config,profile)
        return config

    def upload_name(upload):
        return Path((upload.filename or '').replace('\\','/')).name if upload is not None else ''

    def check_step_name(name):
        if Path(name).suffix.lower() not in ('.step','.stp') or len(name)>240:
            abort(400,'请选择 .stp 或 .step 文件。')

    def step_digest(source):
        if source.stat().st_size>LIMIT:
            abort(413,'文件太大，单个文件上限为 160 MB。')
        with source.open('rb') as stream:
            if b'ISO-10303-21;' not in stream.read(4096).upper():
                abort(400,'文件内容不是有效的 STEP 交换文件。')
            stream.seek(0)
            return hashlib.file_digest(stream,'sha256').hexdigest()

    @app.post('/api/step-preview')
    def preview_upload():
        upload = request.files.get('file')
        name = upload_name(upload)
        check_step_name(name)
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            source = folder/'source.stp'
            upload.save(source)
            digest = step_digest(source)
            try:
                subprocess.run([sys.executable,str(HERE/'geometry.py'),str(source),str(folder),'--preview'],
                               check=True,timeout=120,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                preview = json.loads((folder/'preview.json').read_bytes())
            except (OSError,subprocess.SubprocessError,ValueError):
                abort(422,'STEP 解析预览失败，请检查原文件或重新导出。')
            if 'error' in preview:
                abort(422,preview['error'])
            return jsonify(filename=name,sha256=digest,**preview)

    def upload_job(db,upload,config,*,demo=False):
        id_ = token()
        name = SAMPLE.name if demo else upload_name(upload)
        check_step_name(name)
        dest = root/id_
        dest.mkdir()
        source = dest/'source.stp'
        try:
            if demo:
                shutil.copyfile(SAMPLE,source)
            else:
                upload.save(source)
            digest = step_digest(source)
            if request.form.get('preview_sha256') and request.form['preview_sha256'] != digest:
                abort(409,'文件已与解析预览的版本不同，请重新选择 STEP。')
            if demo:
                config['requirements']=drawing_checks.demo_requirements(digest)
            if not demo and any(r['digest']==digest for r in config.get('recipe_bindings',[])):
                config.setdefault('intake_version',1)
                config.setdefault('decisions',{})
            if config.get('intake_version'):
                intake_recipes.prepare_stock(config,digest)
            recipe = work.recipe_key(dict(digest=digest,demo=demo),config,engine)
            previous=None
            if config['reuse'] and recipe:
                with closing(db.execute('SELECT job,config FROM production_releases WHERE recipe_key=? AND job NOT IN (SELECT job FROM job_trash) ORDER BY rowid DESC',(recipe,))) as matches:
                    if config.get('intake_version'):
                        choices=intake.release_choices(matches)
                        if len(choices)==1:
                            previous=choices[0]
                        elif choices:
                            config['reuse_note']='这个 STEP 有多种已签发做法，请按本单材料和图纸重新确认。'
                    else:
                        previous=matches.fetchone()
            if previous:
                restore_order_documents(config,previous,digest,dest)
            run = schedule(db,dict(id=id_,filename=name,digest=digest,demo=demo,state='new',
                                   created=datetime.now().isoformat(timespec='seconds')),config,submit=False)
        except (HTTPException, OSError, sqlite3.Error):
            if dest.resolve().parent == root:
                shutil.rmtree(dest,ignore_errors=True)
            raise
        submit_run(id_,run)
        return id_

    def restore_order_documents(config,previous,digest,dest):
        from intake_recipes import replay_source_problems

        prior = json.loads(previous['config'])
        if prior.get('drawing_workflow') or prior.get('shop_plans') or prior.get('forming_plans'):
            config['expected_forming']={n:r['plan']['number'] for n,r in prior.get('forming_plans',{}).items()}
            config['expected_drawings']={n:{k:r[k] for k in ('number','revision')} for n,r in prior.get('drawing_workflow',{}).items()}
            config['expected_shop_plans']={n:{k:r['plan'][k] for k in ('number','revision')} for n,r in prior.get('shop_plans',{}).items()}
            config['reuse_note']='上次签发含工单内确认的工艺，请按本单生效图核对适用工序。'
            return
        source_dir=root/previous['job']/'order-documents'
        same_docs=all((source_dir/document['file']).is_file() and
                      hashlib.sha256((source_dir/document['file']).read_bytes()).hexdigest()==key
                      for key,document in prior.get('intake_documents',{}).items())
        if not config.get('intake_version') or (same_docs and not replay_source_problems(digest,prior)):
            config['signoff_scope'] = prior.get('signoff_scope',previous['job'])
            for field in ('part_edits','extra_blanks','assembly_note','materials','reference_decisions','requirements','acceptance','decisions','applied_changes','intake_documents','guided_press','batch_processes'):
                if field in prior:
                    config[field] = prior[field]
            if prior.get('intake_documents'):
                documents=dest/'order-documents'
                documents.mkdir(exist_ok=True)
                for digest_key,document in prior['intake_documents'].items():
                    path=source_dir/document['file']
                    if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest()==digest_key:
                        shutil.copyfile(path,documents/path.name)
        else:
            config['reuse_note']='上次签发所用的图纸或清单已有变化，请按本单依据重新确认。'

    @app.post('/api/jobs')
    @app.post('/api/example')
    def create_job():
        demo = request.path=='/api/example'
        with mutex, closing(connect()) as db:
            if demo and not SAMPLE.is_file():
                abort(404,'未找到随项目提供的示例 STP。')
            id_ = upload_job(db,None if demo else request.files.get('file'),upload_settings(db,demo),demo=demo)
        return jsonify(id=id_,shop='local'),201

    @app.post('/api/jobs/batch')
    def create_batch():
        files = request.files.getlist('files')
        if not files:
            abort(400,'请选择至少一个 STEP 文件。')
        with closing(connect()) as db:
            settings = upload_settings(db,False)
            results = []
            for upload in files:
                item = dict(filename=upload_name(upload))
                try:
                    with mutex:
                        id_ = upload_job(db,upload,deepcopy(settings))
                    item.update(id=id_,shop='local',status=201)
                except HTTPException as exc:
                    item.update(status=exc.code,error=exc.description)
                except (OSError, sqlite3.Error):
                    app.logger.exception('Could not save batch item %s',item['filename'])
                    item.update(status=500,error='文件保存失败，请检查工作区后再试。')
                results.append(item)
        if any('id' in item for item in results):
            return jsonify(results=results),201
        return jsonify(results=results,error='批量文件均未接收，请检查各文件说明。'),400

    @app.post('/api/jobs/<id_>/cancel')
    def cancel_job(id_):
        payload = request.get_json(silent=True)
        with mutex, closing(connect()) as db:
            job = one(db,'jobs',id_)
            if not isinstance(payload,dict) or not job['run'] or payload.get('run')!=job['run']:
                abort(409,'请刷新后取消当前计算版本。')
            if job['state']!='cancelled' and not job_lifecycle.cancel(db,id_,job['run']):
                current = one(db,'jobs',id_)
                if current['run']!=job['run'] or current['state']!='cancelled':
                    abort(409,'这次计算已结束或版本已更新。')
        return jsonify(ok=True,run=job['run'],state='cancelled')

    @app.post('/api/jobs/<id_>/retry')
    def retry_job(id_):
        payload = request.get_json(silent=True)
        with mutex, closing(connect()) as db:
            job = one(db,'jobs',id_)
            if not isinstance(payload,dict) or payload.get('run')!=job['run'] or job['state'] not in ('failed','cancelled'):
                abort(409,'请刷新后重试失败或已取消的计算版本。')
            run = schedule(db,job,json.loads(job['config']),retry=True)
            current = one(db,'jobs',id_)
        return jsonify(ok=True,run=run,state=current['state'])

    def mesh_inventory(job):
        interim=folder(job)/'inventory.json'
        recognised=job['state']=='processing' and interim.is_file()
        if (job['state']!='done' and not recognised) or job['run']!=request.args.get('run'):
            abort(409,'图纸版本已变化。')
        summary=folder(job)/'summary.json'
        if not summary.is_file():
            summary=folder(job)/'result.json'
        return json.loads((interim if recognised else summary).read_text(encoding='utf8'))['parts']

    def mesh_response(id_,source_n):
        cache = root/id_/(f'mesh-v2-{source_n}.json' if source_n else 'assembly-mesh-v3.json')
        with mesh_lock:
            if not cache.is_file():
                temp = cache.with_suffix('.tmp')
                try:
                    subprocess.run([sys.executable,str(HERE/'model_view.py'),str(root/id_/'source.stp'),
                                    str(source_n),str(temp)],check=True,timeout=120,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                    os.replace(temp,cache)
                except (OSError,subprocess.SubprocessError):
                    abort(422,'该实体的三维预览生成失败，仍可使用二维投影视图。')
                finally:
                    temp.unlink(missing_ok=True)
        return send_file(cache,mimetype='application/json',max_age=0)

    @app.get('/api/jobs/<id_>/assembly-mesh')
    def assembly_mesh(id_):
        with closing(connect()) as db:
            job = one(db,'jobs',id_)
        if not mesh_inventory(job):
            abort(404,'装配中没有可查看的实体。')
        return mesh_response(id_, 0)

    @app.get('/api/jobs/<id_>/parts/<int:n>/mesh')
    def mesh_file(id_,n):
        with closing(connect()) as db:
            job = one(db,'jobs',id_)
        part = next((p for p in mesh_inventory(job) if p['n']==n),None)
        if not part:
            abort(404)
        return mesh_response(id_, part.get('source_n',n))

    @app.get('/api/jobs/<id_>/parts/<int:n>')
    def part_geometry(id_,n):
        with closing(connect()) as db:
            job = one(db,'jobs',id_)
            if job['run']==request.args.get('run') and job['state']=='processing' and (folder(job)/'inventory.json').is_file():
                return jsonify({})
            if job['state']!='done' or job['run']!=request.args.get('run'):
                abort(409,'图纸版本已变化，请刷新。')
            target = folder(job)/f'{n}-detail.json'
            if target.is_file():
                return send_file(target,mimetype='application/json',max_age=0)
            result = json.loads((folder(job)/'result.json').read_text(encoding='utf8'))
            part = next((p for p in result['parts'] if p['n']==n),None)
            if part is None:
                abort(404)
            return jsonify({k:part[k] for k in ('views','hole_features','bends','preview','fixed_faces','inner_cut_contours','review_features') if k in part})

    @app.get('/api/jobs/<id_>/parts/<int:n>/review-versions')
    def review_versions(id_,n):
        from viewer_review import drawing, snapshots

        with closing(connect()) as db:
            job = one(db, 'jobs', id_)
        if job['state'] != 'done' or job['run'] != request.args.get('run'):
            abort(409, '请刷新后对比已完成的版本。')
        order = root/id_
        versions = snapshots(order, job['run'], n)
        if not versions or not versions[0]['current']:
            abort(404, '当前版本没有此零件。')
        compare = request.args.get('compare')
        if compare is None:
            return jsonify(versions=versions)
        snapshot = next((row for row in versions if row['run'] == compare), None)
        if snapshot is None:
            abort(404, '本工单没有此零件的指定版本。')
        try:
            return jsonify(comparison=drawing(order, snapshot, n))
        except (OSError, ValueError, KeyError, StopIteration):
            abort(422, '此版本的展开图无法读取。')

    @app.get('/api/jobs/<id_>/review-log')
    def review_log(id_):
        with closing(connect()) as db:
            job = one(db, 'jobs', id_)
        if job['state'] == 'processing' or job['run'] != request.args.get('run'):
            abort(409, '请在本版计算结束后查看日志。')
        path = folder(job)/'worker.log'
        if not path.is_file():
            abort(404, '此版本没有运行日志。')
        return send_file(path, mimetype='text/plain', as_attachment=True, max_age=0)

    @app.get('/api/jobs/<id_>/review-records')
    def review_records(id_):
        with closing(connect()) as db:
            one(db, 'jobs', id_)
            return jsonify([dict(row) for row in db.execute(
                'SELECT run,part,reviewer,recorded_at,result,note,basis FROM part_reviews WHERE job=? ORDER BY id DESC',
                (id_,))])

    @app.get('/api/jobs/<id_>')
    def get_job(id_):
        with closing(connect()) as db:
            return jsonify(present(db,one(db,'jobs',id_),geometry=request.args.get('brief')!='1',groups=True))

    @app.post('/api/jobs/<id_>/group-alias')
    def group_alias(id_):
        payload = request.get_json(silent=True)
        if not isinstance(payload,dict):
            abort(400,'请提交装配分组和别名。')
        group = work.text_field(payload.get('group'),'分组',64,True)
        alias = work.text_field(payload.get('alias'),'分组别名',100)
        expected = work.text_field(payload.get('expected_alias'),'编辑前的别名',100)
        with mutex, closing(connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            with db:
                job = one(db,'jobs',id_)
                if job['state']!='done' or payload.get('run')!=job['run']:
                    abort(409,'拆件结果已变化，请刷新后再保存分组别名。')
                detail = present(db,job,geometry=False,groups=True)
                existing = next((item for item in detail['assembly_groups'] if item['id']==group),None)
                if existing is None:
                    abort(409,'该分组的装配位置已变化，请刷新后再保存别名。')
                if existing['alias']!=expected and existing['alias']!=alias:
                    return jsonify(error='本组别名已由其他窗口修改，请核对后再保存。',alias=existing['alias']),409
                if alias:
                    db.execute('''INSERT INTO assembly_group_aliases(job,group_id,alias) VALUES (?,?,?)
                                  ON CONFLICT(job,group_id) DO UPDATE SET alias=excluded.alias''', (id_,group,alias))
                else:
                    db.execute('DELETE FROM assembly_group_aliases WHERE job=? AND group_id=?',(id_,group))
        return jsonify(ok=True,group=group,alias=alias)

    @app.post('/api/jobs/<id_>/group-material')
    def group_material(id_):
        payload = request.get_json(silent=True)
        if not isinstance(payload,dict):
            abort(400,'请提交位置、材料和依据。')
        selected = payload.get('parts')
        if (not isinstance(selected,list) or not selected or any(type(n) is not int for n in selected)
                or len(set(selected))!=len(selected)):
            abort(400,'请选择本版待确认材料的零件位置。')
        material = work.text_field(payload.get('material'),'材料',100,True)
        evidence = work.text_field(payload.get('evidence'),'材料依据',400,True)

        def stale_run():
            return jsonify(error='拆件结果已变化，请刷新并重新选择。',reason='run',conflicts=sorted(selected)),409

        with mutex, closing(connect()) as db:
            job = one(db,'jobs',id_)
            if job['state']!='done' or payload.get('run')!=job['run']:
                return stale_run()
            config = json.loads(job['config'])
            detail = present(db,job,geometry=False,groups=True)
            if detail['stale'] or detail.get('needs_upgrade'):
                return jsonify(error='请先按当前规则重新计算，再批量确认材料。',reason='rules',conflicts=sorted(selected)),409
            if not detail.get('source_integrity_verified'):
                return jsonify(error='原 STEP 缺失或已变化，请重新上传原件。',reason='source',conflicts=sorted(selected)),409
            conflicts = assembly_groups.material_conflicts(detail['parts'],config,detail['assembly_groups'],selected,material)
            if conflicts:
                numbers = '、'.join(str(n) for n in conflicts[:12])
                if len(conflicts)>12:
                    numbers += f' 等 {len(conflicts)} 处'
                return jsonify(error=f'位置 {numbers} 的材料或加工依据需单独核对，请重新选择。',
                               reason='material',conflicts=conflicts),409
            parts = {part['n']:part for part in detail['parts']}
            for n in selected:
                intake.set_material(config,parts[n],material,evidence)
            try:
                run = schedule(db,job,config)
            except HTTPException as exc:
                if exc.code == 409:
                    return stale_run()
                raise
        return jsonify(ok=True,run=run,parts=selected)

    @app.post('/api/jobs/<id_>/<action>')
    def action(id_, action):
        payload = request.get_json(silent=True) or {}
        with mutex, closing(connect()) as db:
            job = one(db,'jobs',id_)
            if job['state']=='processing':
                abort(409,'此订单正在计算，请稍候。')
            if 'run' in payload and payload['run']!=job['run']:
                abort(409,'结果已更新，请刷新后操作。')
            config = json.loads(job['config'])
            if action=='recalculate':
                if payload.get('guided') is True:
                    if job['state']!='done' or payload.get('run')!=job['run']:
                        abort(409,'请刷新工单并使用当前计算结果进入分步操作。')
                    config['intake_version']=1
                    config.setdefault('decisions',{})
                config.pop('customer',None)
                intake.clear_bound_edits(config)
                config.update(shared_rules.read(db))
                if config.get('intake_version'):
                    intake_recipes.prepare_stock(config,job['digest'])
                process_templates.freeze(db,config,payload.get('process_template_id',(config.get('process_template') or {}).get('id')))
                if job['demo'] and 'requirements' not in config:
                    config['requirements']=drawing_checks.demo_requirements(job['digest'])
                schedule(db,job,config)
                return jsonify(ok=True)
            grouped_answer = action=='answers' and 'assembly_group' in payload
            detail = present(db,job,geometry=False,groups=grouped_answer)
            if action in ('settings','edit','add-blank','remove-blank','requirements') and payload.get('run')!=job['run']:
                abort(409,'请刷新后再修改当前版本。')
            if detail['stale']:
                abort(409,'请先按当前测试规则重新计算。')
            if action=='answers':
                if not config.get('intake_version') or job['state']!='done' or payload.get('run')!=job['run'] or detail.get('needs_upgrade'):
                    abort(409,'请刷新并使用当前拆件结果答复。')
                if grouped_answer:
                    group = next((g for g in detail['assembly_groups'] if g['id']==payload['assembly_group']),None)
                    question = next((q for q in detail['intake']['questions'] if q['id']==payload.get('question')),None)
                    ids = payload.get('parts')
                    if (not group or not question or question['kind'] not in ('material','operations','supply','bend')
                            or not isinstance(ids,list) or not ids or not all(type(n) is int for n in ids)
                            or not set(ids).issubset(set(group['parts']).intersection(question['parts']))):
                        return jsonify(error='分组或问题范围已变化，请在当前清单重新选择位置。',reason='group'),409
                    work.text_field(payload.get('evidence'),'本组共用的依据',400,True)
                    if question['kind']=='material':
                        material = work.text_field(payload.get('value'),'材料',100,True)
                        conflicts = assembly_groups.material_conflicts(detail['parts'],config,[group],ids,material)
                        if conflicts:
                            return jsonify(error='所选位置的材料或工艺依据需要单独核对。',conflicts=conflicts,reason='group'),409
                intake.apply_answer(config,job['digest'],detail,folder(job),payload)
                if config==json.loads(job['config']):
                    return jsonify(ok=True,unchanged=True)
                schedule(db,job,config)
                return jsonify(ok=True)
            if action=='settings' and job['state']=='done':
                before_profile=config.get('output_profile')
                if 'output_profile' in payload:
                    set_cut_profile(config,payload['output_profile'])
                config['order_sets'] = work.quantity(payload.get('order_sets'), '订单套数')
                if 'reference_decisions' in payload:
                    rows = work.reference_decisions(payload['reference_decisions'],detail['references'])
                    for key,row in rows.items():
                        old=config.get('reference_decisions',{}).get(key,{})
                        if all(row[k]==old.get(k) for k in ('disposition','reference_name')):
                            rows[key]={**old,**row}
                    config['reference_decisions'] = rows
                config['assembly_note'] = work.text_field(payload.get('assembly_note',''),'装配或独立交付要求',1500)
                reuse = not detail.get('needs_upgrade') and before_profile==config.get('output_profile')
                schedule(db,job,config,reuse=folder(job) if reuse else None)
                return jsonify(ok=True)
            part = next((p for p in detail['parts'] if p['n']==payload.get('part')),None)
            if part is None:
                abort(400,'未找到零件。')
            if action=='requirements':
                if detail.get('needs_upgrade'):
                    abort(409,'请先重新计算旧版工单。')
                rows=drawing_checks.requirements(payload.get('requirements'))
                if part['classification']=='buy' and any(r['kind']!='manual' for r in rows):
                    abort(400,'外购件可登记人工核对事项。')
                config.setdefault('requirements',{})[str(part['n'])]=rows
                if 'acceptance' in payload:
                    specs = config.setdefault('acceptance', {})
                    if payload['acceptance'] is None:
                        specs.pop(str(part['n']), None)
                    elif part['classification'] == 'make':
                        specs[str(part['n'])] = release_quality.order_spec(payload['acceptance'])
                    else:
                        abort(400, '外购件不适用切割图验收要求。')
                schedule(db,job,config,reuse=folder(job))
            elif action=='material':
                if part.get('forming_parent',part['n'])!=part['n']:
                    abort(409,'同一原板拆出的板坯共用材料，请在原件修改材料后重核拆缝方案。')
                material=short(payload.get('material'),'材料',True)
                if config.get('intake_version'):
                    if part['classification']=='buy':
                        abort(400,'请在采购项中核对型号和供货方式。')
                    intake.set_material(config,part,material,work.text_field(payload.get('evidence') or '本单拆图员确认','材料依据',400))
                else:
                    config['materials'][str(part['n'])]=material
                schedule(db,job,config)
            elif action in ('edit','add-blank','remove-blank'):
                n = part['n']
                if part.get('forming_parent',n)!=n:
                    abort(409,'这块板坯由拆缝自动生成，请回到原件修改拆缝和折弯方案。')
                if action=='edit' and part.get('forming_stock_edited'):
                    abort(409,'当前显示的是改形后的板坯。请在「拆缝与折弯」暂时恢复原板，再编辑原件。')
                if action=='remove-blank' and str(n) in config.get('forming_plans',{}):
                    config['forming_plans'].pop(str(n))
                blanks = config.setdefault('extra_blanks',[])
                can_reuse = False
                if action=='remove-blank':
                    if not any(b['n']==n for b in blanks):
                        abort(400,'只可移除人工新增的板坯。')
                    config['extra_blanks'] = [b for b in blanks if b['n']!=n]
                    for field in ('part_edits','requirements','acceptance','materials','decisions','applied_changes','guided_press','batch_processes'):
                        config.get(field,{}).pop(str(n),None)
                else:
                    edit_data = payload.get('edit')
                    prior = part.get('edit',{}) if action=='edit' else {}
                    bends = ()
                    if (action=='edit' and not detail.get('needs_upgrade') and
                            isinstance(edit_data,dict) and edit_data.get('bend_extents')):
                        snapshot = folder(job)/f'{n}-detail.json'
                        drawing = json.loads(snapshot.read_text(encoding='utf8')) if snapshot.is_file() else part
                        bends = drawing.get('bends',())
                    edit = work.part_edit(edit_data,prior=prior,bends=bends)
                    if action=='edit' and edit['classification']=='buy' and any(
                            c['requirement']['kind']!='manual' for c in part['checks']):
                        abort(409,'此件有自制工艺要求，请先核对并调整要求，再改为外购。')
                    material = short(payload.get('material',part['material']),'材料')
                    if action=='edit' and config.get('intake_version'):
                        if material!=part['material']:
                            if config.get('applied_changes',{}).get(str(n)):
                                abort(409,'此件已按原材料生成加工内容。请先在拆件页修改材料，再定位本件工序。')
                            intake.set_material(config,part,material,edit['evidence'] or '本单零件编辑')
                        if edit['classification']!=part['classification']:
                            method='buy' if edit['classification']=='buy' else 'make'
                            intake.apply_answer(config,job['digest'],detail,folder(job),dict(question='revise:supply',parts=[n],
                                value=method,model=edit['part_name'],evidence=edit['evidence']))
                    if action=='add-blank':
                        if len(blanks)>=200 or n>=1000000 or not edit.get('contours') or edit['classification']!='make':
                            abort(400,'新增板坯需要原始实体、独立闭合轮廓及工艺依据。')
                        source_n = n
                        n = max([1000000,*(b['n'] for b in blanks)])+1
                        blanks.append(dict(n=n,source_n=source_n))
                    can_reuse = (action=='edit' and not detail.get('needs_upgrade') and material==part['material'] and
                                 work.geometry_inputs(prior)==work.geometry_inputs(edit))
                    if can_reuse and edit==prior:
                        return jsonify(ok=True,part=n,unchanged=True)
                    config['materials'][str(n)] = material
                    config.setdefault('part_edits',{})[str(n)] = edit
                    if action=='edit':
                        guided_press.reconcile(config,n,edit)
                        batch_process.reconcile(config,n,edit)
                schedule(db,job,config,reuse=folder(job) if can_reuse else None)
                return jsonify(ok=True,part=n)
            elif action in ('approve','return-review'):
                if action=='return-review':
                    if payload.get('run')!=job['run'] or job['state']!='done':
                        abort(409,'请刷新并核对当前零件版本。')
                    save_review(db,job,part,payload,'returned')
                    return jsonify(ok=True)
                checks=part['checks']
                if part.get('drawing_workflow_problem'):
                    abort(409,part['drawing_workflow_problem'])
                if part.get('forming_problem'):
                    abort(409,part['forming_problem'])
                if part.get('shop_problem') or part.get('shop_hold'):
                    abort(409,part.get('shop_problem') or part['shop_hold'])
                if part['check_blockers']:
                    abort(409,'工单要求与图纸实测不符，请处理差异后核准。')
                if part.get('unresolved_recipes'):
                    abort(409,'图纸工艺依据待核。'+part['unresolved_recipes'][0])
                if checks and (payload.get('run')!=job['run'] or payload.get('confirmed')!=[c['id'] for c in checks]):
                    abort(409,'请按当前版本逐项确认工艺要求。')
                if not part['reviewable'] or detail.get('needs_upgrade') or payload.get('checked') is not True:
                    abort(409,'请先核对本版可签发的工艺图。旧订单请重新计算。')
                if not payload.get('run'):
                    if part['edit'] or part['state']!='draft':
                        abort(409,'签发须提交当前核图版本。')
                    scope = id_ if job['demo'] or not config.get('reuse',True) else ''
                    db.execute("INSERT OR REPLACE INTO approvals VALUES ('local',?,'',?,?,?,?,?)",
                               (job['revision'],job['digest'],part['n'],part['material'],scope,short(payload.get('note',''),'核图备注')))
                    return jsonify(ok=True,production_signed=False)
                note = work.text_field(payload.get('note',''),'核准备注',400)
                db.execute('BEGIN IMMEDIATE')
                with db:
                    save_review(db,job,part,payload,'approved')
                    db.execute('INSERT OR REPLACE INTO part_signoffs VALUES (?,?,?)',
                               (part['signoff_key'],note,datetime.now().isoformat(timespec='seconds')))
            else:
                abort(404)
            return jsonify(ok=True)

    def save_review(db,job,part,payload,result):
        reviewer = work.text_field(payload.get('reviewer',''),'审核人',100,True)
        basis = work.text_field(payload.get('basis',''),'审核依据',400,True)
        note = work.text_field(payload.get('note',''),'退回原因或核准备注',400,result=='returned')
        values = (job['id'],job['run'],part['n'],part['signoff_key'],reviewer,result,note,basis)
        previous = db.execute('''SELECT job,run,part,fingerprint,reviewer,result,note,basis
                                 FROM part_reviews WHERE fingerprint=? ORDER BY id DESC LIMIT 1''',
                              (part['signoff_key'],)).fetchone()
        if previous and tuple(previous)==values:
            return
        db.execute('''INSERT INTO part_reviews(job,run,part,fingerprint,reviewer,result,note,basis,recorded_at)
                      VALUES (?,?,?,?,?,?,?,?,?)''', (*values,datetime.now().astimezone().isoformat()))

    @app.get('/api/jobs/<id_>/quality-report')
    def quality_report(id_):
        with mutex, closing(connect()) as db:
            job = present(db,one(db,'jobs',id_),geometry=False)
            if job['state'] not in ('done','failed','cancelled') or request.args.get('run')!=job['run']:
                abort(409,'请等待计算结束并刷新工单版本。')
            report = job_quality_report.build(job,folder(job))
            response=jsonify(report)
            response.headers.set('Content-Disposition','attachment',filename='quality-'+job['run']+'.json')
            return response

    @app.get('/api/jobs/<id_>/test-dxf')
    @app.get('/api/jobs/<id_>/parts/<int:number>/test-dxf')
    def download_test_cut(id_,number=None):
        with mutex, closing(connect()) as db:
            job = present(db,one(db,'jobs',id_),geometry=False)
            if job['state']!='done' or request.args.get('run')!=job['run']:
                abort(409,'请刷新并使用当前已完成的工单版本。')
            if number is not None:
                part = next((p for p in job['parts'] if p['n']==number),None)
                if part is None:
                    abort(404,'零件不存在。')
                if 'test_cut' not in part:
                    abort(409,'该位置不是自制板件。')
                if not part['test_cut']['ready']:
                    abort(409,part['test_cut']['issues'][0]['message'])
                parts = [part]
            else:
                state = job['test_cut']
                if not state['ready']:
                    pending = '、'.join(f'#{n:02d}' for n in state['pending'])
                    abort(409,f'{pending} 的切割图仍待处理。' if pending else '本单暂无自制板件。')
                parts = [p for p in job['parts'] if 'test_cut' in p]
            records = []
            files = []
            for part in parts:
                n = part['n']
                try:
                    content = (folder(job)/f'{n}-validated.dxf').read_bytes()
                except OSError:
                    abort(409,'本版切割图缺失，请重新计算。')
                digest = part['dxf_validation']['sha256']
                if hashlib.sha256(content).hexdigest() != digest:
                    abort(409,'文件与本版验证记录不符，请重新计算。')
                name = f'零件{n:03d}-测试切割.dxf'
                files.append((name,content))
                records.append(dict(part=n,name=part['part_name'],material=part['material'],
                                    file=name,sha256=digest,processes=part['processes']))
            if number is not None:
                return send_file(io.BytesIO(files[0][1]),as_attachment=True,mimetype='application/dxf',
                                 download_name=files[0][0])
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer,'w',zipfile.ZIP_DEFLATED) as archive:
                for name,content in files:
                    archive.writestr(name,content)
                archive.writestr('测试切割清单.json',json.dumps(
                    dict(purpose='测试切割',job=job['id'],run=job['run'],parts=records),ensure_ascii=False,indent=2))
            buffer.seek(0)
            return send_file(buffer,as_attachment=True,mimetype='application/zip',
                             download_name=Path(job['filename']).stem+'-测试切割.zip')

    @app.get('/api/jobs/<id_>/parts/<int:number>/qualified-dxf')
    def qualified_cut(id_,number):
        with mutex, closing(connect()) as db:
            job = present(db,one(db,'jobs',id_),geometry=False)
            if not job.get('run') or request.args.get('run') != job['run']:
                abort(409,'请刷新并使用当前工单版本。')
            part = next((p for p in job['parts'] if p['n']==number),None)
            if part is None:
                abort(404,'零件不存在。')
            if part['quality_level']!='A':
                abort(409,'本件尚未通过当前版本的加工图验收。')
            content = (folder(job)/f'{number}-validated.dxf').read_bytes()
            if hashlib.sha256(content).hexdigest() != part['dxf_validation']['sha256']:
                abort(409,'文件与本版验证记录不符，请重新计算。')
            db.execute('INSERT INTO artifact_downloads(job,version,part,artifact,sha256) VALUES (?,?,?,?,?)',
                       (id_,job['run'],number,'qualified_dxf',part['dxf_validation']['sha256']))
            return send_file(io.BytesIO(content),as_attachment=True,mimetype='application/dxf',
                             download_name=f'零件{number:03d}-合格切割图.dxf')

    @app.get('/api/jobs/<id_>/<kind>')
    def download(id_,kind):
        with mutex, closing(connect()) as db:
            job = present(db,one(db,'jobs',id_))
            if kind not in ('package','handoff'):
                abort(404)
            handoff = kind=='handoff'
            available = [p for p in job['parts'] if p['status']=='ready']
            if not handoff and not available:
                abort(409,'还没有可放行的零件。')
            if handoff and job['state']=='processing':
                abort(409,'请等待解析完成。')
            name = '师傅核对包' if handoff else '零件核对稿'
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer,'w',zipfile.ZIP_DEFLATED) as z:
                if handoff:
                    try:
                        source_content = (root/id_/'source.stp').read_bytes()
                    except OSError:
                        abort(409,'已存原 STEP 缺失，请重新上传原件。')
                    if hashlib.sha256(source_content).hexdigest() != job['source_sha256']:
                        abort(409,'已存原 STEP 与上传摘要不符，请重新上传原件。')
                    z.writestr(job['filename'], source_content)
                manifest = io.StringIO()
                writer = csv.writer(manifest)
                writer.writerow(['零件','材料','厚度 mm','每套数量','状态','说明'])
                for p in job['parts']:
                    cells = [p['n'],p['material'],p.get('thickness',''),p.get('per_set',1),STATUS[p['status']],p['reason']]
                    writer.writerow(["'"+v if isinstance(v,str) and v.startswith(('=','+','-','@','\t','\r')) else v for v in cells])
                z.writestr('全单状态清单.csv',manifest.getvalue().encode('utf-8-sig'))
                if job['warnings']:
                    z.writestr('整单提醒.txt','\n'.join(job['warnings']))
                if job['error']:
                    z.writestr('读取问题.txt',job['error'])
                parts = job['parts'] if handoff else available
                for p in parts:
                    path = folder(job)/f'{p["n"]}-cut.dxf'
                    if p.get('classification')=='buy' or 'size' not in p or not path.exists():
                        continue
                    prefix = ('核对初稿' if handoff else '零件核对稿')+f'/零件{p["n"]:03d}/'
                    if p.get('forming_plan'):
                        z.writestr(prefix+'拆缝与折弯.json',json.dumps({k:p.get(k) for k in
                            ('forming_parent','forming_index','forming_edition','forming_plan','forming_report','forming_problem')},ensure_ascii=False,indent=2))
                    if p.get('shop_plan'):
                        if p.get('shop_problem') or p.get('dxf_validation_problem'):
                            z.writestr(prefix+'后工序待核.txt',p.get('shop_problem') or p['dxf_validation_problem'])
                        else:
                            import shop_plan_export
                            shop_plan_export.write_review(z,prefix+'后工序/',job,p,folder(job))
                    if p.get('drawing_process'):
                        record=dict(p['drawing_process'],current_problem=p['drawing_workflow_problem'],checks=p['checks'])
                        z.writestr(prefix+'图上确认工艺.json',json.dumps(record,ensure_ascii=False,indent=2))
                    if handoff:
                        z.write(path,prefix+'切割.dxf')
                    else:
                        proof = p['dxf_validation']
                        verified = (folder(job)/f'{p["n"]}-validated.dxf').read_bytes()
                        if hashlib.sha256(verified).hexdigest() != proof['sha256']:
                            abort(409,'切割 DXF 与本版验证记录不符，请重新计算。')
                        z.writestr(prefix+'切割.dxf', verified)
                        z.writestr(prefix+'数字验证.json',json.dumps(proof,ensure_ascii=False,indent=2))
                    z.writestr(prefix+'加工单.html',guide(job,p))
            buffer.seek(0)
            return send_file(buffer,as_attachment=True,mimetype='application/zip',
                             download_name=('演示_' if job['demo'] else '')+Path(job['filename']).stem+'_'+name+'.zip')
    reference_dxf.register(app,connect,mutex,one,present,folder,schedule)
    drawing_workflow.register(app,connect,mutex,one,present,folder,schedule)
    shop_plan.register(app,connect,mutex,one,present,folder,schedule,batch_catalog=batch_process.catalog_for)
    forming_plan.register(app,connect,mutex,one,present,folder,schedule)
    process_templates.register(app,connect,mutex)
    intake_bom.register(app,connect,mutex,one,present,folder,schedule)
    guided_settings.register(app,connect,mutex,one,present,schedule)
    guided_press.register(app,connect,mutex,one,present,folder,schedule)
    batch_process.register(app,connect,mutex,one,present,folder,schedule)
    issue_orders.register(app,root,connect,mutex,one,present,folder,token,engine)
    recover_runs()
    return app


if __name__=='__main__':
    from waitress import serve
    credentials = workbench_auth.credentials_from_environment()
    host = os.environ.get('FOLD_DESK_HOST', '127.0.0.1')
    port = int(os.environ.get('FOLD_DESK_PORT',8765))
    app = create_app(login_credentials=credentials)
    print(f'http://{host}:{port}',flush=True)
    serve(app,host=host,port=port,max_request_body_size=BATCH_LIMIT,threads=6)
