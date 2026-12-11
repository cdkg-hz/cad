"""Confirm a shared bottom-hole specification against individual, witnessed holes."""
from contextlib import closing
from copy import deepcopy
import json
import math

import ezdxf
from flask import abort, jsonify, request
from shapely.errors import GEOSException
from shapely.geometry import LineString, Point, Polygon

from profile_measure import points_of, read_cut_loops
import work_orders as work


PROJECTIONS = {'top': (0, 1, 2), 'front': (0, 2, 1), 'right': (1, 2, 0)}
POSITION_MM = .02


def _vector(value):
    return (isinstance(value, list) and len(value) == 3 and
            all(type(n) in (int, float) and math.isfinite(n) for n in value))


def _normal(hole):
    axis = hole.get('world_axis')
    if _vector(axis) and math.hypot(*axis) > .001:
        length = math.hypot(*axis)
        return [value / length for value in axis]
    return None


def projection(hole, views):
    """Use model-space millimetres. SVG Y inversion is a display operation."""
    axis, center = _normal(hole), hole.get('world_center')
    if axis is None or not _vector(center):
        return None
    candidates = [view for view, (_, _, depth) in PROJECTIONS.items()
                  if view in views and abs(axis[depth]) >= .5]
    if not candidates:
        return None
    view = max(candidates, key=lambda name: abs(axis[PROJECTIONS[name][2]]))
    u, v, _ = PROJECTIONS[view]
    return dict(view=view, x=center[u], y=center[v])


def _hole_witness(hole):
    return dict(flat=[hole['x'], hole['y']], original_diameter=hole.get('original_diameter', hole['diameter']),
                world_center=hole.get('world_center'), world_axis=hole.get('world_axis'))


def _same_witness(before, hole, *, allow_new_world=False):
    after = _hole_witness(hole)
    if abs(before['original_diameter']-after['original_diameter']) > .001 or math.dist(before['flat'], after['flat']) > POSITION_MM:
        return False
    for key, tolerance in [('world_center', POSITION_MM), ('world_axis', .0001)]:
        if before[key] is None and (after[key] is None or allow_new_world):
            continue
        if before[key] is None or after[key] is None or math.dist(before[key], after[key]) > tolerance:
            return False
    return True


def _matches_operation(old, new):
    return (all(old.get(key) == new.get(key) for key in ('kind','view','hole_id','model','face')) and
            old.get('x2') is None and old.get('y2') is None and _same_pick(old, new))


def _same_pick(old, new):
    return (old.get('view') == new.get('view') and old.get('x') is not None and old.get('y') is not None and
            math.dist((old['x'], old['y']), (new['x'], new['y'])) <= POSITION_MM)


def _at_hole(operation, hole):
    axes = PROJECTIONS.get(operation.get('view'))
    center = hole.get('world_center')
    if not axes or not _vector(center):
        return False
    u, v, _ = axes
    return _same_pick(operation, dict(view=operation['view'], x=center[u], y=center[v]))


def _conflicting_pick(processes, hole, holes):
    return any(row.get('hole_id') != hole['id'] and _at_hole(row, hole) and
               not _at_hole(row, holes.get(row.get('hole_id'), {})) for row in processes)


def _by_hole(processes):
    indexed = {}
    for row in processes:
        if row.get('kind') == 'press' and row.get('hole_id'):
            indexed.setdefault(row['hole_id'], []).append(row)
    return indexed


def _read_detail(directory, n):
    try:
        return json.loads((directory/f'{n}-detail.json').read_text(encoding='utf8'))
    except (OSError, ValueError):
        return {}


def _bend_zones(detail):
    zones = []
    for bend in detail.get('bends', []):
        segment = bend.get('extent_choices', {}).get('flange') or bend.get('points')
        if not segment or len(segment) < 2:
            continue
        line = LineString(segment)
        allowance = bend.get('allowance_mm') or 2*(bend.get('half_allowance') or 0)
        zones.append(line.buffer(allowance/2, cap_style='flat') if allowance > 0 else line)
    return zones


