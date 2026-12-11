"""Immutable shop catalog records and effective revisions of bend templates."""
from contextlib import closing
from datetime import date
import json
import math
import re
import sqlite3

from flask import abort, jsonify, request
from bend_parameters import ANGLE_TOLERANCE, DIMENSION_TOLERANCE, deduction_allowance, matching_bend_rule, ordinary_angle


CATALOGS = ('materials', 'machines', 'tooling')
REFERENCES = {'material': 'materials', 'machine': 'machines', 'tooling': 'tooling'}
KEY = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}')
SCHEMA = '''
CREATE TABLE IF NOT EXISTS process_catalog (
    kind TEXT NOT NULL, id TEXT NOT NULL, record TEXT NOT NULL,
    PRIMARY KEY (kind, id));
CREATE TABLE IF NOT EXISTS process_templates (
    id TEXT NOT NULL, revision INTEGER NOT NULL, effective_from TEXT NOT NULL, record TEXT NOT NULL,
    PRIMARY KEY (id, revision));
'''


def _text(value, label, limit=160, required=True):
    if not isinstance(value, str) or len(value.strip()) > limit or required and not value.strip():
        abort(400, f'请填写有效的{label}。')
    return value.strip()


def _id(value, label):
    if not isinstance(value, str) or not KEY.fullmatch(value):
        abort(400, f'{label}请使用不超过 64 个字符的字母、数字、点、下划线或连字符。')
    return value


def _number(value, label, *, minimum=0, maximum=1_000_000, inclusive=False):
    if (type(value) not in (int, float) or not minimum <= value <= maximum or
            not inclusive and value == minimum):
        abort(400, f'{label}超出有效范围。')
    return float(value)


def _json_object():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        abort(400, '工业目录和工艺模板须使用 JSON 对象。')
    return payload


def _catalog_record(kind, payload):
    record = dict(id=_id(payload.get('id'), '目录编号'), name=_text(payload.get('name'), '规格名称'),
                  source=_text(payload.get('source'), '规格来源', 400),
                  min_thickness_mm=_number(payload.get('min_thickness_mm'), '最小板厚'),
                  max_thickness_mm=_number(payload.get('max_thickness_mm'), '最大板厚'))
    if record['min_thickness_mm'] > record['max_thickness_mm']:
        abort(400, '最小板厚不能大于最大板厚。')
    if kind == 'materials':
        record['grade'] = _text(payload.get('grade'), '材料牌号', 100)
        # Older clients may omit the category. Keep those records and snapshots comparable as stored.
        if 'category' in payload:
            record['category'] = _text(payload['category'], '材料类别', 100)
    else:
        record['max_bend_length_mm'] = _number(payload.get('max_bend_length_mm'), '额定折弯长度')
    return record


def _effective_date(value):
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        abort(400, '生效日期须为 YYYY-MM-DD。')
    if parsed.isoformat() != value:
        abort(400, '生效日期须为 YYYY-MM-DD。')
    return value


def _thickness_supported(entry, thickness, tolerance=0):
    return entry['min_thickness_mm'] - tolerance <= thickness <= entry['max_thickness_mm'] + tolerance


