"""Describe part-specific operation evidence without editing manufacturing geometry."""
import re
from collections import defaultdict

import intake_recipes
from intake import OPS, hardware_skipped
from intake_parts import FITTING


FOLLOW_UP = {
    'press': '核对安装孔、五金规格、底孔径和压入面。',
    'punch': '核对展开工位、模具和凸出方向。',
    'mark': '核对打标线位置、加工面和方向。',
}


def _press_hole(label):
    # Ordinary holes and unqualified installation holes carry no press-fit intent.
    if re.search(r'(?:非|免|取消|无需|不用|不做|不)压铆', label):
        return False
    if '压铆' in label:
        return True
    describes_fit = '安装' in label or '底孔' in label
    return describes_fit and bool(FITTING.search(label) or
                                  re.search(r'\bBSO(?=$|[-_\s\d])', label, re.ASCII | re.IGNORECASE))


def _recipe_evidence(config, part, decision, recipes):
    for recipe in recipes:
        geometry = recipe['geometry']
        if (part['n'] != recipe['part'] or part['thickness'] != geometry['thickness'] or
                any(part.get(k) != geometry[k] for k in ('assembly_path', 'instance', 'sub_solid'))):
            continue
        answer = decision.get('recipes', {}).get(recipe['id'], {})
        if answer.get('choice') == 'skip':
            continue
        version = intake_recipes.version(recipe)
        binding = next((row for row in config.get('recipe_bindings', [])
                        if row.get('digest') == recipe['digest'] and row.get('id') == recipe['id']), None)
        problem = intake_recipes.bound_problem(binding or {'version': version}, recipe)
        if answer.get('binding_version', version) != version:
            problem = '上次使用的归档工艺版次已变化。'
        authored = config.get('drawing_workflow', {}).get(str(part['n']), {})
        if part.get('drawing_workflow_problem') or (
                authored.get('sha256') and authored['sha256'] not in {doc['sha256'] for doc in recipe['source_documents']}):
            problem = problem or '本件登记了待核对或不同版次的图纸，请按本单依据复核。'
        if part.get('forming_stock_edited'):
            problem = problem or '本件已更改板坯，请在当前版重新核对工序。'
        if answer.get('choice') == 'apply' and part.get('unresolved_recipes'):
            problem = problem or '已登记的归档工艺待重新核对。'
        status = 'review' if problem else 'confirmed' if answer.get('choice') == 'apply' else 'suggested'
        # At this step a matching STEP occurrence can establish process intent even before unfolding.
        # Coordinates and prepared edits are checked later by the existing recipe workflow.
        for group in recipe.get('holes', []):
            if group['witnesses'] and _press_hole(group['label']):
                detail = f"归档 {group['label']}，{len(group['witnesses'])} 处。"
                yield recipe['id'], 'press', status, recipe['source'], detail + (problem or FOLLOW_UP['press'])
        lines = recipe.get('lines', {})
        if lines.get('kind') in ('mark', 'punch') and lines.get('segments'):
            kind = lines['kind']
            detail = f"归档 {lines['label']}，{len(lines['segments'])} 条。"
            yield recipe['id'], kind, status, recipe['source'], detail + (problem or FOLLOW_UP[kind])