def _enlarges_into_bend(hole, diameter, zones):
    if diameter <= hole.get('original_diameter', hole['diameter']) + .0001:
        return False
    center = Point(hole['x'], hole['y'])
    return any(zone.distance(center) <= diameter/2 for zone in zones)


def _saved_rows(part, config, detail):
    key = str(part['n'])
    entries = config.get('guided_press', {}).get(key, {})
    if not entries:
        return {}
    edit = config.get('part_edits', {}).get(key, {})
    press = [row for row in edit.get('processes', []) if row['kind'] == 'press']
    operations = _by_hole(press)
    holes = _known_holes(detail)
    zones = _bend_zones(detail)
    result = {}
    for hid, saved in entries.items():
        reasons = []
        if part.get('material') != saved.get('material') or part.get('thickness') != saved.get('thickness'):
            reasons.append('材料或板厚已变化')
        if hid not in holes or not _same_witness(saved['witness'], holes[hid]):
            reasons.append('本版孔位依据已变化')
        elif abs(holes[hid]['diameter']-saved['diameter']) > .001:
            reasons.append('本版展开孔径已变化')
        elif _enlarges_into_bend(holes[hid], saved['diameter'], zones):
            reasons.append('本版扩孔范围进入折弯区')
        if edit.get('hole_diameters', {}).get(hid) != saved['diameter']:
            reasons.append('孔径编辑已变化')
        if not saved['operation']:
            reasons.append('压铆型号、加工面或成形定位待确认')
        else:
            existing = operations.get(hid, [])
            if (len(existing) != 1 or not _matches_operation(existing[0], saved['operation']) or
                    hid in holes and _conflicting_pick(press, holes[hid], holes)):
                reasons.append('压铆工序已变化')
        result[hid] = dict(saved, status='pending' if reasons else 'ready', reasons=reasons)
    return result


def decorate(part, config, directory):
    if str(part['n']) not in config.get('guided_press', {}):
        return
    rows = _saved_rows(part, config, _read_detail(directory, part['n']))
    pending = [hid for hid, row in rows.items() if row['status'] == 'pending']
    part.update(guided_press_count=len(rows), guided_press_pending=len(pending), guided_press_problem='')
    if pending:
        ids = '、'.join(pending[:8]) + (' 等' if len(pending) > 8 else '')
        part['guided_press_problem'] = f'{ids} 共 {len(pending)} 处压铆待确认，请打开批量压铆核对。'


def reconcile(config, n, edit):
    """An explicit general-editor removal retires the corresponding guided row."""
    records = config.get('guided_press', {})
    rows = records.get(str(n), {})
    holes, processes = edit.get('hole_diameters', {}), _by_hole(edit.get('processes', []))
    for hid in list(rows):
        if hid not in holes and hid not in processes:
            rows.pop(hid)
    if not rows:
        records.pop(str(n), None)
    if not records:
        config.pop('guided_press', None)


def _known_holes(detail):
    seen, duplicate = {}, set()
    for hole in detail.get('hole_features', []):
        hid = hole['id']
        if hid in seen:
            duplicate.add(hid)
        seen[hid] = hole
    return {hid: h for hid, h in seen.items() if hid not in duplicate}


def _selection(payload):
    ids = payload.get('hole_ids')
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 3000 or
            any(not isinstance(hid, str) or not hid or len(hid) > 180 for hid in ids) or len(ids) != len(set(ids))):
        abort(400, '请选择互不重复的圆孔。')
    diameter = work.number(payload.get('diameter'), '安装底孔直径 mm', True)
    if not .2 <= diameter <= 10000:
        abort(400, '安装底孔直径须在 0.2 至 10000 mm 内。')
    if abs(diameter-round(diameter, 4)) > 1e-9:
        abort(400, '安装底孔直径最多保留四位小数。')
    model = work.text_field(payload.get('model', ''), '五金型号', 100)
    face = work.text_field(payload.get('face', ''), '压铆面', 100)
    source = work.text_field(payload.get('source', ''), '本单工艺依据', 400, True)
    if payload.get('cut_only') is True:
        status = 'cut'
    else:
        status = 'pending' if payload.get('diameter_only') is True or not (model and face) else 'ready'
    return sorted(ids), round(diameter, 4), model, face, source, status


