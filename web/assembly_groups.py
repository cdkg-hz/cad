"""Order-scoped groups of source solids and their pending material selections."""
import math
import re
from collections import Counter, defaultdict

from intake_parts import source_unit
from work_orders import digest


SCHEMA = '''
CREATE TABLE IF NOT EXISTS assembly_group_aliases (
    job TEXT NOT NULL, group_id TEXT NOT NULL, alias TEXT NOT NULL,
    PRIMARY KEY(job, group_id));
'''
GENERIC_NAME = re.compile(
    r'(?:(?:NAUO|PRODUCT|SHAPE|INSTANCE|SOLID|PART|COMPOUND|零件|实例)[ #_:-]*)?\d+'
    r'|(?:NAUO|PRODUCT|SHAPE|INSTANCE|SOLID|PART|COMPOUND|UNNAMED)'
    r'|[A-Z]{0,3}_{2,}(?:[-_][0-9]+[A-Z]?)?'
    r'|=>\s*\[[0-9:]+\]'
    r'|Open CASCADE STEP translator.*', re.I)
STEP_EXTENSION = re.compile(r'\.(?:step|stp)$', re.I)
SHEET_KINDS = {
    '平板': '平板', '折弯件': '折弯板', '手绘板件': '手绘板件',
    '原生展开': '展开板件', '补充下料件': '补充板件',
}
POSITION_FIELDS = ('part_edits', 'applied_changes', 'forming_plans', 'drawing_workflow',
                   'shop_plans', 'requirements', 'acceptance')


def _parity(placement):
    matrix = (placement or {}).get('matrix')
    if (not isinstance(matrix, list) or len(matrix) != 3 or any(
            not isinstance(row, list) or len(row) != 4 or
            any(type(value) not in (float, int) or not math.isfinite(value) for value in row)
            for row in matrix)):
        return None
    a, b, c = (row[:3] for row in matrix)
    for i, axis in enumerate((a, b, c)):
        for j, other in enumerate((a, b, c)):
            if not math.isclose(sum(x*y for x, y in zip(axis, other)), float(i == j), abs_tol=1e-6):
                return None
    determinant = (a[0]*(b[1]*c[2]-b[2]*c[1]) - a[1]*(b[0]*c[2]-b[2]*c[0])
                   + a[2]*(b[0]*c[1]-b[1]*c[0]))
    return 1 if determinant > 0 else -1


def _source_positions(parts, inventory):
    if (inventory or {}).get('identity_basis') != 'xcaf-label-path':
        return {}
    by_occurrence = {}
    duplicate_occurrences = set()
    mapped_numbers = Counter()
    for row in inventory.get('occurrences', []):
        key = row.get('occurrence_key')
        if key in by_occurrence:
            duplicate_occurrences.add(key)
        numbers = row.get('part_numbers', [])
        mapped_numbers.update(numbers)
        by_occurrence[key] = (row, set(numbers), _parity(row.get('placement')))
    matched = {}
    claims = Counter()
    for part in parts:
        n = part['n']
        key, definition, sub = (part.get(field) for field in ('occurrence_key', 'definition_id', 'sub_solid'))
        if (not key or not definition or key not in by_occurrence or key in duplicate_occurrences or
                part.get('source_n') is not None or part.get('forming_parent', n) != n):
            continue
        occurrence, numbers, parity = by_occurrence[key]
        count = occurrence.get('solid_count')
        if (n not in numbers or mapped_numbers[n] != 1 or definition != occurrence.get('definition_id') or
                type(count) is not int or len(numbers)>count or type(sub) is not int or not 1 <= sub <= count or
                parity is None or part.get('placement') != occurrence.get('placement')):
            continue
        matched[n] = (definition, sub, parity, key)
        claims[key, sub] += 1
    return {n: identity for n, identity in matched.items() if claims[identity[3], identity[1]] == 1}


def _disposition(part, decision):
    supplied = decision.get('supply')
    if supplied == 'outsource':
        return 'outsource'
    if supplied == 'buy':
        return 'purchase'
    if not supplied:
        candidate = part.get('supply_candidate') or source_unit(part)[0]
        if candidate in ('buy', 'outsource'):
            return 'purchase' if candidate == 'buy' else 'outsource'
    if part.get('classification') == 'buy':
        return 'purchase'
    gauge = part.get('thickness_evidence') or {}
    if part.get('kind') in SHEET_KINDS or gauge.get('confidence') in ('flat_solid_verified', 'fold_model_verified'):
        return 'sheet'
    return 'other'