def _template_record(db, payload):
    revision = payload.get('revision')
    if type(revision) is not int or not 1 <= revision <= 1_000_000:
        abort(400, '工艺模板版本号须为正整数。')
    record = dict(id=_id(payload.get('id'), '模板编号'), name=_text(payload.get('name'), '模板名称'),
                  revision=revision, effective_from=_effective_date(payload.get('effective_from')),
                  source=_text(payload.get('source'), '工艺发布依据', 400),
                  account=_text(payload.get('account', ''), '适用客户', 100, required=False))
    for field, kind in REFERENCES.items():
        identifier = _id(payload.get(field + '_id'), '目录编号')
        row = db.execute('SELECT record FROM process_catalog WHERE kind=? AND id=?', (kind, identifier)).fetchone()
        if row is None:
            abort(400, f'模板引用的目录记录不存在（{identifier}）。')
        record[field + '_id'] = identifier
        record[field] = json.loads(row['record'])

    entries = payload.get('rules')
    if not isinstance(entries, list) or not 1 <= len(entries) <= 500:
        abort(400, '模板须提供 1 到 500 条有依据的折弯取值。')
    rules = []
    for entry in entries:
        if not isinstance(entry, dict):
            abort(400, '模板折弯取值须为记录。')
        t = _number(entry.get('thickness_mm'), '板厚')
        r = _number(entry.get('radius_mm'), '内半径', inclusive=True)
        a = _number(entry.get('angle_deg'), '折弯角度', maximum=180)
        d = _number(entry.get('deduction_mm'), '折弯扣除')
        if not all(_thickness_supported(record[field], t) for field in REFERENCES):
            abort(400, '模板取值的板厚超出材料、设备或模具适用范围。')
        if deduction_allowance(r, t, a, d) is None:
            abort(400, '工艺模板须填写普通折弯转角和能产生正展开长度的扣除值。')
        # The FreeCAD table lookup accepts up to .005 mm in thickness and radius.
        if any(abs(t-row['thickness_mm']) < .01 and abs(r-row['radius_mm']) < .01 and
               abs(a-row['angle_deg']) <= 2*ANGLE_TOLERANCE for row in rules):
            abort(400, '模板内的板厚、半径和角度适用范围重叠。')
        rules.append(dict(thickness_mm=t, radius_mm=r, angle_deg=a, deduction_mm=d))
    record['rules'] = rules
    return record


def _effective(db, identifier, today):
    row = db.execute('''SELECT record FROM process_templates
                        WHERE id=? AND effective_from<=? ORDER BY revision DESC LIMIT 1''',
                     (identifier, today.isoformat())).fetchone()
    return json.loads(row['record']) if row else None


def freeze(db, config, selection, *, today=None):
    """Pin an explicit template selection to its effective immutable revision."""
    if selection is None or selection == '':
        config.pop('process_template', None)
        return None
    identifier = _id(selection, '模板编号')
    snapshot = _effective(db, identifier, today or date.today())
    if snapshot is None:
        abort(409, '所选工艺模板当前没有有效版本。')
    if snapshot['account'] and snapshot['account'] != config.get('account', ''):
        abort(409, '当前工单客户与所选工艺模板的适用范围不符。')
    config['process_template'] = snapshot
    return snapshot


def stale(db, config, *, today=None):
    snapshot = config.get('process_template')
    return bool(snapshot and snapshot != _effective(db, snapshot['id'], today or date.today()))


def bend_rules(snapshot, material):
    """Adapt verified ordinary bend rows from the selected revision."""
    if snapshot['material']['grade'] != material:
        return []
    return [dict(material=material, thickness=row['thickness_mm'], radius=row['radius_mm'],
                 angle=row['angle_deg'],
                 deduction=row['deduction_mm'], source=snapshot['source'], approved=True, flat=False,
                 single_bend=False)
            for row in snapshot['rules'] if ordinary_angle(row['angle_deg'])]


def _bend_length(bend):
    points = bend.get('points') or []
    if len(points) < 2:
        return None
    start, end = points[0], points[-1]
    length = math.dist(start, end)
    if not math.isfinite(length) or length <= 0:
        return None
    axis = [(b-a)/length for a, b in zip(start, end)]
    contact = [p for side in bend.get('contact_sides', []) for line in side for p in line]
    projection = [sum(a*b for a, b in zip(axis, point)) for point in [*points, *contact]]
    return max(projection) - min(projection) if all(math.isfinite(p) for p in projection) else None