def _validate_cut(path, selected, diameter):
    """Measure enlargement against the current DXF, including non-round cutouts."""
    growing = [hole for hole in selected if diameter - hole['diameter'] > .0001]
    if not growing:
        return
    try:
        doc = ezdxf.readfile(path)
        model = doc.modelspace()
        rings, duplicates = read_cut_loops(model.query('*[layer=="CUT"]'))
        if doc.units != 4 or not rings or duplicates:
            raise ValueError('切割层缺少唯一闭合轮廓或毫米单位。')
        outer, *interior = sorted((Polygon(ring) for ring in rings), key=lambda ring: ring.area, reverse=True)
        if not outer.is_valid or any(not ring.is_valid or not outer.contains(ring) for ring in interior):
            raise ValueError('切割轮廓无法可靠复核。')
        removed = set()
        for hole in selected:
            center = Point(hole['x'], hole['y'])
            matches = [i for i, ring in enumerate(interior) if ring.covers(center)]
            if len(matches) != 1 or matches[0] in removed:
                raise ValueError(f"孔 {hole['id']} 无法在本版切割图唯一配准。")
            removed.add(matches[0])
        other_openings = [ring for i, ring in enumerate(interior) if i not in removed]
        paths = [LineString(points_of(entity)) for entity in model
                 if entity.dxf.layer in ('CUT_OPEN', 'MARK', 'PUNCH') and entity.dxftype() != 'POINT']
        points = [Point(entity.dxf.location.x, entity.dxf.location.y) for entity in model
                  if entity.dxf.layer in ('MARK','PUNCH') and entity.dxftype() == 'POINT']
        buffered = {h['id']: Point(h['x'], h['y']).buffer(diameter/2, quad_segs=64) for h in selected}
        for hole in growing:
            hid = hole['id']
            target = buffered[hid]
            if not outer.buffer(.001).covers(target):
                raise ValueError(f'孔 {hid} 的目标孔径超出板坯外轮廓。')
            if any(target.intersects(ring) for ring in other_openings) or any(
                    name != hid and target.intersects(ring) for name, ring in buffered.items()):
                raise ValueError(f'孔 {hid} 的目标孔径与其他切割内轮廓相交。')
            added = target.difference(Point(hole['x'], hole['y']).buffer(hole['diameter']/2+.001, quad_segs=64))
            if any(added.intersects(line) for line in [*paths, *points]):
                raise ValueError(f'孔 {hid} 扩孔范围与已有展开工序相交。')
    except (OSError, ValueError, ezdxf.DXFError, GEOSException) as exc:
        abort(422, f'无法确认本次孔径：{exc}')


