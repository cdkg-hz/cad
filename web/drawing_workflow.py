"""Order-owned source drawings, confirmed feature selections and revision-limited replay."""
from collections import defaultdict
from contextlib import closing
from copy import deepcopy
from functools import lru_cache
import hashlib
import io
import json
from pathlib import Path
import tempfile
import uuid

from flask import abort, jsonify, request, send_file
from shapely.geometry import LineString, Polygon
from shapely.geometry import Point

import drawing_checks
import work_orders as work


SCHEMA = """
CREATE TABLE IF NOT EXISTS drawing_blobs(sha256 TEXT PRIMARY KEY, content BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS order_drawings(
    id TEXT PRIMARY KEY, job TEXT NOT NULL, part INTEGER NOT NULL, name TEXT NOT NULL,
    number TEXT NOT NULL, revision TEXT NOT NULL, sha256 TEXT NOT NULL, role TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 0, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE UNIQUE INDEX IF NOT EXISTS active_part_drawing ON order_drawings(job,part) WHERE active=1;
CREATE INDEX IF NOT EXISTS part_document_list ON order_drawings(job,part);
"""
DRAWING = '工艺原图'
ATTACHMENTS = {'.pdf', '.png', '.jpg', '.jpeg', '.csv', '.xlsx', '.xls', '.docx', '.txt'}
LIMIT = 32*1024*1024


def document_bytes(db, doc):
    row = db.execute('SELECT content FROM drawing_blobs WHERE sha256=?', (doc['sha256'],)).fetchone()
    if not row or hashlib.sha256(row[0]).hexdigest() != doc['sha256']:
        abort(409, '图纸原件缺失或内容已变化，请重新核对资料。')
    return row[0]


def active_documents(db, job_id):
    return {str(row['part']): dict(row) for row in db.execute(
        'SELECT * FROM order_drawings WHERE job=? AND active=1', (job_id,))}


def attachments_for_rule(db,job_id,n):
    rows=db.execute('SELECT name,role,revision,sha256 FROM order_drawings WHERE job=? AND part=? AND role!=? ORDER BY rowid',
                    (job_id,n,DRAWING))
    latest={(r['role'],r['name']):dict(r) for r in rows}
    return [latest[k] for k in sorted(latest)]


def binding_context(part, config):
    n = str(part['n'])
    edit = config.get('part_edits', {}).get(n, {})
    # These inputs can change the cut coordinate system and the validity of a drawing decision.
    return work.digest([part.get('occurrence_key'), part.get('material'), part.get('thickness'),
                        part.get('size'), part.get('classification'), config.get('account',''),
                        config.get('revision'),config.get('process_template'), config.get('decisions',{}).get(n,{}).get('bend_rules'),
                        {k:edit[k] for k in ('contours','basis','native_unfold','local_edges','bend_extents') if edit.get(k)}])


def problem(db, doc, rule, part, config):
    if not doc and not rule:
        expected=config.get('expected_drawings',{}).get(str(part['n']))
        return (f"上次签发引用了 {expected['number']} {expected['revision']}，本单需要上传并核实生效图。"
                if expected else '')
    if not doc or not rule or rule['document'] != doc['id']:
        return '本件工艺图纸已登记或已换版，请在「图上确认工艺」核实当前版的孔位和工艺线。'
    acceptance=config.get('acceptance',{}).get(str(part['n']))
    if acceptance and acceptance['drawing_revision']!=doc['revision']:
        return f"核准依据版次 {acceptance['drawing_revision']} 与生效工艺图版次 {doc['revision']} 不同，请核对本件工艺要求。"
    row = db.execute('SELECT content FROM drawing_blobs WHERE sha256=?',(doc['sha256'],)).fetchone()
    if not row or hashlib.sha256(row[0]).hexdigest()!=rule['sha256']:
        return '当前工艺依据的原图缺失或摘要不符，请核实并重新确认。'
    if binding_context(part, config) != rule['context']:
        return '本件材料、板坯或折弯条件已变化，请按当前条件重新确认图纸工艺。'
    if attachments_for_rule(db,doc['job'],part['n'])!=rule.get('attachments',[]):
        return '本件的补充工艺资料已变化，请查看附件后重新确认图纸工艺。'
    procs = part.get('processes',[])
    if any(p not in procs for p in rule['processes']):
        return '本件已确认的工艺线或加工面被修改，请按当前图纸重新核对。'
    return ''


