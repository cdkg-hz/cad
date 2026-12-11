"""Versioned production decisions and validated shop-floor inputs."""
from collections import Counter
import hashlib
import json
import math
import os
from pathlib import Path
import re

from flask import abort
from cad_edits import ARC_FIELDS, FLAT_PROCESS_LAYERS, EditError, arc_geometry

VERSION = 2
KINDS = {*FLAT_PROCESS_LAYERS, 'press', 'weld', 'assembly', 'bend', 'hem', 'note'}
VIEWS = {'flat', 'top', 'front', 'right'}
BEND_EXTENTS = ('centerline', 'flange')
SCHEMA = """
CREATE TABLE IF NOT EXISTS part_signoffs(
    fingerprint TEXT PRIMARY KEY, note TEXT NOT NULL, signed TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS part_reviews(
    id INTEGER PRIMARY KEY, job TEXT NOT NULL, run TEXT NOT NULL, part INTEGER NOT NULL,
    fingerprint TEXT NOT NULL, reviewer TEXT NOT NULL, recorded_at TEXT NOT NULL,
    result TEXT NOT NULL, note TEXT NOT NULL, basis TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS reviews_by_part ON part_reviews(fingerprint,id);
CREATE TABLE IF NOT EXISTS production_releases(
    id TEXT PRIMARY KEY, job TEXT NOT NULL, fingerprint TEXT NOT NULL,
    created TEXT NOT NULL, recipe_key TEXT, config TEXT NOT NULL, filename TEXT NOT NULL,
    UNIQUE(job,fingerprint));
CREATE INDEX IF NOT EXISTS releases_recipe ON production_releases(recipe_key,created);
CREATE TABLE IF NOT EXISTS release_checksums(
    release_id TEXT PRIMARY KEY REFERENCES production_releases(id), sha256 TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS release_versions(
    job TEXT NOT NULL, run TEXT NOT NULL, release_id TEXT NOT NULL REFERENCES production_releases(id),
    PRIMARY KEY(job,run,release_id));
CREATE TABLE IF NOT EXISTS artifact_downloads(
    id INTEGER PRIMARY KEY, job TEXT NOT NULL, version TEXT NOT NULL, part INTEGER,
    artifact TEXT NOT NULL, sha256 TEXT NOT NULL, requested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS downloads_by_job ON artifact_downloads(job,id);
CREATE TABLE IF NOT EXISTS shop_guides(shop TEXT PRIMARY KEY, entries TEXT NOT NULL);
"""


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def review_snapshot(parts):
    return [(p['signoff_key'],p.get('note',''),p.get('review_records',[])) for p in parts]


def program_version():
    names = ('geometry.py', 'cad_edits.py', 'assembly_geometry.py', 'production_export.py', 'native_unfold.py', 'native_unfold.FCMacro', 'bend_extents.py', 'dwg_bridge/DrawingBridge.exe', 'dwg_bridge/ACadSharp.dll', 'work_orders.py', 'drawing_checks.py', 'profile_measure.py', 'reference_dxf.py', 'issue_orders.py', 'shared_rules.py', 'app.py',
             '../step-sheetmetal-spike/runtime/profile/data/Mod/SheetMetal/SheetMetalNewUnfolder.py')
    names += ('local_edges.py','intake.py','intake_parts.py','intake_hardware.py','intake_punch.py','intake_bom.py',
              'assembly_groups.py','guided_settings.py','guided_press.py','batch_process.py','batch_geometry.py','bend_parameters.py','operation_suggestions.py',
              'intake_recipes.py','intake_recipes.json','step_units.py','step_reuse.py','release_quality.py',
              'dxf_validation.py','process_templates.py','trial_cut.py','output_profile.py','worker_progress.py','job_lifecycle.py',
              'geometry_checkpoint.py','viewer_review.py','model_view.py','job_quality_report.py',
              'drawing_workflow.py','drawing_features.py','shop_plan.py','shop_plan_export.py','cad_runtime.py',
              'forming_plan.py','forming_parts.py','brake_clearance.py','workbench_auth.py')
    folder = Path(__file__).resolve().parent
    components = [(name, hashlib.sha256((folder / name).read_bytes()).hexdigest())
                  for name in names if (folder / name).is_file()]
    if manifest := os.environ.get('FOLD_DESK_RUNTIME_MANIFEST'):
        components.append(('cad-runtime', hashlib.sha256(Path(manifest).read_bytes()).hexdigest()))
    return digest(components)