def _plan(part, config, detail, path, selection):
    ids, diameter, model, face, source, status = selection
    key = str(part['n'])
    all_holes = _known_holes(detail)
    if any(hid not in all_holes for hid in ids):
        abort(409, '所选孔号已变化或无法唯一定位，请按本版图重新选孔。')
    selected = [all_holes[hid] for hid in ids]
    zones = _bend_zones(detail)
    for hole in selected:
        if _enlarges_into_bend(hole, diameter, zones):
            abort(422, f"孔 {hole['id']} 的目标孔径进入折弯区，请核对底孔尺寸与折弯位置。")
    views = {row['name'] for row in detail.get('views', [])}
    projected = {hid: projection(hole, views) for hid, hole in all_holes.items()}
    if status == 'ready':
        missing = [hid for hid in ids if projected[hid] is None]
        if missing:
            abort(422, f"{'、'.join(missing[:8])} 缺少唯一成形孔心或孔轴，可仅保存孔径。")
        reference = _normal(selected[0])
        if any(math.dist(reference, _normal(hole)) > .005 for hole in selected[1:]):
            abort(422, '所选孔的成形朝向不一致，请按加工面拆分选孔，或仅保存孔径。')
        for hid in ids:
            pick = projected[hid]
            u, v, _ = PROJECTIONS[pick['view']]
            if any(name != hid and _vector(hole.get('world_center')) and
                   math.dist((pick['x'], pick['y']), (hole['world_center'][u], hole['world_center'][v])) <= POSITION_MM
                   for name, hole in all_holes.items()):
                abort(422, f'孔 {hid} 与其他孔在成形投影上重叠，请单独核对，或仅保存孔径。')

    old_edit = config.get('part_edits', {}).get(key, {})
    old_rows = config.get('guided_press', {}).get(key, {})
    edit = deepcopy(old_edit)
    changes = edit.setdefault('hole_diameters', {})
    processes = edit.setdefault('processes', [])
    existing_by_hole = _by_hole(processes)
    press = [op for op in processes if op['kind'] == 'press']
    owned_hardware = {link['hole_id'] for link in part.get('hardware_links', [])}
    decision = config.get('decisions', {}).get(key, {})
    owned_hardware.update(saved['hole'] for saved in decision.get('hardware', {}).values())
    drawing = config.get('drawing_workflow', {}).get(key, {}).get('hole_diameters', {})
    shop = config.get('shop_plans', {}).get(key, {}).get('owned', {})
    checks = config.get('requirements', {}).get(key, [])
    rows, preview = {}, []
    for hole in selected:
        hid = hole['id']
        if hid in owned_hardware:
            abort(409, f'孔 {hid} 已对应 STEP 装配五金，请在本单五金问题中核对型号、供货和压铆面。')
        if (hid in changes and abs(changes[hid]-diameter) > .0001 or
                hid in drawing and abs(drawing[hid]-diameter) > .0001 or
                hid in shop and abs(shop[hid]-diameter) > .0001):
            abort(409, f'孔 {hid} 已有其他孔径编辑或图纸依据，请先核对现有记录。')
        if any(check.get('kind') == 'hole' and hid in (check.get('hole_ids') or []) and
               abs(check['diameter']-diameter) > .001 for check in checks):
            abort(409, f'孔 {hid} 的目标孔径与本单工艺要求冲突。')
        if hid in old_rows and not _same_witness(old_rows[hid]['witness'], hole,
                                                allow_new_world=not old_rows[hid]['operation']):
            abort(409, f'孔 {hid} 与原确认孔位不一致，请先核对并从零件编辑中撤销旧记录。')

        pick = projected[hid]
        existing = existing_by_hole.get(hid, [])
        if _conflicting_pick(press, hole, all_holes) or len(existing) > 1:
            abort(409, f'孔 {hid} 已有多条或无法确定孔号的压铆工序，请先核对。')
        operation = None
        if status != 'ready':
            if existing:
                abort(409, f'孔 {hid} 已有压铆工序，请按现有型号和加工面核对后再修改。')
            if status == 'cut' and old_rows.get(hid, {}).get('operation'):
                abort(409, f'孔 {hid} 有已登记的压铆记录，请先核对该工序。')
        else:
            operation = work.process(dict(kind='press', model=model, face=face, hole_id=hid,
                                          label=f'{model} · {face} · {hid}', **pick))
            if existing and not _matches_operation(existing[0], operation):
                abort(409, f'孔 {hid} 已有不同的压铆工序，请先核对。')
            if not existing:
                processes.append(operation)
        changes[hid] = diameter
        if status != 'cut':
            rows[hid] = dict(diameter=diameter, model=model, face=face, source=source, operation=operation,
                             material=part.get('material'), thickness=part.get('thickness'), witness=_hole_witness(hole))
        preview.append(dict(hole=hid, before=hole['diameter'], after=diameter, formed=pick))
    _validate_cut(path, selected, diameter)
    edit['evidence'] = edit.get('evidence') or source
    normalized = work.part_edit(edit, prior=old_edit, bends=detail.get('bends', []))
    # Retain existing edit and process metadata from other workbench tools.
    return {**edit, **{k: v for k, v in normalized.items() if k != 'processes'}}, rows, preview


