"""Preview STEP-referenced operations before applying one group to a flat pattern."""
from contextlib import closing
from functools import lru_cache
import json
import math

import ezdxf
from flask import abort, jsonify, request
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union
from shapely import STRtree

import work_orders as work
from profile_measure import JOIN_MM, overlaps_straight_segment, read_cut_loops
from shop_plan import contact_context


def flat_basis(part):
    return work.digest([part.get('size'), part.get('drawing_origin'), part.get('fixed_face'),
                        part.get('flat_frames'), (part.get('dxf_validation') or {}).get('stock_fingerprint'),
                        [row.get('points') for row in part.get('bends', [])]])


def geometry_problem(records, part, parts_by_number, config):
    if any(record['basis'] != part.get('batch_basis') for record in records.values()):
        return '批量工序的展开基准已变化，请打开「批量设置工序」重新预览并保存。'
    for record in records.values():
        if record.get('members') and record.get('contact_context')!=contact_context(part,parts_by_number,config,record['members']):
            return '加筋或接触面的装配状态已变化，请重新预览本组定位线。'
    return ''


def reconcile(config, n, edit):
    """An individual edit releases just those lines from bulk ownership."""
    groups = config.get('batch_processes', {}).get(str(n), {})
    for key, group in list(groups.items()):
        kept = {i: row for i, row in group['owned'].items() if row in edit.get('processes', [])}
        missing = group['owned'].keys() - kept.keys()
        if missing:
            group['excluded'] = sorted(set(group['excluded']) | missing)
            group['owned'] = kept
        if not kept:
            del groups[key]
    if not groups:
        config.get('batch_processes', {}).pop(str(n), None)


def cut_references(doc, bends):
    refs = {}
    def add(kind, points, condition=()):
        points = [[round(float(v), 6) for v in p[:2]] for p in points]
        distance = math.dist(*points)
        if distance < .001:
            return
        key = kind + '-' + work.digest(sorted(points))[:18]
        refs[key] = dict(id=key, kind=kind, points=points,
                         family=work.digest([kind, round(distance, 3), *condition])[:18],
                         label=f'{"折位" if kind == "bend" else "直边"} · {distance:.3f}'.rstrip('0').rstrip('.')+' mm')
    for bend in bends:
        if len(bend.get('points', [])) == 2:
            add('bend', bend['points'], [bend.get('angle'), bend.get('radius')])
    for entity in doc.modelspace().query('*[layer=="CUT"]'):
        edges = entity.virtual_entities() if entity.dxftype() in ('LWPOLYLINE', 'POLYLINE') else [entity]
        for edge in edges:
            if edge.dxftype() == 'LINE':
                add('edge', [tuple(edge.dxf.start), tuple(edge.dxf.end)])
    return list(refs.values())


@lru_cache(maxsize=4)
def _catalog(directory, n, source_digest, supplies, classifications):
    from batch_geometry import inspect_batch_geometry
    report = json.loads((directory/'result.json').read_bytes())
    part = next(row for row in report['parts'] if row['n'] == n)
    config = dict(source_sha256=source_digest,
                  decisions={part:{'supply':supply} for part,supply in supplies},
                  part_edits={part:{'classification':value} for part,value in classifications})
    geometry = inspect_batch_geometry(directory.parent/'source.stp', n, report, config)
    doc = ezdxf.readfile(directory/f'{n}-cut.dxf')
    return dict(**geometry, size=part['size'], outline=part['preview'], basis=flat_basis(part),
                cut_refs=cut_references(doc, part.get('bends', [])))


def catalog_for(job, n, config, directory):
    # Run geometry is immutable. Eligibility comes from the current order decisions.
    supplies = tuple(sorted((key, row['supply']) for key,row in config.get('decisions',{}).items()
                            if row.get('supply')))
    classifications = tuple(sorted((key, row['classification']) for key,row in config.get('part_edits',{}).items()
                                    if row.get('classification')))
    return _catalog(directory, n, job['digest'], supplies, classifications)


def ids(data, field, *, required=False):
    values = data.get(field, [])
    if (not isinstance(values, list) or len(values)>5000 or
            any(not isinstance(i, str) or not i or len(i)>180 for i in values) or
            len(values)!=len(set(values)) or required and not values):
        abort(422, '请在本版图上选择有效且不重复的位置。')
    return sorted(values)


def cut_lines(model, spec):
    refs = {r['id']:r for r in model['cut_refs']}
    if not set(spec['refs']) <= refs.keys():
        abort(409, '参考直边或折位已变动，请在本版展开图重新选择。')
    result = []
    for ref_id in spec['refs']:
        a, b = refs[ref_id]['points']
        if spec['anchor']=='end':
            a, b = b, a
        start = [(v+w)/2 for v,w in zip(a,b)] if spec['anchor']=='middle' else list(a)
        angle = math.atan2(b[1]-a[1], b[0]-a[0]) + math.radians(spec['angle'])
        end = [start[0]+spec['length']*math.cos(angle), start[1]+spec['length']*math.sin(angle)]
        result.append(dict(id=ref_id, points=[start,[round(v,6) for v in end]]))
    return result


