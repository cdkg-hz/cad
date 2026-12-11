"""Evaluate archived shop processes against the current order's actual unfold.

Each recipe records a STEP checksum, the occurrence and flat coordinate frame,
original feature witnesses and named drawing evidence. Application updates the
existing edit and drawing-check payloads. A source checksum alone grants no
authority to apply an edit or reuse an approval.
"""
from copy import deepcopy
from functools import lru_cache
from hashlib import file_digest, sha256
import json
from math import dist, isfinite
from pathlib import Path
from unicodedata import normalize

from cad_runtime import EVIDENCE_ROOT as ARCHIVE_ROOT
from drawing_checks import READBACK_MM, line_key


# These tolerances reconcile the archived and current drawing readbacks in mm.
FEATURE_MM = .003
ENVELOPE_MM = .005
LINE_FIELDS = ('x', 'y', 'x2', 'y2')
@lru_cache(maxsize=1)
def _archive():
    try:
        rows = json.loads(Path(__file__).with_suffix('.json').read_text(encoding='utf8'))
    except FileNotFoundError:
        return {}
    return {digest: tuple(row for row in rows if row['digest'] == digest)
            for digest in {row['digest'] for row in rows}}


def recipes_for(digest):
    """Return only recipes with the exact SHA-256 of the supplied STEP."""
    return deepcopy(_archive().get(digest, ()))