def register(app, connect, mutex, one, present, folder, schedule):
    base = '/api/jobs/<job_id>/parts/<int:n>/guided-press'

    def press_allowed(config, n):
        return 'press' in config.get('decisions', {}).get(str(n), {}).get('operations', ['press'])

    def current(db, job_id, n, run):
        job = one(db, 'jobs', job_id)
        if not run or run != job['run'] or job['state'] != 'done':
            abort(409, '请刷新工单并使用本版已完成的展开结果。')
        info = present(db, job, geometry=False)
        if info['stale'] or info['needs_upgrade'] or not info['source_integrity_verified']:
            abort(409, '原件或工艺版本已变化，请重新计算本单。')
        part = next((row for row in info['parts'] if row['n'] == n), None)
        if part is None:
            abort(404, '本单未找到该零件。')
        config = json.loads(job['config'])
        decision = config.get('decisions', {}).get(str(n), {})
        if (part['classification'] != 'make' or decision.get('supply') in ('buy','outsource') or
                config.get('intake_version') and not decision.get('supply') and
                (part.get('supply_candidate') or part.get('kind') == '待判定')):
            abort(409, '请先在本单确认自制和供货方式。')
        if part.get('forming_stock_edited') or part.get('forming_parent', n) != n:
            abort(409, '请在拆缝与折弯中恢复原板，再定位本件底孔。')
        detail = _read_detail(folder(job), n)
        if (not part.get('size') or part.get('state') not in ('auto','draft') or part.get('failure_code') or
                part.get('dxf_validation_problem') or not detail.get('preview')):
            abort(409, '当前件没有通过切割图复核的展开，先处理本件的几何或工艺问题。')
        return job, part, config, detail

    @app.get(base)
    def guided_press_info(job_id, n):
        with mutex, closing(connect()) as db:
            job, part, config, detail = current(db, job_id, n, request.args.get('run'))
            holes = list(_known_holes(detail).values())
            groups = {}
            for hole in holes:
                diameter = hole.get('original_diameter', hole['diameter'])
                groups.setdefault(round(diameter, 3), []).append(hole['id'])
            excluded = len(detail.get('hole_features', [])) - len(holes)
            return jsonify(run=job['run'], size=part['size'], holes=holes,
                           groups=[dict(diameter=d, hole_ids=ids) for d, ids in sorted(groups.items())],
                           outline=detail['preview'], bends=detail.get('bends', []), views=detail.get('views', []),
                           ambiguous_count=excluded, press_allowed=press_allowed(config, n),
                           saved=_saved_rows(part, config, detail))

    @app.post(base+'/preview')
    @app.post(base+'/apply')
    def guided_press_confirmation(job_id, n):
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            abort(400, '请选择本版待处理的底孔。')
        applying = request.path.endswith('/apply')
        if applying and (payload.get('confirmed') is not True or not isinstance(payload.get('token'), str)):
            abort(409, '请先预览并确认本次选孔和工艺依据。')
        with mutex, closing(connect()) as db:
            job, part, config, detail = current(db, job_id, n, payload.get('run'))
            selection = _selection(payload)
            status = selection[-1]
            if status != 'cut' and not press_allowed(config, n):
                abort(409, '本单工序范围尚未包含压铆，请先核对工序决定。')
            edit, rows, preview = _plan(part, config, detail, folder(job)/f'{n}-cut.dxf', selection)
            key = str(n)
            old_edit = config.get('part_edits', {}).get(key, {})
            old_rows = config.get('guided_press', {}).get(key, {})
            token = work.digest([job_id, n, job['run'], edit, rows, preview, status])
            if not applying:
                return jsonify(token=token, holes=preview, status=status)
            if payload['token'] != token:
                abort(409, '选择或工艺参数已变化，请重新预览。')
            records = {**old_rows, **rows}
            if status == 'cut':
                for hid in selection[0]:
                    records.pop(hid, None)
            if records == old_rows and edit == old_edit:
                return jsonify(ok=True, unchanged=True, run=job['run'], status=status)
            config.setdefault('part_edits', {})[key] = edit
            all_records = config.setdefault('guided_press', {})
            if records:
                all_records[key] = records
            else:
                all_records.pop(key, None)
                if not all_records:
                    config.pop('guided_press')
            reuse = folder(job) if work.geometry_inputs(edit) == work.geometry_inputs(old_edit) else None
            run = schedule(db, job, config, reuse=reuse)
            return jsonify(ok=True, run=run, status=status)