def _line_shape(op):
    if op.get('geometry')!='arc' and all(k in op for k in ('x','y','x2','y2')):
        return LineString([(op['x'],op['y']),(op['x2'],op['y2'])])
    return None


def check_segments(lines, kind, remaining, path):
    doc = ezdxf.readfile(path)
    loops, _ = read_cut_loops(doc.modelspace().query('*[layer=="CUT"]'))
    rings = sorted((Polygon(loop.coords) for loop in loops), key=lambda p:-p.area)
    if not rings:
        abort(409, '本版板坯轮廓不可用，请先核对展开。')
    stock = Polygon(rings[0].exterior, [r.exterior for r in rings[1:]])
    allowed = stock.buffer(.001)
    occupied = [_line_shape(op) for op in remaining if op['kind']==kind]
    occupied = [s for s in occupied if s is not None]
    if kind=='cut_open':
        occupied.append(stock.boundary)
    prior = unary_union(occupied)
    active = []
    for row in lines:
        line = LineString(row['points'])
        problem = row.get('problem','')
        if overlaps_straight_segment(line,prior):
            problem = '与已有割线重叠' if kind=='cut_open' else '与已有打标线重叠'
        elif not allowed.covers(line):
            problem = '线段超出板坯或穿过孔位'
        elif kind=='cut_open' and line.crosses(prior):
            problem = '与已有割线相交'
        row['problem'] = problem
        if row['selected']:
            active.append((row,line))
    geometries=[shape for _,shape in active]
    if geometries:
        pairs=STRtree(geometries).query(geometries,predicate='dwithin',distance=JOIN_MM).T
        for i,j in pairs:
            if i<j and (overlaps_straight_segment(geometries[i],geometries[j]) or
                        kind=='cut_open' and geometries[i].crosses(geometries[j])):
                active[i][0]['problem'] = active[j][0]['problem'] = '本组选中的线段重叠或相交'


def prepare(model, payload, records, prior_edit, path):
    kind = payload.get('kind')
    if kind not in ('mark','cut_open'):
        abort(422,'请选择定位打标或独立激光割线。')
    group_id = payload.get('group_id')
    if group_id is not None and (not isinstance(group_id,str) or group_id not in records or records[group_id]['kind']!=kind):
        abort(409,'已保存工序组已变化，请重新打开。')
    old = records.get(group_id,{})
    remaining = list(prior_edit.get('processes', []))
    for owned in old.get('owned',{}).values():
        if owned in remaining:
            remaining.remove(owned)
    if payload.get('remove') is True:
        if not old:
            abort(409,'请选择一组已经保存的工序。')
        return dict(old,owned={}),dict(prior_edit,processes=remaining),[],True
    spec = dict(kind=kind)
    by_edge = kind=='mark' and payload.get('pattern')=='contact'
    if not by_edge:
        spec['length'] = work.number(payload.get('length'),'线长',True)
        if spec['length']<.001:
            abort(422,'请输入至少 0.001 mm 的线长。')
    if kind=='mark':
        from batch_geometry import frame_marks
        spec.update(pattern='contact' if by_edge else 'frame',face=payload.get('face'))
        if spec['face'] not in ('内侧','外侧'):
            abort(422,'请选择打标加工面。')
        if by_edge:
            spec['refs'] = ids(payload,'refs',required=True)
            contacts = {row['id']:row for row in model['contacts']}
            if not set(spec['refs']) <= contacts.keys():
                abort(409,'接触边已变动，请在当前装配位置重新选择。')
            lines = [dict(id=i,points=contacts[i]['points']) for i in spec['refs']]
            spec['members'] = sorted({contacts[i]['member'] for i in spec['refs']})
        else:
            spec['groups'] = ids(payload,'groups',required=True)
            try:
                lines = frame_marks(model,spec['groups'],spec['length'])
            except ValueError as exc:
                abort(422,str(exc))
            spec['members'] = sorted({m for group in model['groups'] if group['id'] in spec['groups'] for m in group['members']})
    else:
        spec.update(refs=ids(payload,'refs',required=True),anchor=payload.get('anchor'),angle=work.number(payload.get('angle'),'割线方向角'))
        if spec['anchor'] not in ('start','end','middle'):
            abort(422,'请选择割线起点。')
        lines = cut_lines(model,spec)
    spec['excluded'] = ids(payload,'excluded')
    if not set(spec['excluded']) <= {row['id'] for row in lines}:
        abort(409,'待取消的位置已变动，请重新预览。')
    excluded = set(spec['excluded'])
    lines = [dict(row,selected=row['id'] not in excluded) for row in lines]
    if len(remaining)+len(lines)-len(excluded)>1000:
        abort(422,'本件最多保存 1000 道工序，请缩小选择范围。')
    check_segments(lines, kind, remaining, path)
    owned = {}
    for row in lines:
        if row['selected']:
            a,b = row['points']
            op = dict(kind=kind,view='flat',x=a[0],y=a[1],x2=b[0],y2=b[1],
                      label='独立激光割线' if kind=='cut_open' else spec['face']+'加筋定位打标')
            if kind=='mark':
                op['face']=spec['face']
            owned[row['id']]=work.process(op)
    key = group_id or 'B'+work.digest([payload['run'],spec])[:20]
    record = dict(spec,id=key,basis=model['basis'],owned=owned)
    edit = dict(prior_edit,processes=[*remaining,*owned.values()])
    # Preserve established ordering if this group's contents didn't change.
    if old.get('owned')==owned:
        edit = prior_edit
    valid = bool(owned or old) and not any(row['selected'] and row['problem'] for row in lines)
    return record,edit,lines,valid