def measured_checks(rule, facts):
    if not rule:
        return []
    groups = defaultdict(list)
    for hid,diameter in rule['hole_diameters'].items():
        groups[diameter].append(hid)
    source = f"{rule['number']} {rule['revision']} · {rule['source']}"
    rows = [dict(kind='hole', label=f'图上确认的 Ø{d:g} 底孔', diameter=d, hole_ids=sorted(ids),
                 count=len(ids), source=source) for d,ids in groups.items()]
    checks = drawing_checks.evaluate(rows,facts)
    # Each selected group owns its segments only. Other independent operations remain valid.
    if rule['processes']:
        segments = [[p[k] for k in ('x','y','x2','y2')] for p in rule['processes']]
        kind = rule['processes'][0]['kind']
        row = dict(kind=kind,label='图上确认的数冲工位' if kind=='punch' else '图上确认的定位线',
                   segments=segments,count=len(segments),source=source)
        subset = None
        if facts is not None:
            target = [drawing_checks.line_key(s) for s in segments]
            index=3 if kind=='punch' else 1
            layer=facts[index] if len(facts)>index else []
            matching = [s for s in layer if len(s)==4 and any(
                max(abs(a-b) for a,b in zip(drawing_checks.line_key(s),key)) <= drawing_checks.READBACK_MM
                for key in target)]
            subset = (facts[0],[],[],matching) if kind=='punch' else (facts[0],matching)
        checks.extend(drawing_checks.evaluate([row],subset))
    return checks


@lru_cache(maxsize=4)
def drawing_geometry(digest, suffix, content):
    from drawing_features import read_features
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)/('drawing'+suffix)
        path.write_bytes(content)
        try:
            return read_features(path)
        except (ValueError, OSError) as exc:
            abort(422,str(exc)[:400])


def merge_edit(edit, old, resolved):
    edit = deepcopy(edit)
    holes = edit.setdefault('hole_diameters',{})
    processes = edit.setdefault('processes',[])
    if old:
        for hid,d in old['hole_diameters'].items():
            if holes.get(hid)==d:
                if hid in old['prior_holes']:
                    holes[hid]=old['prior_holes'][hid]
                else:
                    holes.pop(hid,None)
        for p in old['added_processes']:
            if p in processes:
                processes.remove(p)
    prior = {hid:holes[hid] for hid in resolved['hole_diameters'] if hid in holes}
    holes.update(resolved['hole_diameters'])
    added = []
    for p in resolved['processes']:
        key = drawing_checks.line_key([p[k] for k in ('x','y','x2','y2')])
        matches = [q for q in processes if q['kind'] in ('mark','punch') and q.get('geometry')!='arc' and
                   drawing_checks.line_key([q[k] for k in ('x','y','x2','y2')])==key]
        if matches:
            if len(matches)>1 or any(matches[0].get(k)!=p.get(k) for k in ('kind','face','tool','direction')):
                abort(409,'所选线与现有工艺重叠或加工面冲突，请先核对原工序。')
            # Preserve the original label and all fields of an independently entered mark.
            p.update(matches[0])
        else:
            processes.append(p)
            added.append(p)
    return edit, prior, added


