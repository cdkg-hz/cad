"""Readiness for an explicitly named test cut, independent of production signoff."""
from collections import defaultdict

import intake_recipes
from intake import OPS
from operation_suggestions import operation_evidence


REQUIRED_FIELDS = {
    'press': ('hole_id', 'model', 'face'),
    'punch': ('tool', 'direction'),
    'mark': ('face',),
}
ACTIONABLE_QUESTIONS = {'supply', 'hardware', 'punch_site', 'recipe', *OPS}


def operation_issues(part, config, decision, questions, recipes):
    no_punch = any(row['kind']=='punch' and row['count']==0
                   for row in config.get('requirements', {}).get(str(part['n']), []))
    issues = [dict(kind='question', message=q['title'], source=q['source'], question=q['id'],
                   part=q['parts'][0]) for q in questions if q['kind'] in ACTIONABLE_QUESTIONS
              and not (q['kind']=='punch_site' and no_punch)]
    if part.get('guided_press_pending'):
        issues.append(dict(kind='press', message=part['guided_press_problem']))
    if part.get('batch_process_problem'):
        issues.append(dict(kind='batch', message=part['batch_process_problem']))

    evidence = operation_evidence(config, part, decision, recipes)
    positive = [row for row in evidence if row['status'] == 'suggested']
    if positive and decision.get('operations') is None:
        labels = '、'.join(OPS[k] for k in OPS if any(row['kind'] == k for row in positive))
        issues.append(dict(kind='operations', message=f'确认识别到的{labels}候选是否适用于本单。',
                           sources=positive))

    required = set(decision.get('operations', []))
    required.update(row['kind'] for row in evidence if row['status'] == 'confirmed')
    processes = [row for row in part.get('processes', []) if row['kind'] in OPS]
    holes = ((part.get('dxf_validation') or {}).get('drawing_facts') or [{}])[0]
    sites = {site['id'] for site in part.get('punch_sites', [])}
    complete = defaultdict(list)
    for row in processes:
        kind = row['kind']
        required.add(kind)
        if any(not row.get(field) for field in REQUIRED_FIELDS[kind]):
            issues.append(dict(kind=kind, message=f'{OPS[kind]}「{row["label"]}」的工序信息未填齐。'))
        elif kind == 'press' and row['hole_id'] not in holes:
            issues.append(dict(kind=kind, message=f'压铆孔号 {row["hole_id"]} 在已校验的切割图中找不到。'))
        elif kind == 'punch' and row.get('site_id') and row['site_id'] not in sites:
            issues.append(dict(kind=kind, message=f'数冲「{row["label"]}」的原工位已变化，请重新关联。'))
        else:
            complete[kind].append(row)
    kinds_with_questions = {q['kind'] for q in questions}
    for kind in OPS:
        if kind in required and not complete[kind] and kind not in kinds_with_questions:
            issues.append(dict(kind=kind, message=f'已识别需做{OPS[kind]}，请登记具体工序。'))
    manual = {site for site, saved in decision.get('punch_sites', {}).items()
              if saved['choice'] == 'manual' and site in sites}
    unplaced = manual - {row.get('site_id') for row in complete['punch']}
    if unplaced:
        issues.append(dict(kind='punch', message=f'{len(unplaced)} 个手工数冲工位尚未关联已定位的工序。'))
    return issues


def decorate(job, config):
    """Attach the same readiness decision for the page and both download routes."""
    questions = defaultdict(list)
    for question in job.get('intake', {}).get('questions', []):
        for part_number in question['parts']:
            questions[part_number].append(question)
    recipes = defaultdict(list)
    for recipe in intake_recipes.recipes_for(job['source_sha256']):
        recipes[recipe['part']].append(recipe)

    pending = []
    ready = total = 0
    for part in job['parts']:
        if part['classification'] != 'make':
            continue
        total += 1
        n = part['n']
        parent = part.get('forming_parent') or n
        part_questions = questions[parent]
        issues = []
        if not job['source_integrity_verified'] or not (job.get('source_units') or {}).get('automatic_release_allowed'):
            issues.append(dict(kind='source', message='先核对原 STEP 文件和长度单位。'))
        if job['needs_upgrade'] or job['stale']:
            issues.append(dict(kind='recalculate', message='请按本版规则重新计算。'))
        if not part.get('size') or not part.get('material') or part.get('failure_code'):
            issues.append(dict(kind='geometry', message='请先确认材料和折弯参数并完成展开。'))
        elif part.get('dxf_validation_problem') or not (part.get('dxf_validation') or {}).get('passed'):
            issues.append(dict(kind='geometry', message=part.get('dxf_validation_problem') or '切割 DXF 尚未通过数字校验。'))
        if part.get('check_blockers') or part.get('shop_hold'):
            report = next((row['message'] for row in part['checks'] if row['state'] == 'blocked'), '')
            reason = (part.get('drawing_workflow_problem') or part.get('forming_problem') or
                      part.get('shop_problem') or part.get('shop_hold') or report)
            issues.append(dict(kind='checks', message=reason or '请解决已登记工艺要求与切割图的差异。'))
        if part.get('part_stage') == 'REJECTED':
            issues.append(dict(kind='checks', message=part['reason']))
        decision = config.get('decisions', {}).get(str(parent), {})
        issues.extend(operation_issues(part, config, decision, part_questions, recipes[parent]))
        part['test_cut'] = dict(ready=not issues, issues=issues)
        if issues:
            pending.append(n)
        else:
            ready += 1
    job['test_cut'] = dict(ready=total>0 and not pending, ready_count=ready, total=total, pending=pending)