def register(app, connect, mutex, one, present, folder, schedule):
    base='/api/jobs/<job_id>/parts/<int:n>/batch-process'

    def current(db, job_id, n, run):
        job = one(db,'jobs',job_id)
        if job['state']!='done' or not run or job['run']!=run:
            abort(409,'计算版本已变化，请刷新后重新预览。')
        info = present(db,job,geometry=False)
        if info['needs_upgrade'] or info['stale'] or not info['source_integrity_verified']:
            abort(409,'请先按当前 STEP 和工艺版本重新计算。')
        part = next((p for p in info['parts'] if p['n']==n),None)
        if part is None:
            abort(404,'本工单没有这个零件。')
        if (part.get('classification')!='make' or not part.get('size') or
                part.get('forming_parent',n)!=n or part.get('forming_stock_edited') or
                part.get('failure_code') or part.get('dxf_validation_problem')):
            abort(409,'请选择有有效展开图的原始自制板件。')
        cfg = json.loads(job['config'])
        decision=cfg.get('decisions',{}).get(str(n),{})
        if decision.get('supply') in ('buy','outsource') or (not decision.get('supply') and part.get('supply_candidate')):
            abort(409,'请先确认当前板件为厂内自制。')
        return job,cfg,part,{p['n']:p for p in info['parts']}

    @app.get(base)
    def batch_info(job_id,n):
        with mutex,closing(connect()) as db:
            job,cfg,_,_ = current(db,job_id,n,request.args.get('run'))
            records = cfg.get('batch_processes',{}).get(str(n),{})
        model = catalog_for(job,n,cfg,folder(job))
        public = {k:model[k] for k in ('groups','footprints','contacts','warning','cut_refs','size','outline')}
        return jsonify(**public,run=job['run'],saved=[
            {k:v for k,v in row.items() if k not in ('basis','owned','contact_context','members')} for row in records.values()])

    @app.post(base+'/preview')
    @app.post(base+'/apply')
    def batch_save(job_id,n):
        data = request.get_json(silent=True)
        if not isinstance(data,dict):
            abort(400,'请选择本次批量工序。')
        applying = request.path.endswith('/apply')
        with mutex,closing(connect()) as db:
            job,cfg,part,parts_by_number = current(db,job_id,n,data.get('run'))
        model = catalog_for(job,n,cfg,folder(job))
        key = str(n)
        records = cfg.get('batch_processes',{}).get(key,{})
        old_edit = cfg.get('part_edits',{}).get(key,{})
        record,edit,lines,valid = prepare(model,data,records,old_edit,folder(job)/f'{n}-cut.dxf')
        if record.get('members'):
            record['contact_context']=contact_context(part,parts_by_number,cfg,record['members'])
        token = work.digest([job_id,n,job['run'],record,edit]) if valid else None
        if not applying:
            return jsonify(token=token,lines=lines)
        if not token or data.get('token')!=token:
            abort(409,'选择、参数或版本已变化，请先预览并处理标红的位置。')
        # STEP transfer and spatial checks can take seconds. Recheck the snapshot
        # before writing so other operators can continue using the workbench.
        with mutex,closing(connect()) as db:
            live,_,_,_ = current(db,job_id,n,data['run'])
            if live['config']!=job['config']:
                abort(409,'工单设置已变化，请刷新后重新预览。')
            if records.get(record['id'])==record and old_edit==edit:
                return jsonify(unchanged=True,run=job['run'])
            stored=cfg.setdefault('batch_processes',{}).setdefault(key,{})
            if record['owned']:
                stored[record['id']] = record
            else:
                stored.pop(record['id'],None)
            if not stored:
                del cfg['batch_processes'][key]
            edit = dict(edit)
            if record['owned']:
                edit['evidence'] = edit.get('evidence') or '由操作者按本版 STEP 展开预览并确认'
            cfg.setdefault('part_edits',{})[key]=edit
            decision=cfg.get('decisions',{}).get(key,{})
            if record['kind']=='mark' and record['owned'] and 'operations' in decision and 'mark' not in decision['operations']:
                decision['operations'].append('mark')
            return jsonify(run=schedule(db,live,cfg),group_id=record['id'])