def register(app, connect, mutex, one, present, folder, schedule):
    base='/api/jobs/<job_id>/parts/<int:n>/drawing-workflow'

    def current(db,job_id,n,run=None):
        job=one(db,'jobs',job_id)
        if job['state']!='done' or (run is not None and job['run']!=run):
            abort(409,'计算版本已变化或正在计算，请刷新当前工单。')
        info=present(db,job,geometry=False)
        if info['stale'] or info['needs_upgrade'] or not info['source_integrity_verified']:
            abort(409,'原件或规则版本已变化，请先重新计算本单。')
        part=next((p for p in info['parts'] if p['n']==n),None)
        if not part or part['classification']!='make':
            abort(409,'请选择本版自制件。')
        detail_file=folder(job)/f'{n}-detail.json'
        detail=json.loads(detail_file.read_bytes()) if detail_file.is_file() else {}
        return job,part,json.loads(job['config']),detail

    def doc_by_id(db,job_id,n,identifier, *, drawing=True):
        row=db.execute('SELECT * FROM order_drawings WHERE id=? AND job=? AND part=?',(identifier,job_id,n)).fetchone()
        if not row or (row['role']==DRAWING)!=drawing:
            abort(404,'本件没有这份资料。')
        return dict(row)

    def reusable(db, job, part, config, doc):
        if not doc:
            return []
        result={}
        ctx=binding_context(part,config)
        attachments=attachments_for_rule(db,job['id'],part['n'])
        rows=db.execute("""SELECT j.id, j.config FROM jobs j JOIN order_drawings d ON j.id=d.job
                        WHERE j.digest=? AND j.id!=? AND j.state='done' AND j.id NOT IN (SELECT job FROM job_trash) AND d.active=1 AND d.part=?
                        AND d.sha256=? AND d.number=? AND d.revision=? AND j.revision=?""",
                        (job['digest'],job['id'],part['n'],doc['sha256'],doc['number'],doc['revision'],job['revision']))
        for row in rows:
            cfg=json.loads(row['config'])
            saved=cfg.get('drawing_workflow',{}).get(str(part['n']))
            if not saved or saved['scope']!='same_revision' or saved['context']!=ctx:
                continue
            if (saved.get('attachments',[])!=attachments or
                    attachments_for_rule(db,row['id'],part['n'])!=attachments):
                continue
            if not db.execute('SELECT 1 FROM order_drawings WHERE id=? AND active=1 AND job=?',(saved['document'],row['id'])).fetchone():
                continue
            result[saved['id']]=saved
        return list(result.values())

    @app.get(base)
    def drawing_workflow_info(job_id,n):
        with mutex,closing(connect()) as db:
            job,part,cfg,detail=current(db,job_id,n,request.args.get('run'))
            docs=[dict(r) for r in db.execute('SELECT * FROM order_drawings WHERE job=? AND part=? ORDER BY rowid DESC',(job_id,n))]
            drawings=[d for d in docs if d['role']==DRAWING]
            active=next((d for d in drawings if d['active']),None)
            return jsonify(run=job['run'],part=n,problem=part['drawing_workflow_problem'],documents=drawings,attachments=[d for d in docs if d['role']!=DRAWING],
                           rule=cfg.get('drawing_workflow',{}).get(str(n)),reusable=reusable(db,job,part,cfg,active),
                           model=dict(holes=detail.get('hole_features',[]),outline=detail.get('preview',[])))

    @app.post(base+'/document')
    @app.post(base+'/attachment')
    def add_drawing_document(job_id,n):
        active=request.path.endswith('/document')
        upload=request.files.get('file')
        if not upload:
            abort(400,'请选择要保存的资料。')
        name=work.text_field(Path(upload.filename.replace(chr(92),'/')).name,'文件名',180,True)
        suffix=Path(name).suffix.lower()
        revision=work.text_field(request.form.get('revision'),'资料版次',80,True)
        number=work.text_field(request.form.get('number',''),'图号',100,active)
        role=DRAWING if active else work.text_field(request.form.get('role'),'资料用途',80,True)
        if not active and role==DRAWING:
            abort(400,'请从工艺原图入口上传 DWG 或 DXF。')
        if suffix not in ({'.dwg','.dxf'} if active else ATTACHMENTS):
            abort(400,'不支持此文件类型。')
        raw=upload.stream.read(LIMIT+1)
        if not 0<len(raw)<=LIMIT:
            abort(400,'资料为空或超过 32 MB。')
        sha=hashlib.sha256(raw).hexdigest()
        geo=drawing_geometry(sha,suffix,raw) if active else None
        with mutex,closing(connect()) as db:
            current(db,job_id,n,request.form.get('run',''))
            db.execute('BEGIN IMMEDIATE')
            with db:
                doc=db.execute('''SELECT * FROM order_drawings WHERE job=? AND part=? AND number=? AND revision=?
                               AND sha256=? AND role=? AND active=?''',(job_id,n,number,revision,sha,role,int(active))).fetchone()
                if not doc:
                    identifier=uuid.uuid4().hex
                    db.execute('INSERT OR IGNORE INTO drawing_blobs VALUES (?,?)',(sha,raw))
                    if active:
                        db.execute('UPDATE order_drawings SET active=0 WHERE job=? AND part=? AND active=1',(job_id,n))
                    db.execute('INSERT INTO order_drawings(id,job,part,name,number,revision,sha256,role,active) VALUES(?,?,?,?,?,?,?,?,?)',
                               (identifier,job_id,n,name,number,revision,sha,role,int(active)))
                    doc=doc_by_id(db,job_id,n,identifier,drawing=active)
            return jsonify(document=dict(doc),drawing=geo)

    @app.get(base+'/document/<identifier>')
    @app.get(base+'/attachment/<identifier>')
    def get_drawing_document(job_id,n,identifier):
        is_drawing='/document/' in request.path
        with closing(connect()) as db:
            doc=doc_by_id(db,job_id,n,identifier,drawing=is_drawing)
            raw=document_bytes(db,doc)
        suffix=Path(doc['name']).suffix.lower()
        if is_drawing:
            return jsonify(document=doc,drawing=drawing_geometry(doc['sha256'],suffix,raw))
        inline=request.args.get('inline')=='1' and suffix in {'.pdf','.png','.jpg','.jpeg'}
        return send_file(io.BytesIO(raw),download_name=doc['name'],as_attachment=not inline,max_age=0)

    @app.post(base+'/preview')
    @app.post(base+'/apply')
    @app.post(base+'/reuse')
    def confirm_drawing_workflow(job_id,n):
        from drawing_features import resolve_selection
        payload=request.get_json()
        if not isinstance(payload,dict):
            abort(400,'请提交本版图纸工艺。')
        action=request.path.rsplit('/',1)[1]
        with mutex,closing(connect()) as db:
            job,part,cfg,detail=current(db,job_id,n,payload.get('run',''))
            if part.get('forming_stock_edited'):
                abort(409,'请在「拆缝与折弯」恢复原板后定位孔和工艺线，再应用拆缝。')
            if not part.get('size') or not detail.get('preview'):
                abort(409,'当前件尚无可用展开，先在工单待确认项核对材料和折弯条件。')
            doc=doc_by_id(db,job_id,n,payload.get('document',''))
            if not doc['active']:
                abort(409,'已更换生效图，请按当前版本重新选孔和标线。')
            if action!='preview' and payload.get('confirmed') is not True:
                abort(409,'请先确认本单的图纸依据、工艺和加工面。')
            if action=='reuse':
                rule=next((r for r in reusable(db,job,part,cfg,doc) if r['id']==payload.get('id')),None)
                if not rule:
                    abort(409,'当前 STEP、图纸版次、原件或材料条件没有对应的可复用规则。')
                payload={**rule['selection'],'source':rule['source'],'scope':rule['scope']}
            source=work.text_field(payload.get('source',''),'本单工艺依据',210,True)
            scope=payload.get('scope','order')
            if scope not in ('order','same_revision'):
                abort(400,'请选择仅本单或限定同版复用。')
            selection={k:payload.get(k) for k in ('anchors','circles','lines','face')}
            selection['face']=payload.get('face','')
            line_kind=payload.get('line_kind','mark')
            if line_kind not in ('mark','punch'):
                abort(400,'请选择打标或数冲。')
            if line_kind=='punch' and selection['lines']:
                selection.update(line_kind='punch',tool=work.text_field(payload.get('tool',''),'数冲模具',100,True),
                                 direction=work.text_field(payload.get('direction',''),'数冲凸向',100,True))
                selection['face']=selection['direction']
            drawing=drawing_geometry(doc['sha256'],Path(doc['name']).suffix.lower(),document_bytes(db,doc))
            holes=detail.get('hole_features',[])
            try:
                resolved=resolve_selection(drawing,holes,selection)
            except ValueError as exc:
                abort(422,str(exc))
            if line_kind=='punch':
                for p in resolved['processes']:
                    p.pop('face',None)
                    p.update(kind='punch',tool=selection['tool'],direction=selection['direction'],label='图纸数冲工位')
            # Use the real cut rings when marks approach a hole or the outside of the part.
            if resolved['processes']:
                from reference_dxf import profile
                try:
                    cut=profile(folder(job)/f'{n}-cut.dxf')
                except (ValueError,OSError) as exc:
                    abort(422,f'无法在当前板坯上校核标线范围：{exc}')
                origin=cut['origin']
                stock=Polygon(cut['outer']+origin,[c['points']+origin for c in cut['inner']]).buffer(.01)
                # Check the new openings too when the same confirmation enlarges a bottom hole.
                for h in holes:
                    diameter=resolved['hole_diameters'].get(h['id'])
                    if diameter and diameter>h['diameter']:
                        stock=stock.difference(Point(h['x'],h['y']).buffer(diameter/2))
                for line in resolved['processes']:
                    if not stock.covers(LineString([(line['x'],line['y']),(line['x2'],line['y2'])])):
                        abort(422,'所选打标线跨出本件板材或经过切孔，请核对配准方向和选线。')
            resolved['before']={h['id']:h['diameter'] for h in holes if h['id'] in resolved['hole_diameters']}
            key=str(n)
            old=cfg.get('drawing_workflow',{}).get(key)
            edit,prior,added=merge_edit(cfg['part_edits'].get(key,{}),old,resolved)
            if old:
                remaining=edit['hole_diameters']
                selected=resolved['hole_diameters']
                resolved['restored_holes']={
                    h['id']:remaining.get(h['id'],h.get('original_diameter',h['diameter']))
                    for h in holes if h['id'] in old['hole_diameters'] and h['id'] not in selected}
                resolved['removed_processes']=[p for p in old['added_processes'] if p not in edit['processes']]
            if action=='preview':
                return jsonify(resolved)
            selection['face']=selection.get('face') or ''
            rule=dict(document=doc['id'],number=doc['number'],revision=doc['revision'],sha256=doc['sha256'],
                      attachments=attachments_for_rule(db,job_id,n),
                      scope=scope,source=source,selection=selection,face=selection['face'],context=binding_context(part,cfg),
                      hole_diameters=resolved['hole_diameters'],processes=resolved['processes'],
                      prior_holes=prior,added_processes=added,before=resolved['before'],confirmed_run=job['run'])
            rule['id']=work.digest([job['digest'],n,rule['sha256'],rule['number'],rule['revision'],rule['context'],selection,source])
            cfg['part_edits'][key]=edit
            cfg.setdefault('drawing_workflow',{})[key]=rule
            run=schedule(db,job,cfg)
            return jsonify(ok=True,run=run)