def operation_evidence(config, part, decision, recipes):
    n = str(part['n'])
    evidence = []

    def add(kind, status, source, detail, targets=()):
        row = dict(kind=kind, status=status, source=source, detail=detail, targets=sorted(set(targets)))
        if row not in evidence:
            evidence.append(row)

    archived = list(_recipe_evidence(config, part, decision, recipes))
    changes = config.get('applied_changes', {}).get(n, {})
    stale = [changes[key] for key in {row[0] for row in archived if row[2] == 'review'} if key in changes]
    stale_edits = [op for change in stale for op in change.get('new_edit', {}).get('processes', [])
                   if op not in change.get('old_edit', {}).get('processes', [])]
    stale_checks = [req for change in stale for req in change.get('new_checks', []) if req not in change.get('old_checks', [])]

    drawings = config.get('drawing_workflow', {}).get(n, {})
    drawing_ops = [op for op in drawings.get('processes', []) if op['kind'] in OPS]
    drawing_problem = part.get('drawing_workflow_problem')
    for kind in OPS:
        ops = [op for op in drawing_ops if op['kind'] == kind]
        if ops:
            source = f"{drawings['number']} · {drawings['revision']} · {drawings['source']}"
            add(kind, 'review' if drawing_problem else 'confirmed', source,
                drawing_problem or f'当前图纸已确认 {len(ops)} 处工序。')

    edit = config['part_edits'].get(n, {})
    for kind in OPS:
        ops = [op for op in edit.get('processes', []) if op['kind'] == kind and op not in drawing_ops and op not in stale_edits]
        if ops:
            problem = part.get('guided_press_problem') if kind == 'press' else ''
            add(kind, 'review' if problem else 'confirmed', edit.get('evidence') or '本单零件编辑',
                problem or f'本单已登记 {len(ops)} 处工序。', [op['hole_id'] for op in ops if op.get('hole_id')])

    plan = config.get('shop_plans', {}).get(n, {}).get('plan', {})
    for op in plan.get('operations', []):
        kind = op['kind']
        if kind == 'finish':
            treatment = op.get('treatment')
            kind = next((key for key, label in OPS.items() if treatment == label), None)
            if treatment == '激光打标':
                kind = 'mark'
        if kind in OPS:
            problem = part.get('shop_problem')
            source = f"{plan['number']} · {plan['revision']} · {plan['source']}"
            add(kind, 'review' if problem else 'confirmed', source, problem or '本件车间方案已指定该工序。')

    excluded = set()
    for req in config.get('requirements', {}).get(n, []):
        if req in stale_checks:
            continue
        kind = 'press' if req['kind'] == 'hole' and _press_hole(req['label']) else req['kind']
        if kind not in OPS:
            continue
        if req['count'] == 0:
            if req['kind'] != 'hole':
                excluded.add(kind)
            add(kind, 'review', req['source'], f"本件核对要求「{req['label']}」数量为 0。")
        else:
            add(kind, 'confirmed', req['source'], f"本件已登记要求「{req['label']}」 · {req['count']} 处。",
                req.get('hole_ids', []))

    if not part.get('forming_stock_edited'):
        links = defaultdict(list)
        for link in part.get('hardware_links', []):
            if link['unit'] in decision.get('hardware', {}) or hardware_skipped(decision, link):
                continue
            model = link['model']
            fittings = [config['decisions'].get(str(number), {}) for number in link['fitting_parts']]
            if any(f.get('supply') not in (None, 'buy') or f.get('model', model) != model for f in fittings):
                continue
            links[model].append(link['hole_id'])
        for model, holes in sorted(links.items()):
            add('press', 'suggested', 'STEP 装配配合',
                f'{model} 与本件 {len(holes)} 个孔存在唯一轴线配合。' + FOLLOW_UP['press'], holes)

    sites = defaultdict(list)
    for site in part.get('punch_sites', []):
        answer = decision.get('punch_sites', {}).get(site['id'], {})
        if answer.get('choice') == 'manual':
            add('punch', 'confirmed', answer.get('source') or '本单数冲工位记录',
                '本件已选择按本单资料定位。' + FOLLOW_UP['punch'], [site['id']])
        if not answer:
            sites[site['status'] == 'ambiguous'].append(site['id'])
    for ambiguous, ids in sorted(sites.items()):
        status = 'review' if ambiguous else 'suggested'
        detail = '成形位置有歧义，请逐件核对。' if ambiguous else FOLLOW_UP['punch']
        add('punch', status, 'STEP 局部成形拓扑', f'{len(ids)} 处局部成形凸起。' + detail, ids)

    for _, *row in archived:
        add(*row)
    return [row for row in evidence if row['kind'] not in excluded or row['status'] == 'review']
