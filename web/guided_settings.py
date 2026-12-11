"""Order-scoped setup for existing self-made sheet occurrences."""
import json
from collections import defaultdict
from contextlib import closing, nullcontext

from flask import abort, jsonify, request

import intake
import intake_recipes
import work_orders as work
from assembly_groups import material_name_key
from bend_parameters import (
    RIGHT_ANGLE, ansi_k_deduction, deduction_allowance, deduction_range_error, deduction_upper_limit,
    matching_bend_rule,
)
from intake_parts import source_unit
from operation_suggestions import operation_evidence
from shared_rules import material_rules


def candidate(part, decision):
    if (not part.get('occurrence_key') or part.get('source_n') is not None or
            part.get('forming_parent', part['n']) != part['n'] or part['classification'] != 'make'):
        return False
    supply = decision.get('supply')
    if supply != 'make' and (supply or part.get('supply_candidate') or source_unit(part)[0]):
        return False
    if not part.get('thickness'):
        return False
    if part.get('kind') == '折弯件':
        return bool(part.get('formed_bends') or part.get('size'))
    return bool(part.get('size') and part.get('kind') in ('平板', '原生展开', '手绘板件'))


def bend_conditions(part):
    if part.get('kind') != '折弯件':
        return []
    conditions = part.get('bend_input_conditions')
    if conditions is None:
        conditions = [dict(radius=r, angle=RIGHT_ANGLE) for r in part.get('bend_input_radii', [])]
    return [(row['radius'], part['thickness'], row['angle']) for row in conditions]


def effective_rules(config, decision, material):
    overrides = [row for row in decision.get('bend_rules', []) if row['material'] == material]
    return material_rules({**config, 'rules': overrides + config['rules']}, material)


def rules_by_material(config, decision):
    template = config.get('process_template')
    if template:
        grade = template['material']['grade']
        return {grade: material_rules(config, grade)}
    catalog = defaultdict(list)
    for rule in (*decision.get('bend_rules', []), *config['rules']):
        catalog[rule['material']].append(rule)
    return {grade: material_rules({**config, 'rules': rows}, grade) for grade, rows in catalog.items()}


def rule_value(rules, radius, thickness, angle):
    rule = matching_bend_rule(rules, radius, thickness, angle)
    if not rule or deduction_allowance(radius, thickness, angle, rule['deduction']) is None:
        return dict(deduction=None, source='', scope=None)
    result = dict(deduction=rule['deduction'], source=rule.get('source', ''),
                  scope='order' if rule.get('order_override') else 'rule')
    if 'ansi_k' in rule:
        result['ansi_k'] = rule['ansi_k']
    return result


def placed_operations(config, number, decision):
    edit = config['part_edits'].get(number, {})
    drawing = config.get('drawing_workflow', {}).get(number, {})
    kinds = {op['kind'] for row in (edit, drawing) for op in row.get('processes', [])}
    if decision.get('hardware') or config.get('guided_press', {}).get(number):
        kinds.add('press')
    return kinds & intake.OPS.keys()


def material_sources(config, part, decision, digest):
    sources = [dict(kind='step', material=grade, source='STEP 材料记录')
               for grade in part.get('source_materials', []) if grade]
    n = str(part['n'])
    occurrence = part['occurrence_key']
    stock = config.get('drawing_stock', {}).get(occurrence, {})
    archived = {}
    bound = bool(stock)
    for binding in config.get('recipe_bindings', []):
        if binding['digest'] != digest:
            continue
        bound = bound or binding['part'] == part['n']
        for note in binding['stock_callouts']:
            if occurrence in note['occurrences']:
                bound = True
                archived.setdefault((note['material'], note['handle']), binding['source'])
    if stock:
        archived.setdefault((stock['material'], stock['handle']), '归档图纸')
    for (grade, handle), source in archived.items():
        sources.append(dict(kind='archive', material=grade, source=f'{source} · 注记 {handle}'))

    recorded = decision.get('material')
    positioned = config.get('materials', {}).get(n)
    evidence = decision.get('material_source', '')
    if recorded:
        # Applied BOM rows store the document name, edition, sheet/row and short digest in the decision evidence.
        bom = any(evidence.startswith(f"{doc['filename']} · {doc['edition']} · ") and
                  evidence.endswith(f' · {key[:12]}') for key, doc in config.get('intake_documents', {}).items())
        sources.append(dict(kind='bom' if bom else 'order', material=recorded, source=evidence or '本单按件记录'))
    if positioned and material_name_key(positioned) != material_name_key(recorded or ''):
        evidence = config['part_edits'].get(n, {}).get('evidence') or '本单零件编辑'
        sources.append(dict(kind='order', material=positioned, source=evidence))
    spec = config.get('acceptance', {}).get(n, {})
    if spec.get('material'):
        sources.append(dict(kind='order', material=spec['material'],
                            source=f"{spec['drawing']} · {spec['drawing_revision']}"))
    conflict = len({material_name_key(row['material']) for row in sources}) > 1
    if conflict:
        reason = '材料来源不一致，请在该件单独核对。'
    elif recorded or positioned or spec.get('material'):
        reason = '已有按件材料记录，请在该件单独核对。'
    elif bound:
        reason = '已有绑定工艺或板材注记，请在该件单独核对。'
    else:
        reason = ''
    return sources, conflict, reason