def text_field(value, label, limit=180, required=False):
    if not isinstance(value, str) or len(value.strip()) > limit or required and not value.strip():
        abort(400, f'请检查{label}（最多 {limit} 字）。')
    return value.strip()


def quantity(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).isascii() or not str(value).isdigit():
        abort(400, f'{label}须为正整数。')
    result = int(value) if len(str(value)) <= 6 else 0
    if not 1 <= result <= 100000:
        abort(400, f'{label}取值范围为 1 至 100000。')
    return result


def number(value, label, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        abort(400, f'请填写有效的{label}。')
    if not math.isfinite(value) or abs(value) > 1000000 or positive and value <= 0:
        abort(400, f'请检查{label}的范围。')
    return float(value)


def point(value, dim):
    if not isinstance(value, list) or len(value) != dim:
        abort(400, f'每个坐标需要 {dim} 个数值。')
    return [number(n, '坐标') for n in value]


def process(value):
    if not isinstance(value, dict) or value.get('kind') not in KINDS:
        abort(400, '工序类型无效。')
    kind = value['kind']
    view = value.get('view', 'flat')
    if view not in VIEWS or kind in FLAT_PROCESS_LAYERS and view != 'flat':
        abort(400, '请检查工序所用视图。')
    if kind in ('press', 'weld', 'assembly') and view == 'flat':
        abort(400, '请在成形投影视图上定位此工序。')
    result = dict(kind=kind, view=view, label=text_field(value.get('label',''), '工艺要求', 400, True))
    for field in {'press':('model','face','hole_id'),'mark':('face',),'punch':('tool','direction','site_id')}.get(kind,()):
        if value.get(field):
            result[field]=text_field(value[field],'工序参数',100,True)
    geometry = value.get('geometry','line')
    if geometry not in ('line','arc') or geometry=='arc' and kind not in ('mark','punch'):
        abort(400, '仅展开图上的打标与数冲工序可使用圆弧。')
    if geometry=='arc':
        if any(value.get(k) is not None for k in ('x2','y2')):
            abort(400,'圆弧需要圆心、半径和起止角。')
        angles = tuple(number(value.get(k),'圆弧参数') for k in ARC_FIELDS)
        try:
            result.update(zip(ARC_FIELDS,arc_geometry(angles)))
        except EditError as exc:
            abort(400,str(exc))
        result['geometry'] = geometry
        return result
    for x,y in [('x','y'),('x2','y2')]:
        if value.get(x) is not None or value.get(y) is not None:
            result[x], result[y] = point([value.get(x),value.get(y)],2)
    if kind in (*FLAT_PROCESS_LAYERS,'press','weld','assembly') and 'x' not in result:
        abort(400, '此工序需要图上定位点。')
    if kind in FLAT_PROCESS_LAYERS and ('x2' not in result or (result['x'], result['y']) == (result['x2'], result['y2'])):
        abort(400, '工艺线需要两个不同的端点。')
    return result


def part_edit(data, *, prior=None, bends=()):
    if not isinstance(data, dict):
        abort(400, '零件修改格式错误。')
    mode = data.get('classification','make')
    if mode not in ('make', 'buy'):
        abort(400, '请选择自制或外购。')
    edit = dict(classification=mode, part_name=text_field(data.get('part_name',''), '图号或名称', 140),
                evidence=text_field(data.get('evidence',''), '工艺依据', 600),
                per_set=quantity(data.get('per_set',1), '本位置每套用量'))
    if mode == 'buy' and not (edit['evidence'] and edit['part_name']):
        abort(400,'外购件须填写采购型号和依据。')
    ds = data.get('hole_diameters',{})
    if not isinstance(ds,dict) or len(ds)>3000:
        abort(400, '孔位修改数量或格式错误。')
    edit['hole_diameters'] = {text_field(k,'孔编号',180,True):number(v,'孔径',True) for k,v in ds.items()}
    excluded = data.get('excluded_inner_contours',[])
    if (not isinstance(excluded,list) or len(excluded)>3000 or
            any(not isinstance(key,str) or not re.fullmatch(r'C[0-9a-f]{64}',key) for key in excluded) or
            len(set(excluded))!=len(excluded)):
        abort(400,'请选择不同的当前切割内轮廓。')
    if excluded:
        if not edit['evidence']:
            abort(400,'排除切割内轮廓须填写工艺依据。')
        edit['excluded_inner_contours'] = sorted(excluded)
    saved_extents = (prior or {}).get('bend_extents', {})
    extents = data.get('bend_extents', saved_extents if mode == 'make' else {})
    if (not isinstance(extents,dict) or len(extents)>3000 or
            any(not isinstance(key,str) or not re.fullmatch(r'[0-9a-f]{64}',key) or
                choice not in BEND_EXTENTS for key,choice in extents.items())):
        abort(400,'折位端点选择无效。')
    if extents:
        if not edit['evidence']:
            abort(400,'选择折位端点须填写本单工艺依据。')
        available = Counter(b['extent_key'] for b in bends if b.get('extent_key') and
                            set(b.get('extent_choices',{})) == set(BEND_EXTENTS))
        if any(saved_extents.get(key) != choice and available[key] != 1 for key,choice in extents.items()):
            abort(400,'所选折位已变化或无法唯一定位，请核对当前展开图。')
        edit['bend_extents'] = extents
    processes = data.get('processes',[])
    if not isinstance(processes,list) or len(processes)>1000:
        abort(400, '工序清单格式错误。')
    edit['processes'] = [process(v) for v in processes]
    rings = data.get('contours',[])
    if not isinstance(rings,list) or len(rings)>1000:
        abort(400,'板坯轮廓格式错误。')
    if rings:
        if extents:
            abort(400,'改用人工板坯前请先将折位端点恢复为自动。')
        if not edit['evidence']:
            abort(400,'人工板坯须注明尺寸或工艺来源。')
        if any(not isinstance(ring,list) or len(ring)<3 for ring in rings) or sum(map(len,rings))>40000:
            abort(400,'每个轮廓至少需要三个顶点，总数最多四万个。')
        edit['contours'] = [[point(p,2) for p in ring] for ring in rings]
        edit['thickness'] = number(data.get('thickness'), '板厚',True)
        basis = data.get('basis')
        if not isinstance(basis,dict):
            abort(400,'请选择板坯的参考平面和坐标基准。')
        edit['basis'] = {k:point(basis.get(k),3) for k in ('origin','x_axis','y_axis')}
    native = data.get('native_unfold')
    if native:
        if not isinstance(native,dict) or rings or mode!='make' or not edit['evidence']:
            abort(400,'使用 FreeCAD 需要工艺依据，手绘板坯请关闭自动展开。')
        face = native.get('face',0)
        if type(face) is not int or face<0 or face>200000:
            abort(400,'固定面序号无效。')
        settings = dict(face=face,expected_bends=quantity(native.get('expected_bends'),'预期折弯道数'),
                        thickness=number(native.get('thickness'),'工艺板厚',True))
        if native.get('k') is not None:
            k = number(native['k'],'ANSI K 因子')
            if not 0<=k<=1:
                abort(400,'ANSI K 因子须在 0 到 1 之间。')
            settings['k'] = k
        edit['native_unfold'] = settings
    if mode == 'buy' and (rings or ds or processes or excluded or extents):
        abort(400,'外购件只需登记采购信息。')
    if (prior or {}).get('local_edges') and data.get('clear_local_edges') is not True:
        if mode!='make' or native or rings:
            abort(400,'更换板坯或分类前请先撤销局部修边。')
        edit['local_edges'] = prior['local_edges']
    return edit


def guides(data):
    if not isinstance(data,list) or len(data)>500:
        abort(400,'工艺参数表格式错误。')
    result = []
    for row in data:
        if not isinstance(row,dict):
            abort(400,'工艺参数行无效。')
        entry={k:text_field(row.get(k,''),k,400,k in ('name','value','source')) for k in
               ('name','material','condition','value','source')}
        entry['kind']=row.get('kind','general')
        if entry['kind'] not in ('general','press_hole','punch','hem','mark','tolerance'):
            abort(400,'请选择有效的工艺参数类别。')
        if entry['kind']=='press_hole':
            try:
                diameter=float(entry['value'])
            except ValueError:
                abort(400,'压铆底孔请填写以 mm 计的孔径数值。')
            entry['diameter']=number(diameter,'安装底孔孔径',True)
            if row.get('auto_match') is True:
                if not entry['material']:
                    abort(400,'自动匹配压铆规格须指定材料。')
                entry.update(auto_match=True,thickness=number(row.get('thickness'),'适用板厚 mm',True),
                             face=text_field(row.get('face',''),'压入面',60,True))
        if entry['kind']=='punch' and row.get('tool_shape'):
            shape=row['tool_shape']
            if shape not in ('line','rectangle'):
                abort(400,'请选择模具工序线形。')
            entry.update(tool_shape=shape,length=number(row.get('length'),'模具线长 mm',True))
            if shape=='rectangle':
                entry['width']=number(row.get('width'),'模具线宽 mm',True)
        if row.get('account'):
            entry['account']=text_field(row['account'],'适用客户',100)
        result.append(entry)
    return result


def recipe_key(job, config, version):
    if job['demo']:
        return None
    key=[job['digest'],config['revision'],config['material'],version]
    if config.get('process_template'):
        key.append(config['process_template'])
    if config.get('output_profile'):
        key.append(config['output_profile'])
    if config.get('intake_version'):
        key.extend([config['intake_version'],config.get('account','')])
    return digest(key)


def signed_part_key(job, config, part, version):
    n = str(part['n'])
    key=[version,config.get('signoff_scope',job['id']),job['digest'],job['revision'],
                   n,part['material'],config.get('part_edits',{}).get(n,{}),
                   config.get('requirements',{}).get(n,[]),part.get('geometry_signature'),part.get('source_n')]
    key.append(config.get('acceptance',{}).get(n))
    key.append(config.get('process_template'))
    key.append(config.get('output_profile'))
    if n in config.get('drawing_workflow',{}):
        key.append(config['drawing_workflow'][n])
    if config.get('guided_press',{}).get(n):
        key.append(config['guided_press'][n])
    if config.get('batch_processes',{}).get(n):
        key.append(config['batch_processes'][n])
    if part.get('shop_edition'):
        key.append([part['shop_edition'],(part.get('shop_physical') or {}).get('id')])
    if part.get('forming_edition'):
        key.append(part['forming_edition'])
    if part.get('classification') == 'make':
        proof = part.get('dxf_validation') or {}
        key.extend([proof.get('source_dxf_sha256'), proof.get('sha256')])
    if config.get('intake_version'):
        key.append(config.get('decisions',{}).get(n,{}))
    return digest(key)


def reference_decisions(decisions, refs):
    if not isinstance(decisions,dict) or set(decisions)-{r['id'] for r in refs}:
        abort(400,'附属项已发生变化，请重新核对。')
    out={}
    for key,row in decisions.items():
        if not isinstance(row,dict) or row.get('disposition') not in ('reference','buy'):
            abort(400,'请选择参考几何或外购件。')
        out[key] = dict(disposition=row['disposition'], reference_name=text_field(
            row.get('reference_name',''),'采购型号',160,row['disposition']=='buy'),
            evidence=text_field(row.get('evidence',''),'附属项依据',500,True))
    return out


def geometry_inputs(edit):
    values = {k:edit[k] for k in ('contours','thickness','basis','native_unfold','hole_diameters','excluded_inner_contours','bend_extents','local_edges') if edit.get(k)}
    if edit.get('contours'):
        values['evidence'] = edit.get('evidence')
    values['lines'] = [p for p in edit.get('processes',[]) if p['kind'] in FLAT_PROCESS_LAYERS]
    return values


def decorate(part, edit):
    part['part_name'] = part.get('forming_name') or edit.get('part_name') or part.get('part_name') or f"零件 {part['n']:03}"
    part['per_set'] = part.get('forming_per_set',edit.get('per_set',1))
    part['classification'] = edit.get('classification','make')
    part['processes'] = part.get('forming_processes',edit.get('processes',[]))
    part['evidence'] = edit.get('evidence','')
    part['edit'] = edit