def version(recipe):
    data = json.dumps(recipe, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return sha256(data.encode('utf8')).hexdigest()


def catalog():
    return [dict(id=r['id'], version=version(r), part=r['part'], digest=r['digest'],
                 label=r['label'], source=r['source'], source_documents=r['source_documents'],
                 stock_callouts=r.get('stock_callouts', []))
            for group in _archive().values() for r in group]


def select_bindings(rows):
    if not isinstance(rows, list):
        raise ValueError('请选择适用于本次拆图的归档工艺。')
    available = {r['id']: r for r in catalog()}
    selected = {}
    for row in rows:
        item = available.get(row.get('id')) if isinstance(row, dict) and isinstance(row.get('id'), str) else None
        if not item or item['id'] in selected or row.get('version') != item['version']:
            raise ValueError('图纸配准版次已变化或选择重复，请核对当前依据后保存。')
        problem = _source_problem(item['source_documents'])
        if problem:
            raise ValueError(problem)
        selected[item['id']] = item
    return list(selected.values())


def bound_problem(binding, recipe):
    if not recipe or version(recipe) != binding['version']:
        return '当前归档配准与规则所选版次不同，请核对本单依据，再保存适用版本。'
    return _source_problem(recipe['source_documents'])


def prepare_stock(config, digest):
    """Use drawing notes only on their pinned STEP occurrences and drawing edition."""
    notes = {}
    recipes = {r['id']: r for r in recipes_for(digest)}
    for binding in config.get('recipe_bindings', []):
        if binding['digest'] != digest or bound_problem(binding, recipes.get(binding['id'])):
            continue
        for callout in binding['stock_callouts']:
            for key in callout['occurrences']:
                notes.setdefault(key, set()).add((callout['material'], callout['part_name'], callout['handle']))
    config['drawing_stock'] = {key: dict(zip(('material','part_name','handle'), next(iter(values))))
                               for key,values in notes.items() if len(values) == 1}


@lru_cache(maxsize=32)
def _document_digest(path, signature):
    with path.open('rb') as stream:
        value = file_digest(stream, 'sha256').hexdigest()
    if _file_signature(path) != signature:
        raise OSError('archive document changed while reading')
    return value


def _file_signature(path):
    stat = path.stat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _source_problem(documents):
    for document in documents:
        path = ARCHIVE_ROOT / document['file']
        try:
            current = _document_digest(path, _file_signature(path))
        except FileNotFoundError:
            return f'当前工作区缺少归档依据《{path.name}》，恢复对应版文件后再匹配本件工艺。'
        except OSError:
            return f'目前无法核验归档依据《{path.name}》，请重读归档文件后再用。'
        if current != document['sha256']:
            return f'《{path.name}》内容与配准时归档版本不同，请核对版次并重新配准。'
    return ''


def replay_source_problems(digest, config):
    """Return evidence problems for a new order copying applied release rules."""
    archived = {recipe['id']: recipe for recipe in recipes_for(digest)}
    problems = []
    for n, decision in config.get('decisions', {}).items():
        for key, answer in decision.get('recipes', {}).items():
            if answer.get('choice') != 'apply':
                continue
            recipe = archived.get(key)
            if recipe is None or str(recipe['part']) != n:
                problems.append(f'原工单零件 {n} 的已用工艺未找到同源、同位置的归档规则。')
            elif answer.get('binding_version') and answer['binding_version'] != version(recipe):
                problems.append(f'原工单零件 {n} 的配准版次已变更，请重新核对图纸依据。')
            else:
                reason = _source_problem(recipe['source_documents'])
                if reason:
                    problems.append(reason)
    return list(dict.fromkeys(problems))


def _matched_holes(features, witnesses):
    selected = {}
    for x, y, diameter in witnesses:
        nearby = [f for f in features if dist((f['x'], f['y']), (x, y)) <= FEATURE_MM]
        if len(nearby) != 1:
            return None
        f = nearby[0]
        if f['id'] in selected or abs(f.get('original_diameter', f['diameter']) - diameter) > FEATURE_MM:
            return None
        selected[f['id']] = f['diameter']
    return selected or None


def match_hardware_holes(features, *, hardware, spec, witnesses):
    """Match an order's named fitting and source-backed base-hole specification.

    ``witnesses`` are the confirmed fitting centers and original diameters in
    the current flat frame. The caller supplies the selected spec for that order
    and verifies that the witnesses belong to those fittings in the model.
    """
    def model(value):
        return normalize('NFKC', value).strip().casefold() if isinstance(value, str) else ''

    name = model(hardware)
    diameter = spec.get('diameter')
    source = spec.get('source')
    if (not name or not any(char.isdigit() for char in name) or name != model(spec.get('model')) or
            not isinstance(source, str) or not source.strip() or type(diameter) not in (float, int) or
            not isfinite(diameter) or not .2 <= diameter <= 10000):
        return None
    selected = _matched_holes(features, witnesses)
    return {key: diameter for key in selected} if selected else None


def _geometry_matches(recipe, part, prior):
    expected = recipe['geometry']
    if (part.get('n') != recipe['part'] or part.get('state') not in ('draft', 'auto') or
            any(part.get(key) != expected[key] for key in ('assembly_path', 'instance', 'sub_solid')) or
            abs(part.get('thickness', 0) - expected['thickness']) > READBACK_MM or
            len(part.get('bends', ())) != expected['bend_count']):
        return False
    for key in ('size', 'drawing_origin'):
        current = part.get(key, ())
        if len(current) != 2 or dist(current, expected[key]) > ENVELOPE_MM:
            return False
    if 'cut_ring_sha256' in expected:
        rings = [row['id'] for row in part.get('inner_cut_contours', ())]
        current_sha = sha256('\n'.join(sorted(rings)).encode('ascii')).hexdigest()
        if current_sha != expected['cut_ring_sha256'] or part.get('fixed_face') != expected['fixed_face']:
            return False
    counts = {expected['holes']}
    if recipe.get('excluded_inner_contours') and prior.get('excluded_inner_contours'):
        counts.add(recipe['retained_cut_count'])
    return part.get('holes') in counts


def _same_segments(current, target):
    if len(current) != len(target):
        return False
    actual = sorted(line_key(line) for line in current)
    expected = sorted(line_key(line) for line in target)
    return all(max(abs(a - b) for a, b in zip(x, y)) <= READBACK_MM for x, y in zip(actual, expected))


def _lines(processes, kind):
    return [p for p in processes if p['kind'] == kind]


def _match_processes(processes, segments):
    if any(p.get('geometry', 'line') != 'line' or any(k not in p for k in LINE_FIELDS) for p in processes):
        return False
    return _same_segments([[p[k] for k in LINE_FIELDS] for p in processes], segments)


def _merge_requirements(existing, proposed):
    rows = list(existing)
    for req in proposed:
        found = False
        for current in existing:
            kind = req['kind']
            if kind != current['kind']:
                continue
            if kind == 'hole':
                current_ids, new_ids = set(current.get('hole_ids', [])), set(req['hole_ids'])
                diameter_difference = abs(current['diameter'] - req['diameter'])
                if not (current_ids & new_ids or not current_ids and diameter_difference <= 2 * READBACK_MM):
                    continue
                if diameter_difference > READBACK_MM or current_ids != new_ids:
                    return None
            elif kind in ('mark', 'punch'):
                if current.get('arcs') or not _same_segments(current.get('segments', []), req['segments']):
                    return None
            elif current['label'] != req['label']:
                continue
            found = True
        if not found:
            rows.append(req)
    return rows


def evaluate_recipe(recipe, part, config, *, answer=None, approved_basis=False):
    """Return one recipe outcome and a merged payload when ready to apply."""
    n = str(recipe['part'])
    prior = config.get('part_edits', {}).get(n, {})
    existing = config.get('requirements', {}).get(n, [])
    result = {k: recipe[k] for k in ('id', 'part', 'label', 'source', 'evidence_files', 'source_documents')}

    def outcome(state, reason):
        return dict(result, state=state, reason=reason)

    lines = recipe.get('lines')
    excluded = recipe.get('excluded_inner_contours', [])
    result['targets'] = [dict(kind='hole', label=g['label'], diameter=g['diameter'], count=len(g['witnesses']))
                         for g in recipe['holes']]
    if lines:
        result['targets'].append(dict(kind=lines['kind'], label=lines['label'], count=len(lines['segments'])))
    if excluded:
        result['targets'].append(dict(kind='excluded_inner_contours', label='由切割层移出的已配准冲桥内圈', count=len(excluded)))
    result['coverage'] = [f"{g['label']}，{len(g['witnesses'])} 个，Ø{g['diameter']:g} mm" for g in recipe['holes']]
    if lines:
        result['coverage'].append(f"{lines['label']}，{len(lines['segments'])} 条逐端点匹配")
    if excluded:
        result['coverage'].append(f"排除 {len(excluded)} 个冲桥内圈，保留 {recipe['retained_cut_count']} 个切割内轮廓和 {recipe['geometry']['bend_count']} 道折弯")
    result['dependencies'] = ['本单有效图纸及工艺依据', recipe['manual']]
    problem = _source_problem(recipe['source_documents'])
    if problem:
        return dict(outcome('unmatched', problem), blocked_by_source=True)
    if prior.get('classification') == 'buy' or prior.get('contours'):
        return outcome('conflict', '本单已选外购或手绘板坯，请核实该决定和本件工艺依据。')
    native = recipe.get('native_unfold')
    if native and prior.get('native_unfold') != native:
        return outcome('unmatched', '先按本单依据核实板材及原生展开设置，归档验证为 SGLC、Face30、1 mm、8 道。不同补偿须重新配准数冲与割孔。')
    material = recipe['geometry'].get('material')
    if material and part.get('material') != material:
        return outcome('unmatched', f'本件归档材料为 {material}，请按本单图纸核对当前材料。')
    if not _geometry_matches(recipe, part, prior):
        return outcome('unmatched', '当前未取得与归档工件一致的展开和坐标基准，请核对材料、适用折弯规则和本件图纸。')

    matched, changes = {}, {}
    checks = []
    for group in recipe['holes']:
        actual = _matched_holes(part.get('hole_features', ()), group['witnesses'])
        if not actual or changes.keys() & actual.keys():
            return outcome('unmatched', '当前孔中心与原孔径未能唯一匹配全部指定位置，请按本图核对孔组。')
        matched.update(actual)
        changes.update(dict.fromkeys(actual, group['diameter']))
        checks.append(dict(kind='hole', label=group['label'], diameter=group['diameter'],
                           count=len(actual), hole_ids=sorted(actual)))
    result['hole_ids'] = sorted(matched)
    old_diameters = prior.get('hole_diameters', {})
    if any(abs(old_diameters[key] - changes[key]) > READBACK_MM for key in old_diameters.keys() & changes.keys()):
        return outcome('conflict', '已登记的孔径与归档图纸不同，请核实本单指定孔。')
    old_exclusions = prior.get('excluded_inner_contours', [])
    if excluded and old_exclusions and set(old_exclusions) != set(excluded):
        return outcome('conflict', '本单切割内圈选择与已配准冲桥范围不同，请核对当前选择。')

    processes = prior.get('processes', [])
    process_readback = True
    recorded_processes = True
    if lines:
        kind, segments = lines['kind'], lines['segments']
        old_processes = _lines(processes, kind)
        recorded_processes = bool(old_processes)
        if old_processes and not _match_processes(old_processes, segments):
            return outcome('conflict', '本单已登记不同的同层工序线，请核对端点、方向和工艺依据。')
        if not old_processes:
            processes = [*processes, *(dict(kind=kind, view='flat', label=f"{lines['label']} · DWG {handle}",
                                           **dict(zip(LINE_FIELDS, segment)))
                                       for segment, handle in zip(segments, lines['handles']))]
        checks.append(dict(kind=kind, label=lines['label'], count=len(segments), segments=segments))
        process_readback = _match_processes(_lines(part.get('processes', []), kind), segments)
    checks.append(dict(kind='manual', label=recipe['manual']))
    if _merge_requirements(existing, checks) is None:
        return outcome('conflict', '现有核对要求与归档工艺覆盖同一孔组或工序层，请先核实。')

    answer_source = (answer or {}).get('source', '')
    # A hand-authored decision can satisfy the same geometry on the very same drawing.
    # Keep the archived manual installation check for part sign-off.
    authored = config.get('drawing_workflow',{}).get(n)
    if authored and not approved_basis and not answer and not excluded:
        evidence = {d['sha256'] for d in recipe['source_documents']}
        user_holes = authored['hole_diameters']
        same_holes = all(key in user_holes and abs(user_holes[key]-d)<=READBACK_MM and
                         abs(matched[key]-d)<=READBACK_MM for key,d in changes.items())
        same_lines = not lines or _match_processes(_lines(authored['processes'],lines['kind']),lines['segments'])
        if evidence=={authored['sha256']} and same_holes and same_lines and process_readback and recorded_processes:
            return dict(outcome('applied','本单已按同一原图选定工艺，指定特征和加工层已回读。'),
                        manual_review=dict(kind='manual', label=recipe['manual'], source=recipe['source']))
    confirmed = ((answer or {}).get('choice') == 'apply' and isinstance(answer_source, str) and answer_source.strip())
    if not confirmed and not approved_basis:
        return outcome('needs_confirmation', '已匹配归档工件和特征，请确认本单有效图纸及工艺依据。')
    basis = answer_source.strip() if confirmed else '已核准工单归档'
    source = f"{recipe['source']}。本单依据：{basis}"
    check_source = source if len(source) <= 400 else f"{recipe['source']}。订单依据见本件工艺记录。"
    rows = _merge_requirements(existing, [dict(check, source=check_source) for check in checks])
    recorded_edit = all(abs(old_diameters.get(key, 0) - diameter) <= READBACK_MM for key, diameter in changes.items())
    hole_readback = all(abs(matched[key] - diameter) <= READBACK_MM for key, diameter in changes.items())
    contours_readback = not excluded or bool(old_exclusions) and part['holes'] == recipe['retained_cut_count']
    if (rows == existing and recorded_edit and recorded_processes and hole_readback and process_readback and contours_readback):
        return outcome('applied', '指定孔、工序线和切割内轮廓已按当前展开回读核对。')

    edit = dict(prior, classification='make', part_name=prior.get('part_name', part.get('part_name', '')),
                per_set=prior.get('per_set', 1), processes=processes, hole_diameters={**old_diameters, **changes})
    evidence = prior.get('evidence', '')
    if source not in evidence:
        combined = f'{evidence}；{source}' if evidence else source
        if len(combined) > 600:
            return outcome('conflict', '现有工艺依据与本次依据合计超过工单字段长度，请核对后合并。')
        edit['evidence'] = combined
    if excluded:
        edit['excluded_inner_contours'] = excluded
    return dict(outcome('ready', '本单依据与当前展开已匹配，可生成工艺修改和核对要求。'), edit=edit, requirements=rows)