def setup_row(config, part, digest, recipes=None):
    n = str(part['n'])
    decision = config['decisions'].get(n, {})
    if not candidate(part, decision):
        return None
    signed = bool(part.get('signed'))
    edit = config['part_edits'].get(n, {})
    placed = placed_operations(config, n, decision)
    geometry_locked = bool(signed or placed or part.get('forming_stock_edited') or
                           any(item.get('choice') == 'apply' for item in decision.get('recipes', {}).values()) or
                           any(work.geometry_inputs(edit).values()) or any(
                               config.get(field, {}).get(n) for field in
                               ('applied_changes', 'drawing_workflow', 'forming_plans', 'shop_plans')))
    material = part['material']
    template = config.get('process_template')
    conditions = bend_conditions(part)
    rules = rules_by_material(config, decision) if conditions else {}
    bends = []
    for radius, thickness, angle in conditions:
        defaults = {grade: value for grade, applicable in rules.items()
                    if (value := rule_value(applicable, radius, thickness, angle))['deduction'] is not None}
        bends.append(dict(radius=radius, thickness=thickness, angle=angle,
                          deduction_upper_limit=deduction_upper_limit(radius, thickness, angle),
                          **defaults.get(material, dict(deduction=None, source='', scope=None)),
                          material_defaults=defaults, editable=not geometry_locked and not template))
    sources, conflict, lock_reason = material_sources(config, part, decision, digest)
    if not lock_reason and (geometry_locked or decision.get('bend_rules')):
        lock_reason = '已有按材料确认的工艺或版本，请在该件单独核对。'
    return dict(part=part['n'], part_name=part['part_name'], material=material,
                material_source=decision.get('material_source', ''), thickness=part['thickness'],
                material_sources=sources, material_conflict=conflict, material_lock_reason=lock_reason,
                material_editable=not lock_reason, bends=bends,
                operations=decision.get('operations'), operation_source=decision.get('operation_source', ''),
                operations_editable=not signed, required_operations=sorted(placed),
                operation_evidence=operation_evidence(config, part, decision,
                    intake_recipes.recipes_for(digest) if recipes is None else recipes))


def validate_bends(value, current):
    if not isinstance(value, list) or len(value) > len(current):
        abort(400, '请按位置及实测折弯条件填写扣除值。')
    conditions = {(row['radius'], row['thickness'], row['angle']) for row in current}
    updates = {}
    for row in value:
        if (not isinstance(row, dict) or row.keys() - {'radius', 'thickness', 'deduction', 'angle', 'ansi_k'} or
                not {'radius', 'thickness'} <= row.keys() or ('deduction' in row) == ('ansi_k' in row)):
            abort(400, '每个折弯条件须提供内半径、板厚，以及每道扣除值或 ANSI K 因子其中一项。')
        radius, thickness = row['radius'], row['thickness']
        angle = row.get('angle', RIGHT_ANGLE)
        if any(type(number) not in (int, float) for number in (radius, thickness, angle)):
            abort(400, '请填写有效的内半径、板厚和折弯转角。')
        key = radius, thickness, angle
        if key not in conditions or key in updates:
            abort(400, '所填板厚、内半径和转角须对应当前位置的实测折弯条件，且每种条件只填写一次。')
        k = row.get('ansi_k')
        if 'ansi_k' in row:
            if type(k) not in (int, float) or not 0 <= k <= 1:
                abort(400, f'{angle:g}° · 板厚 {thickness:g} mm · 内 R{radius:g}。ANSI K 因子须在 0 到 1 之间。')
            deduction = ansi_k_deduction(radius, thickness, angle, k)
        else:
            deduction = row['deduction']
            if type(deduction) not in (int, float):
                abort(400, '请填写有效的每道扣除值。')
        if deduction is None or deduction_allowance(radius, thickness, angle, deduction) is None:
            abort(400, deduction_range_error(radius, thickness, angle, deduction))
        updates[key] = float(deduction), k
    return updates