def part_issues(config, part):
    """Check observed material and bends against the exact frozen template."""
    snapshot = config.get('process_template')
    if snapshot is None or part.get('classification') == 'buy':
        return []
    material = snapshot['material']
    grade = part.get('material')
    thickness = part.get('thickness')
    issues = []
    if grade != material['grade']:
        issues.append(dict(code='template_material', message='零件材料牌号不在所选模板范围内。',
                           expected=material['grade'], actual=grade))
    bends = part.get('bends') or []
    ratings = list(REFERENCES) if bends else ['material']
    numeric_thickness = (not isinstance(thickness, bool) and isinstance(thickness, (int, float)) and
                         math.isfinite(thickness))
    if not numeric_thickness or not all(_thickness_supported(snapshot[field], thickness, DIMENSION_TOLERANCE)
                                        for field in ratings):
        issues.append(dict(code='template_thickness', message='零件板厚未落在所选材料、设备或模具适用范围内。',
                           expected={field: [snapshot[field]['min_thickness_mm'], snapshot[field]['max_thickness_mm']]
                                     for field in ratings}, actual=thickness))
    edit = config.get('part_edits', {}).get(str(part['n']), {})
    if (edit.get('native_unfold') or {}).get('k') is not None:
        issues.append(dict(code='template_override', message='此件使用了模板以外的 ANSI K 值，需按所选模板重新计算。'))
    if not numeric_thickness:
        return issues

    limit = min(snapshot[field]['max_bend_length_mm'] for field in ('machine', 'tooling'))
    rules = bend_rules(snapshot, grade)
    for index, bend in enumerate(bends, 1):
        angle, radius = bend.get('angle'), bend.get('radius')
        rule = (matching_bend_rule(rules, radius, thickness, angle)
                if type(angle) in (float, int) and type(radius) in (float, int) and ordinary_angle(angle) else None)
        allowance = deduction_allowance(radius, thickness, angle, rule['deduction']) if rule else None
        if allowance is None:
            issues.append(dict(code='template_bend', message=f'第 {index} 道折弯缺少有效的板厚、内半径与角度取值。',
                               bend=index, actual=dict(thickness_mm=thickness, radius_mm=radius, angle_deg=angle)))
        else:
            deduction = bend.get('deduction_mm')
            half_allowance = bend.get('half_allowance')
            used_allowance = bend.get('allowance_mm') if half_allowance is None else 2*half_allowance
            if ((deduction != rule['deduction'] and (deduction is not None or used_allowance is None)) or
                    (used_allowance is not None and abs(used_allowance-allowance) > DIMENSION_TOLERANCE)):
                issues.append(dict(code='template_compensation', message=f'第 {index} 道折弯补偿与冻结模板不符。',
                                   bend=index, expected=rule['deduction'], actual=deduction))
        length = _bend_length(bend)
        if length is None or length > limit + DIMENSION_TOLERANCE:
            issues.append(dict(code='template_length', message=f'第 {index} 道折弯长度未通过设备和模具额定范围检查。',
                               bend=index, expected=limit, actual=length))
    return issues


def register(app, connect, mutex):
    with mutex, closing(connect()) as db:
        db.executescript(SCHEMA)

    @app.get('/api/process-catalog')
    def process_catalog():
        with closing(connect()) as db:
            catalog = {kind: [] for kind in CATALOGS}
            for row in db.execute('SELECT kind,record FROM process_catalog ORDER BY id'):
                catalog[row['kind']].append(json.loads(row['record']))
        return jsonify(catalog)

    @app.post('/api/process-catalog/<kind>')
    def create_process_catalog_record(kind):
        if kind not in CATALOGS:
            abort(404, '没有这种工艺目录。')
        record = _catalog_record(kind, _json_object())
        with mutex, closing(connect()) as db, db:
            try:
                db.execute('INSERT INTO process_catalog VALUES (?,?,?)',
                           (kind, record['id'], json.dumps(record, ensure_ascii=False)))
            except sqlite3.IntegrityError:
                abort(409, '目录编号已使用，请为新规格使用新的记录编号。')
        return jsonify(record), 201

    @app.get('/api/process-templates')
    def list_process_templates():
        today = date.today().isoformat()
        with closing(connect()) as db:
            entries = []
            active_ids = set()
            for row in db.execute('SELECT record FROM process_templates ORDER BY id, revision DESC'):
                entry = json.loads(row['record'])
                active = entry['effective_from'] <= today and entry['id'] not in active_ids
                if active:
                    active_ids.add(entry['id'])
                entries.append(dict(entry, active=active))
        return jsonify(templates=entries)

    @app.post('/api/process-templates')
    def create_process_template():
        with mutex, closing(connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            record = _template_record(db, _json_object())
            latest = db.execute('SELECT MAX(revision) FROM process_templates WHERE id=?', (record['id'],)).fetchone()[0]
            if latest is not None and record['revision'] <= latest:
                abort(409, '模板版本已存在或早于最新版本，请新建较高版本。')
            db.execute('INSERT INTO process_templates VALUES (?,?,?,?)',
                       (record['id'], record['revision'], record['effective_from'], json.dumps(record, ensure_ascii=False)))
        return jsonify(record), 201