def _measured_title(part):
    kind = SHEET_KINDS.get(part.get('kind'))
    if not kind:
        kind = '板件' if part.get('thickness') else '实体零件'
    size = part.get('size')
    if size:
        dimensions = ' × '.join(f'{value:g}' for value in sorted(size, reverse=True))
        return f'{kind} · {"展开 " if part.get("kind") == "折弯件" else ""}{dimensions} mm'
    spans = []
    for bend in part.get('formed_bends') or []:
        points = bend.get('points')
        if (isinstance(points, list) and len(points) == 2 and
                all(isinstance(p, list) and len(p) == 3 and
                    all(type(x) in (int, float) and math.isfinite(x) for x in p) for p in points)):
            spans.append(math.dist(*points))
    if spans and max(spans) > 0:
        return f'{kind} · 最长模型折线 {max(spans):g} mm'
    if part.get('thickness'):
        return f'{kind} · 厚 {part["thickness"]:g} mm'
    return kind


def _name(name):
    candidate = STEP_EXTENSION.sub('', ' '.join((name or '').split())).strip()
    return candidate if candidate and not GENERIC_NAME.fullmatch(candidate) else ''


def _title(members, category):
    for field in ('definition_name', 'occurrence_name', 'part_name'):
        unique = {_name(p.get(field)) for p in members}
        if len(unique) == 1 and '' not in unique:
            title = unique.pop()
            first = members[0]
            if (first.get('solid_count') or 0) > 1 and first.get('sub_solid'):
                return f'{title} · 实体 {first["sub_solid"]}'
            return title
    if category == 'purchase':
        return '采购候选'
    if category == 'outsource':
        return '按图外购候选'
    return _measured_title(members[0])


def _specialized(config, number, part):
    return (bool(part.get('forming_stock_edited')) or
            any(config.get(field, {}).get(number) for field in POSITION_FIELDS))


def material_name_key(value):
    return ' '.join(value.casefold().split())


def _source_materials(config, part):
    stock = config.get('drawing_stock', {}).get(part.get('occurrence_key'), {})
    values = [*(part.get('source_materials') or []), stock.get('material')]
    return {material_name_key(value) for value in values if isinstance(value, str) and value.strip()}


def _can_set_material(config, part, category, decision):
    number = str(part['n'])
    return (category == 'sheet' and part.get('part_stage') not in ('REJECTED', 'APPROVED')
            and not part.get('material') and
            not config.get('material') and not config.get('materials', {}).get(number) and
            not decision.get('material') and not decision.get('material_source') and
            not any(decision.get(field) for field in ('hardware', 'punch_sites', 'bend_rules')) and
            not _specialized(config, number, part) and len(_source_materials(config, part)) <= 1)


def _partition(part, category, decision, config):
    """Compare source/local manufacturing facts while ignoring world coordinates."""
    thickness = part.get('thickness')
    formed = sorted((line.get('angle', 0), line.get('radius', 0)) for line in part.get('formed_bends', []))
    links = sorted((link.get('model', ''), link.get('hole_id', '')) for link in part.get('hardware_links', []))
    return digest([
        category, part.get('kind'), part.get('state'), part.get('status'), part.get('part_stage'),
        part.get('material'), sorted(_source_materials(config, part)), decision,
        round(thickness, 4) if thickness is not None else None,
        part.get('geometry_evidence'), part.get('holes'), part.get('bend_count'), formed, links,
    ])


def build(source, parts, inventory, config, questions=(), aliases=None):
    """Return a partition of displayed positions when the source proves any identities."""
    positions = _source_positions(parts, inventory)
    if not positions:
        return []
    aliases = aliases or {}
    pending = {n for question in questions if question['kind'] == 'material' for n in question['parts']}
    partitions = defaultdict(list)
    eligible = set()
    for part in parts:
        n = part['n']
        number = str(n)
        decision = config.get('decisions', {}).get(number, {})
        category = _disposition(part, decision)
        identity = positions.get(n)
        if identity:
            source_key = identity[:3]
            state_key = (n if _specialized(config, number, part) else
                         _partition(part, category, decision, config))
            if n in pending and _can_set_material(config, part, category, decision):
                eligible.add(n)
        else:
            source_key = ('position', n, part.get('source_n'), part.get('forming_parent'))
            state_key = n
        partitions[source_key, state_key, category].append(part)
    groups = []
    for (source_key, _, category), members in partitions.items():
        numbers = sorted(p['n'] for p in members)
        occurrence_keys = sorted(positions[n][3] for n in numbers if n in positions)
        group_id = digest([source, source_key, occurrence_keys])[:24]
        groups.append(dict(id=group_id, category=category, title=_title(members, category),
                           alias=aliases.get(group_id, ''), parts=numbers,
                           material_parts=[n for n in numbers if n in eligible]))
    return sorted(groups, key=lambda group: group['parts'][0])


def material_conflicts(parts, config, groups, selected, material):
    eligible = {n for group in groups for n in group['material_parts']}
    by_number = {part['n']: part for part in parts}
    material_key = material_name_key(material)
    return sorted(n for n in selected if n not in eligible or
                  _source_materials(config, by_number[n]) - {material_key})