def update_row(config, payload, current, evidence):
    number = current['part']
    n = str(number)
    existing = config['decisions'].get(n, {})
    decision = dict(existing)
    material = current['material']
    if 'material' in payload:
        supplied = work.text_field(payload['material'], '材料', 100, True)
        key = material_name_key(supplied)
        if current['material_editable']:
            sources = current['material_sources']
            match = next((row['material'] for row in sources if material_name_key(row['material']) == key), None)
            if sources and match is None:
                abort(409, f'位置 {number} 所填材料与来源记录不一致，请在该件单独核对。')
            material = match or supplied
            if material != current['material'] or not existing.get('material_source'):
                config['materials'][n] = material
                decision.update(material=material, material_source=evidence)
        elif key != material_name_key(material):
            abort(409, f"位置 {number} {current['material_lock_reason']}")
    bends = validate_bends(payload.get('bends', []), current['bends'])
    if bends and not material:
        abort(409, f'位置 {number} 的折弯扣除需要同时确认材料。')
    if 'operations' in payload:
        operations = payload['operations']
        if (not isinstance(operations, list) or len(operations) > len(intake.OPS) or
                any(not isinstance(kind, str) or kind not in intake.OPS for kind in operations) or
                len(set(operations)) != len(operations)):
            abort(400, '请选择压铆、数冲、打标，或明确选择无附加工序。')
        operations = sorted(operations)
        if operations != decision.get('operations'):
            if not current['operations_editable'] or set(current['required_operations']) - set(operations):
                abort(409, f'位置 {number} 已有需要保留的工序或核准记录，请在该件编辑器单独核对。')
            if 'press' in operations and 'press' not in decision.get('operations', []):
                decision.pop('hardware_skips', None)
            decision.update(operations=operations, operation_source=evidence)
    if bends:
        rules = effective_rules(config, decision, material)
        saved = {(row['material'], row['radius'], row['thickness'], row.get('angle', RIGHT_ANGLE)): row
                 for row in decision.get('bend_rules', [])}
        editable = {(row['radius'], row['thickness'], row['angle']): row['editable'] for row in current['bends']}
        for (radius, thickness, angle), (deduction, k) in bends.items():
            rule = matching_bend_rule(rules, radius, thickness, angle)
            if k is not None and rule:
                abort(409, f'位置 {number} 的 {angle:g}° · 板厚 {thickness:g} mm · 内 R{radius:g} 已有工艺扣除值。')
            if rule and deduction == rule['deduction']:
                continue
            if not editable[radius, thickness, angle]:
                abort(409, f'位置 {number} 的折弯依据已受工艺模板或加工记录约束，请单独核对。')
            record = dict(material=material, radius=radius, thickness=thickness, angle=angle,
                deduction=deduction, approved=True, order_override=True, source=evidence,
                flat=False, single_bend=False)
            if k is not None:
                record['ansi_k'] = k
            saved[material, radius, thickness, angle] = record
            decision['bend_rules'] = list(saved.values())
    if decision == existing:
        return False
    config['decisions'][n] = decision
    return True


def register(app, connect, mutex, one, present, schedule):
    @app.route('/api/jobs/<id_>/guided-settings', methods=['GET', 'POST'])
    def guided_order_settings(id_):
        updating = request.method == 'POST'
        payload = request.get_json(silent=True) if updating else None
        if updating and not isinstance(payload, dict):
            abort(400, '请提交当前版本、选中位置及工艺依据。')
        with (mutex if updating else nullcontext()), closing(connect()) as db:
            job = one(db, 'jobs', id_)
            if job['state'] != 'done' or updating and payload.get('run') != job['run']:
                abort(409, '拆件版本已变化或正在计算，请刷新后重试。')
            config = json.loads(job['config'])
            if not config.get('intake_version'):
                abort(409, '本工单未启用订单分步确认。')
            detail = present(db, job, geometry=False)
            if detail['stale'] or detail.get('needs_upgrade'):
                abort(409, '请按当前工艺规则重新计算后再确认订单设置。')
            if not detail.get('source_integrity_verified'):
                abort(409, '原 STEP 缺失或已变化，请重新上传原件。')
            rows = {}
            recipes = intake_recipes.recipes_for(job['digest'])
            for part in detail['parts']:
                row = setup_row(config, part, job['digest'], recipes)
                if row is not None:
                    rows[part['n']] = row
            if not updating:
                return jsonify(run=job['run'], rows=[rows[n] for n in sorted(rows)],
                               guided_settings_saved=bool(config.get('guided_settings_saved')))
            updates = payload.get('rows')
            if not isinstance(updates, list) or len(updates) > len(rows):
                abort(400, '请选择本版需要确认的板件位置。')
            evidence = work.text_field(payload.get('evidence', ''), '工艺依据', 400, bool(updates))
            changed, selected = [], set()
            for update in updates:
                if not isinstance(update, dict) or update.keys() - {'part', 'material', 'bends', 'operations'}:
                    abort(400, '订单设置输入格式有误。')
                n = update.get('part')
                if type(n) is not int or n not in rows or n in selected:
                    abort(400, '所选位置不属于本版自制板件，或位置重复。')
                selected.add(n)
                if update_row(config, update, rows[n], evidence):
                    changed.append(n)
            run = job['run']
            committed = bool(changed) or not config.get('guided_settings_saved')
            if committed:
                config['guided_settings_saved'] = True
                run = schedule(db, job, config)
        return jsonify(ok=True, run=run, parts=sorted(changed), changed=committed)
