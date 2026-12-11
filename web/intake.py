"""Order-scoped decisions between STEP recognition and reviewed manufacturing drawings."""
from collections import Counter, defaultdict
import copy
import json
import math

from flask import abort

import drawing_checks
import intake_recipes
import work_orders as work
from bend_parameters import RIGHT_ANGLE, deduction_allowance, deduction_range_error


SUPPLY = {'make':'厂内自制', 'buy':'标准件采购', 'outsource':'按图外购'}
OPS = {'press':'压铆', 'punch':'数冲', 'mark':'打标'}
ORDER_FIELDS = ('part_edits','extra_blanks','assembly_note','materials','reference_decisions','requirements','acceptance',
                'decisions','applied_changes','intake_documents','forming_plans','guided_press','batch_processes')


def hardware_skipped(decision, link):
    saved = decision.get('hardware_skips', {}).get(link['unit'], {})
    return saved.get('witness') == work.digest(link)


def release_choices(records):
    """Compare the latest signed edition of each order sharing this STEP and rule set."""
    seen_jobs=set()
    choices={}
    for record in records:
        if record['job'] in seen_jobs:
            continue
        seen_jobs.add(record['job'])
        config=json.loads(record['config'])
        signature=work.digest([config.get(k) for k in ORDER_FIELDS if k!='applied_changes'])
        choices.setdefault(signature,record)
    return list(choices.values())


def changed_positions(before, after):
    if any(before.get(k)!=after.get(k) for k in ('intake_version','account','material','rules','guides','recipe_bindings','drawing_stock','process_template','output_profile')):
        return None
    keys=set()
    for field in ('materials','part_edits','decisions'):
        keys.update(before.get(field,{}))
        keys.update(after.get(field,{}))
    added={b['n']:b for b in after.get('extra_blanks',[])}
    previous={b['n']:b for b in before.get('extra_blanks',[])}
    affected={n for n in previous.keys()|added.keys() if previous.get(n)!=added.get(n)}
    def signature(cfg,n):
        edit=cfg['part_edits'].get(n,{})
        d=cfg.get('decisions',{}).get(n,{})
        return (cfg['materials'].get(n),work.geometry_inputs(edit),edit.get('classification','make'),bool(edit),
                d.get('supply'),d.get('bend_rules',[]))
    for n in keys:
        if signature(before,n)!=signature(after,n):
            affected.add(int(n))
    for n in set(before.get('forming_plans',{}))|set(after.get('forming_plans',{})):
        if before.get('forming_plans',{}).get(n)!=after.get('forming_plans',{}).get(n):
            affected.add(int(n))
    return affected


def apply_verified_guides(config, parts):
    """An opt-in numeric rule, a unique modelled fit, and a confirmed machining face."""
    changed=set()
    for p in parts:
        if p.get('forming_stock_edited'):
            continue  # Hole identities and axes on the new blank are local to it.
        d=config.get('decisions',{}).get(str(p['n']),{})
        if d.get('supply') in ('buy','outsource') or ('operations' in d and 'press' not in d['operations']):
            continue
        for link in p.get('hardware_links',[]):
            if link['unit'] in d.get('hardware',{}) or hardware_skipped(d,link):
                continue
            matches=[g for g in config.get('guides',[]) if g.get('auto_match') and g['kind']=='press_hole' and
                     g['name'].upper()==link['model'] and g['material']==p['material'] and
                     abs(g['thickness']-p['thickness'])<.001 and (not g.get('account') or g['account']==config.get('account'))]
            matches=[g for g in matches if g.get('account')] or matches
            if len(matches)!=1:
                continue
            if any(config['decisions'].get(str(m),{}).get('supply') not in (None,'buy') or
                   config['decisions'].get(str(m),{}).get('model',link['model'])!=link['model']
                   for m in link['fitting_parts']):
                continue
            hid=link['hole_id']
            old=config['part_edits'].get(str(p['n']),{}).get('hole_diameters',{}).get(hid)
            if old is not None and abs(old-matches[0]['diameter'])>.001:
                continue
            if any(r['kind']=='hole' and (not r['hole_ids'] or hid in r['hole_ids'])
                   for r in config.get('requirements',{}).get(str(p['n']),[])):
                continue
            guide=matches[0]
            d=config['decisions'].setdefault(str(p['n']),{})
            q=dict(model=link['model'],hole_ids=[hid],links=[link])
            apply_hardware(config,p,d,q,guide['diameter'],{'face':guide['face']},guide['source'])
            d['hardware'][link['unit']]['guide_signature']=work.digest(guide)
            changed.update([p['n'],*link['fitting_parts']])
    return changed


def save_recipe(config, n, recipe, result, answer):
    old = copy.deepcopy(config['part_edits'].get(n, {}))
    checks = copy.deepcopy(config.get('requirements', {}).get(n, []))
    config['part_edits'][n] = result['edit']
    config.setdefault('requirements', {})[n] = drawing_checks.requirements(result['requirements'])
    remember_change(config, n, recipe['id'], old, checks)
    config['decisions'].setdefault(n, {}).setdefault('recipes', {})[recipe['id']] = answer


def bound_answer(binding):
    return dict(choice='apply', source=f"工作台已选归档配准 {binding['version'][:12]}，{binding['source']}",
                binding_version=binding['version'])


def evaluate_binding(binding, recipe, part, config):
    problem = intake_recipes.bound_problem(binding, recipe)
    if not problem:
        for note in binding['stock_callouts']:
            if part.get('occurrence_key') in note['occurrences'] and note['material'] != part.get('material'):
                problem = f"材料与原图注记 {note['handle']} 不一致，请核对本件材料和版次。"
                break
    if problem:
        return dict(state='unmatched', reason=problem, label=binding['label'], source=binding['source'], coverage=[])
    return intake_recipes.evaluate_recipe(recipe, part, config, answer=bound_answer(binding))


def apply_bound_recipes(config, digest, parts):
    recipes = {r['id']: r for r in intake_recipes.recipes_for(digest)}
    by_number = {p['n']: p for p in parts}
    changed = set()
    for binding in config.get('recipe_bindings', []):
        if binding['digest'] != digest or binding['part'] not in by_number:
            continue
        n = str(binding['part'])
        decision = config.get('decisions', {}).get(n, {})
        if binding['id'] in decision.get('recipes', {}) or decision.get('supply') in ('buy','outsource'):
            continue
        part = by_number[binding['part']]
        if part.get('forming_stock_edited'):
            continue
        recipe = recipes.get(binding['id'])
        result = evaluate_binding(binding, recipe, part, config)
        if result['state'] == 'ready':
            save_recipe(config, n, recipe, result, bound_answer(binding))
            changed.add(part['n'])
    return changed


def clear_bound_edits(config):
    for n, decision in config.get('decisions', {}).items():
        answers = decision.get('recipes', {})
        for key in reversed(list(answers)):
            if answers[key].get('binding_version'):
                undo_change(config, n, key)
                del answers[key]


def options(pairs):
    return [dict(value=k,label=v) for k,v in pairs]


def purchase_list(config, parts, references=()):
    units = {}
    for part in parts:
        n = str(part['n'])
        d = config['decisions'].get(n,{})
        edit = config['part_edits'].get(n,{})
        if edit.get('classification')!='buy':
            continue
        unit = part.get('supply_unit') or part.get('occurrence_key') or n
        if not part.get('supply_candidate') and (part.get('solid_count',1)>1 and d.get('unit_mode')!='component'):
            unit=f"{unit}#{part['sub_solid']}"
        model = d.get('model') or edit.get('part_name') or part['part_name']
        key = (unit,model,d.get('drawing_reference',''))
        row = units.setdefault(key,dict(model=model, supply=d.get('supply','buy'),
                              drawing_reference=d.get('drawing_reference',''),source=edit.get('evidence',''),
                              per_set=edit.get('per_set',1), parts=[]))
        row['parts'].append(part['n'])
    by_item = {}
    for unit in units.values():
        key = (unit['supply'],unit['model'],unit['drawing_reference'])
        row = by_item.setdefault(key,{**unit,'per_set':0,'parts':[]})
        row['per_set']+=unit['per_set']
        row['parts'].extend(unit['parts'])
    for row in by_item.values():
        row['quantity']=row['per_set']*config['order_sets']
    for ref in references:
        decision=config.get('reference_decisions',{}).get(ref['id'],{})
        if decision.get('disposition')!='buy':
            continue
        key=(decision.get('supply','buy'),decision['reference_name'],decision.get('drawing_reference',''))
        row=by_item.setdefault(key,dict(supply=key[0],model=key[1],drawing_reference=key[2],
                                      source=decision['evidence'],parts=[],quantity=0,per_set=0))
        row['per_set']+=ref['quantity']
        row['quantity']=row['per_set']*config['order_sets']
        row.setdefault('references',[]).append(ref['id'])
    installed=defaultdict(list)
    for part in parts:
        edit=config['part_edits'].get(str(part['n']),{})
        for op in edit.get('processes',[]):
            if op['kind']=='press' and op.get('model'):
                installed[op['model']].append((part['n'],edit.get('per_set',1),edit.get('evidence','')))
    for model,items in installed.items():
        count=sum(i[1] for i in items)
        matches=[r for r in by_item.values() if r['model']==model and r['supply']=='buy']
        if not matches:
            by_item['buy',model,'']=dict(model=model,supply='buy',drawing_reference='',source=items[0][2],
                per_set=count,quantity=count*config['order_sets'],parts=sorted({i[0] for i in items}),installed_per_set=count)
        elif len(matches)==1:
            row=matches[0]
            row['installed_per_set']=count
            if count>row['per_set']:
                row['listed_per_set']=row['per_set']
                row['per_set']=count
                row['quantity']=count*config['order_sets']
                row['source']=f"{row['source']}。装配清单每套 {row['listed_per_set']} 件，本单压铆工位每套需 {count} 件。"
    return list(by_item.values())


def _detail(folder,part):
    path = folder/f"{part['n']}-detail.json"
    return {**part,**json.loads(path.read_text(encoding='utf8'))} if path.is_file() else part


def remember_change(config,n,key,old_edit,old_checks):
    config.setdefault('applied_changes',{}).setdefault(n,{})[key]=dict(
        old_edit=old_edit,new_edit=copy.deepcopy(config['part_edits'].get(n,{})),
        old_checks=old_checks,new_checks=copy.deepcopy(config.get('requirements',{}).get(n,[])))


def undo_change(config,n,key):
    records=config.get('applied_changes',{}).get(n,{})
    saved=records.pop(key,None)
    if not saved:
        return
    def restore(current,before,after):
        if current==after:
            return copy.deepcopy(before)
        if all(isinstance(x,dict) for x in (current,before,after)):
            result=dict(current)
            for field in after:
                if field not in current:
                    continue
                if field in before and before[field]!=after[field]:
                    result[field]=restore(current[field],before[field],after[field])
                elif field not in before:
                    if current[field]==after[field]:
                        result.pop(field)
                    elif isinstance(after[field],(list,dict)):
                        result[field]=restore(current[field],type(after[field])(),after[field])
            return result
        if all(isinstance(x,list) for x in (current,before,after)):
            added=[x for x in after if x not in before]
            return [x for x in current if x not in added]
        return current
    for field,suffix in [('part_edits','edit'),('requirements','checks')]:
        mapping=config.setdefault(field,{})
        restored=restore(mapping.get(n,{} if suffix=='edit' else []),saved['old_'+suffix],saved['new_'+suffix])
        if restored:
            mapping[n]=restored
        else:
            mapping.pop(n,None)


def set_material(config,part,material,evidence):
    n=str(part['n'])
    decision=config['decisions'].setdefault(n,{})
    if material!=part['material']:
        for key in reversed(list(config.get('applied_changes',{}).get(n,{}))):
            undo_change(config,n,key)
        decision.pop('hardware',None)
        decision.pop('hardware_skips',None)
        decision.pop('punch_sites',None)
        decision['recipes']={k:v for k,v in decision.get('recipes',{}).items() if v.get('choice')=='skip'}
    config['materials'][n]=material
    decision.update(material=material,material_source=evidence)


def build(config,digest,parts,folder,references=()):
    from intake_recipes import recipes_for, evaluate_recipe
    decisions = config.get('decisions',{})
    groups = {}
    notes = []
    recipes = defaultdict(list)
    for recipe in recipes_for(digest):
        recipes[recipe['part']].append(recipe)
    bindings = {r['id']: r for r in config.get('recipe_bindings', []) if r['digest'] == digest}

    def ask(kind,scope,title,source,part,choices=(),**extra):
        identity = work.digest([kind,scope])[:20]
        q = groups.setdefault(identity,dict(id=identity,kind=kind,title=title,source=source,
                              parts=[],options=options(choices),**extra))
        q['parts'].append(part['n'])
        return q

    materials = sorted({r['material'] for r in [*config['rules'],*config.get('guides',[])]
                        if r.get('material')})
    for p in parts:
        n = str(p['n'])
        if p.get('forming_parent',p['n'])!=p['n']:
            continue  # Source material and intake answers belong to the original occurrence.
        d = decisions.get(n,{})
        edit = config['part_edits'].get(n,{})
        label = p.get('definition_name') or p['part_name']
        for selected in bindings.values():
            recipe = next((r for r in recipes[selected['part']] if r['id'] == selected['id']), None)
            reason = intake_recipes.bound_problem(selected, recipe)
            stock_affected = any(p.get('occurrence_key') in row['occurrences'] for row in selected['stock_callouts'])
            if reason and (stock_affected or selected['part'] == p['n']):
                ask('recipe',[selected['id'],p['n']],selected['label'],reason,p,recipe=selected['id'])
        group = p.get('definition_id',n)
        material = p['material']
        supplied = d.get('supply')
        if edit.get('classification')=='buy':
            continue
        candidate = p.get('supply_candidate')
        if not supplied and (candidate or p['kind']=='待判定'):
            name = p.get('supply_name') or label
            source = 'STEP 名称和装配位置提示可能按图外购。' if candidate=='outsource' else (
                'STEP 名称提示可能为标准采购件。' if candidate=='buy' else '当前几何无法确认厂内加工方式。')
            ask('supply',p.get('supply_definition') if candidate else group, f'{name} 怎么供货？',source,p,
                SUPPLY.items(),model=name)
            continue
        if not material:
            known = p.get('source_materials') or []
            condition = f"模型实测厚 {p['thickness']:g} mm。" if p.get('thickness') else ''
            entries = list(dict.fromkeys([*known,*materials]))
            ask('material',[group,p.get('thickness'),known],f'{label} 用什么材料？',
                condition+('模型有多个材料记录，请核实。' if known else '请对照工单、BOM 或分件图选材。'),
                p,[(x,x) for x in entries],thickness=p.get('thickness'))
        if 'missing_radius' in p and material and not config.get('process_template'):
            t,r=p['thickness'],p['missing_radius']
            angle = p.get('missing_angle', RIGHT_ANGLE)
            ask('bend',[group,material,t,r,angle],f'{label} 这一道 {angle:g}° 折弯每道扣多少？',
                f'{material}，板厚 {t:g} mm，内 R{r:g} mm。按本单正式工艺表填写每道扣除。',p,
                radius=r,thickness=t,angle=angle)

        covered=set()
        pending_recipe_layers=set()
        for recipe in recipes.get(p['n'],[]):
            binding = bindings.get(recipe['id'])
            if binding and intake_recipes.bound_problem(binding, recipe):
                continue  # The edition question above also covers the affected sheet stock.
            decision=d.get('recipes',{}).get(recipe['id'],{})
            if decision.get('choice')=='skip' and not binding:
                continue
            part_detail = _detail(folder,p)
            result = (evaluate_binding(binding,recipe,part_detail,config) if binding else
                      evaluate_recipe(recipe,part_detail,config,answer=decision))
            state=result['state']
            if state=='unmatched' and not decision and not binding:
                notes.append(dict(part=p['n'],label=result['label'],reason=result['reason']))
                continue
            if state=='applied':
                if result.get('manual_review'):
                    notes.append(dict(part=p['n'],label=result['label'],reason=result['reason'],manual_review=result['manual_review']))
                if recipe.get('lines'):
                    covered.add(recipe['lines']['kind'])
                continue
            choices = [('apply','按本单核实的工艺执行'),('skip','此工艺不适用')]
            if state in ('unmatched','conflict'):
                choices=[] if binding else choices[1:]
            elif binding:
                choices=choices[:1]
            ask('recipe',[recipe['id'],p['n']],result['label'],result['source']+'。'+result['reason']+' '+' / '.join(result['coverage']),
                p,choices,recipe=recipe['id'],hole_ids=result.get('hole_ids',[]),view='flat')
            if recipe.get('lines'):
                pending_recipe_layers.add(recipe['lines']['kind'])
        sites_by_group=defaultdict(list)
        if 'punch' not in covered|pending_recipe_layers:
            for site in p.get('punch_sites',[]):
                if d.get('punch_sites',{}).get(site['id']):
                    continue
                key=(site['kind'],tuple(round(v,2) for v in site['footprint']),tuple(site['normal']),
                     bool(site.get('flat_center')),site['status'])
                sites_by_group[key].append(site)
        for key,sites in sites_by_group.items():
            can_apply=material and key[-2] and key[-1]!='ambiguous'
            tools=[('tool:'+str(i),g['name']) for i,g in enumerate(config.get('guides',[])) if can_apply and
                   g['kind']=='punch' and g.get('tool_shape') and g.get('material','') in ('',material) and
                   (not g.get('account') or g['account']==config.get('account'))]
            visible=[dict(id=s['id'],world=s['world_center'],flat=s.get('flat_center'),direction=s.get('flat_direction'),
                          contour_id=s.get('inner_contour'),offset=s['offset']) for s in sites]
            ask('punch_site',[n,key],f'{label} 的 {len(sites)} 处凸起按哪副模具数冲？',sites[0]['evidence'],p,
                [*tools,('manual','按本单图纸定位'),('skip','该处无需数冲')],sites=visible,site_ids=[s['id'] for s in sites],
                view='flat' if key[-2] else 'top')
        current_links={link['unit']:link for link in p.get('hardware_links',[])}
        invalid={}
        for unit,saved in d.get('hardware',{}).items():
            link=current_links.get(unit)
            if (not link or link['hole_id']!=saved['hole'] or link['model']!=saved['model'] or saved.get('material')!=material or
                    any(decisions.get(str(m),{}).get('supply')!='buy' or decisions[str(m)].get('model')!=saved['model'] for m in link['fitting_parts']) or
                    (saved.get('guide_signature') and not any(saved['guide_signature']==work.digest(g) for g in config.get('guides',[])))):
                invalid[saved.get('group',unit)]=saved['model']
        for key,model in invalid.items():
            ask('recipe',[n,'hardware',key],f'{model} 的原压铆依据已变更，是否撤回重核？',
                '当前安装孔、采购决定或规格与上次应用时不同。撤回后可按当前装配和本单图纸重新定位。',p,
                [('skip','撤回这组底孔和压铆工序，重新核对')],undo_hardware=key)
        missing_hardware = []
        for link in p.get('hardware_links',[]):
            if d.get('hardware',{}).get(link['unit']) or hardware_skipped(d,link):
                continue
            missing_hardware.append(link)
        for model in sorted({l['model'] for l in missing_hardware}):
            links = [l for l in missing_hardware if l['model']==model]
            if not material:
                continue
            specs = [(str(i),f"{g['name']} · Ø{g['diameter']:g} mm · {g.get('condition','')}")
                     for i,g in enumerate(config.get('guides',[]))
                if g.get('kind')=='press_hole' and g.get('name','').upper()==model
                     and g.get('material','') in ('',material) and (not g.get('thickness') or abs(g['thickness']-p['thickness'])<.001)
                     and (not g.get('account') or g['account']==config.get('account'))]
            # Do not group opposed mounting faces into one answer.
            for normal in {tuple(round(x,3) for x in l['normal']) for l in links}:
                same=[l for l in links if tuple(round(x,3) for x in l['normal'])==normal]
                holes=[l['hole_id'] for l in same]
                choices=[('spec:'+key,title) for key,title in specs]
                ask('hardware',[n,model,normal],f'{model} 的这组安装孔用多大底孔、从哪面压？',
                    '五金轴线、板厚范围和孔中心唯一对应。请核对本单型号安装规格和压入面。',p,
                    choices,model=model,hole_ids=holes,links=same,view='flat')
        if 'operations' not in d:
            ask('operations',[group,material,p.get('thickness')],f'{label} 还有哪些附加工序？','可按本次工单批量选工序，位置和加工面按件核对。',
                p,OPS.items())
        else:
            for kind in d['operations']:
                instances=[item for item in edit.get('processes',[]) if item['kind']==kind]
                required={'press':('face','model'),'mark':('face',),'punch':('tool','direction')}[kind]
                if instances and (all(all(item.get(k) for k in required) for item in instances) or kind in covered):
                    continue
                qtext = {'press':'选择安装孔并定位压入面','punch':'指定模具、凸起方向与工位线',
                         'mark':'指定加工面和打标线'}[kind]
                ask(kind,[n,kind],f'{label} · {qtext}',d.get('operation_source','本单已指定这道工序。'),
                    p,view='top' if kind=='press' else 'flat')
    qs=list(groups.values())
    compatible=defaultdict(list)
    def batch_key(q):
        return (q['kind'],q.get('thickness'),q.get('radius'),q.get('angle'),q['source'] if q['kind']=='bend' else '')
    for q in qs:
        if q['kind'] in ('supply','material','operations','bend'):
            compatible[batch_key(q)].extend(q['parts'])
    for q in qs:
        if batch_key(q) in compatible:
            q['compatible_parts']=compatible[batch_key(q)]
    ref_q=[]
    for ref in references:
        if not config.get('reference_decisions',{}).get(ref['id']):
            ref_q.append(dict(id='ref:'+ref['id'],name=ref['name'],path=ref['path'],quantity=ref['quantity'],
                             options=options([('buy','标准件采购'),('outsource','按图外购'),('reference','仅作装配参考')]),
                             source='STEP 装配中有名称和位置，该附属项没有可展开的实体。'))
    return dict(stage='ready',questions=qs,reference_questions=ref_q,decisions=decisions,notes=notes,reuse_note=config.get('reuse_note',''),
                purchases=purchase_list(config,parts,references))


def apply_answer(config,digest,job,folder,payload):
    """Validate a whole selection against this run before scheduling any new geometry."""
    from intake_recipes import recipes_for, evaluate_recipe
    which=payload.get('question','')
    if isinstance(which,str) and which.startswith('ref:'):
        ref=next((r for r in job['references'] if r['id']==which[4:]),None)
        if not ref:
            abort(409,'装配附属项已变化。')
        value=payload.get('value')
        if value not in ('buy','outsource','reference'):
            abort(400,'请选择采购、按图外购或仅作参考。')
        model=work.text_field(payload.get('model') or ref['name'],'采购型号',160,value!='reference')
        config.setdefault('reference_decisions',{})[ref['id']]=dict(
            disposition='reference' if value=='reference' else 'buy',supply=value,reference_name=model,
            drawing_reference=work.text_field(payload.get('drawing_reference',''),'外购图纸版次',200,value=='outsource'),
            evidence=work.text_field(payload.get('evidence') or '本单拆图员确认','依据',400,True))
        return
    ids=payload.get('parts')
    if (not isinstance(ids,list) or not ids or any(type(n) is not int for n in ids) or
            len(set(ids))!=len(ids)):
        abort(400,'请选择本版需要处理的零件。')
    parts={p['n']:p for p in job['parts']}
    q=next((q for q in job['intake']['questions'] if q['id']==which),None)
    if q:
        kind=q['kind']
        allowed=q.get('compatible_parts',q['parts'])
    elif which in ('revise:material','revise:supply','revise:operations'):
        kind=which.split(':')[1]
        allowed=[n for n,p in parts.items() if kind=='supply' or p['classification']!='buy']
        q={}
    else:
        abort(409,'问题或关联工位已更新，请使用当前清单。')
    if not set(ids).issubset(allowed):
        abort(400,'选择范围与本题不符。')
    value=payload.get('value')
    require_source=kind in ('hardware','bend') or (kind=='recipe' and value=='apply') or (
        kind=='punch_site' and (value=='skip' or str(value).startswith('tool:')))
    evidence=work.text_field(payload.get('evidence',''),'工艺依据',400,require_source)
    if not evidence:
        evidence='本单拆图员确认'
    if kind not in ('material','operations','supply','bend','hardware','recipe','punch_site'):
        abort(400,'请在对应零件的工艺编辑器中定位并保存工序。')
    for number in ids:
        p=parts[number]
        if p.get('forming_parent',number)!=number or (p.get('forming_stock_edited') and kind not in ('material','bend','operations')):
            abort(409,'此项会改写原件的加工决定，请在「拆缝与折弯」恢复原板后定位，再应用拆缝。')
        n=str(number)
        d=config['decisions'].setdefault(n,{})
        edit=config['part_edits'].get(n,{})
        if kind=='material':
            material=work.text_field(value,'材料',100,True)
            set_material(config,p,material,evidence)
        elif kind=='supply':
            if not isinstance(value,str) or value not in SUPPLY:
                abort(400,'请选择有效的供货方式。')
            if value!='make':
                if any(edit.get(k) for k in ('contours','local_edges','native_unfold','hole_diameters','processes','bend_extents','excluded_inner_contours')) or any(
                        r['kind']!='manual' for r in config.get('requirements',{}).get(n,[])):
                    abort(409,'该件已有加工内容，请先核对并移除应撤销的工序或要求。')
                model=work.text_field(payload.get('model') or p.get('supply_name') or p['part_name'],'采购型号或图号',140,True)
                drawing=work.text_field(payload.get('drawing_reference',''),'外购交付图纸和版次',200,value=='outsource')
                unit=p.get('supply_unit')
                unit_mode=payload.get('unit_mode','component' if p.get('supply_candidate') else 'separate')
                if unit_mode not in ('component','separate'):
                    abort(400,'请选择采购数量口径。')
                if unit_mode=='component' and unit:
                    for other in parts.values():
                        if other['n'] in ids or other.get('supply_unit')!=unit:
                            continue
                        existing=config['decisions'].get(str(other['n']),{})
                        if (other['classification']!='buy' or existing.get('model')!=model or
                                existing.get('supply')!=value or existing.get('drawing_reference','')!=drawing):
                            abort(400,'同一采购组件含多个实体，请选齐该装配位置再登记。')
                config['part_edits'][n]=work.part_edit({**edit,'classification':'buy','part_name':model,'evidence':evidence})
                d.update(model=model,drawing_reference=drawing,unit_mode=unit_mode)
            elif edit.get('classification')=='buy':
                config['part_edits'][n]=work.part_edit(dict(classification='make',part_name=p.get('definition_name') or p['part_name'],
                    per_set=edit.get('per_set',1),evidence=evidence))
                d.pop('model',None)
                d.pop('drawing_reference',None)
            d.update(supply=value,supply_source=evidence)
        elif kind=='operations':
            if not isinstance(value,list) or any(not isinstance(v,str) or v not in OPS for v in value):
                abort(400,'请选择压铆、数冲、打标，或明确选择无附加工序。')
            existing={op['kind'] for op in edit.get('processes',[]) if op['kind'] in OPS}
            if existing-set(value):
                abort(409,'该件已有对应工序，请核对已有加工内容后再更改范围。')
            if 'press' in value and 'press' not in d.get('operations',[]):
                d.pop('hardware_skips',None)
            d.update(operations=sorted(set(value)),operation_source=evidence)
        elif kind=='bend':
            if config.get('process_template'):
                abort(409,'所选工艺模板已冻结。请核对模板的板厚、内半径和折弯转角。')
            amount=work.number(value,'每道折弯扣除 mm',True)
            r,t=q['radius'],q['thickness']
            angle = q.get('angle', RIGHT_ANGLE)
            if deduction_allowance(r, t, angle, amount) is None:
                abort(400,deduction_range_error(r,t,angle,amount))
            row=dict(material=p['material'],thickness=t,radius=r,angle=angle,deduction=amount,flat=False,single_bend=False,
                     approved=True,order_override=True,source=evidence)
            keep=[x for x in d.get('bend_rules',[]) if (x['material'],x['thickness'],x['radius'],
                  x.get('angle', RIGHT_ANGLE))!=(p['material'],t,r,angle)]
            d['bend_rules']=keep+[row]
        elif kind=='recipe':
            if value not in [choice['value'] for choice in q['options']]:
                abort(400,'该工艺尚未满足当前图纸和适用条件。')
            if 'undo_hardware' in q:
                key=q['undo_hardware']
                undo_change(config,n,key)
                d['hardware']={unit:item for unit,item in d['hardware'].items() if item.get('group',unit)!=key}
                continue
            recipe=next(r for r in recipes_for(digest) if r['id']==q['recipe'])
            answer=dict(choice=value,source=evidence)
            if value=='apply':
                result=evaluate_recipe(recipe,_detail(folder,p),config,answer=answer)
                if result['state']!='ready':
                    abort(409,result['reason'])
                save_recipe(config,n,recipe,result,answer)
            else:
                undo_change(config,n,recipe['id'])
            d.setdefault('recipes',{})[recipe['id']]=answer
        elif kind=='hardware':
            if value=='skip':
                skipped=d.setdefault('hardware_skips',{})
                for link in q['links']:
                    skipped[link['unit']]=dict(witness=work.digest(link),source=evidence)
            else:
                apply_hardware(config,p,d,q,value,payload,evidence)
        elif kind=='punch_site':
            apply_punch(config,p,d,q,value,payload,evidence)


def apply_punch(config,part,decision,q,value,payload,source):
    from intake_punch import place_tool
    if value not in [o['value'] for o in q['options']]:
        abort(400,'请选当前工位适用的数冲做法。')
    selected=payload.get('site_ids',q['site_ids'])
    if not isinstance(selected,list) or not selected or any(s not in q['site_ids'] for s in selected):
        abort(400,'请选择本组实际工位。')
    n=str(part['n'])
    old=copy.deepcopy(config['part_edits'].get(n,{}))
    checks=copy.deepcopy(config.get('requirements',{}).get(n,[]))
    edit=copy.deepcopy(old)
    decisions=decision.setdefault('punch_sites',{})
    for site in part['punch_sites']:
        if site['id'] not in selected:
            continue
        decisions[site['id']]=dict(choice=value,source=source)
        if value in ('skip','manual'):
            continue
        guide=config['guides'][int(value[5:])]
        direction=work.text_field(payload.get('direction',''),'数冲凸向',60,True)
        rotation=math.radians(work.number(payload.get('rotation',0),'旋转角度'))
        vx,vy=site.get('flat_direction') or [1,0]
        c,s=math.cos(rotation),math.sin(rotation)
        pose=dict(source=source,center=site['flat_center'],direction=[vx*c-vy*s,vx*s+vy*c])
        if payload.get('exclude_cut') is True:
            if not site.get('inner_contour'):
                abort(400,'该工位尚无唯一对应的切割内圈。')
            pose['exclude_contour']=site['inner_contour']
        tool=dict(name=guide['name'],length=guide['length'],width=guide.get('width'),
                  shape='axis' if guide['tool_shape']=='line' else 'rectangle',source=guide['source'])
        try:
            placed=place_tool(site,tool=tool,confirmation=pose)
        except ValueError as exc:
            abort(400,str(exc))
        for op in placed['processes']:
            op.update(tool=guide['name'],direction=direction,site_id=site['id'])
        edit.setdefault('processes',[]).extend(placed['processes'])
        if placed['excluded_inner_contours']:
            edit['excluded_inner_contours']=sorted(set(edit.get('excluded_inner_contours',[]))|set(placed['excluded_inner_contours']))
        decisions[site['id']].update(tool=guide['name'],direction=direction,tool_source=guide['source'])
    if value!='skip':
        decision['operations']=sorted(set(decision.get('operations',[]))|{'punch'})
        decision['operation_source']=source
    if value not in ('skip','manual'):
        edit['evidence']=edit.get('evidence') or source
        config['part_edits'][n]=work.part_edit(edit,prior=edit)
        # A closed-loop count and endpoint check spans the part's entire PUNCH layer.
        if any(r['kind']=='punch' and r['label']!='本件已配数冲工位' for r in checks):
            abort(409,'已有本单数冲核对要求，请先核对工位范围。')
        layer=[op for op in edit['processes'] if op['kind']=='punch']
        segments=[[op[k] for k in ('x','y','x2','y2')] for op in layer if op.get('geometry','line')=='line']
        arcs=[[op[k] for k in ('x','y','radius','start_angle','end_angle')] for op in layer if op.get('geometry')=='arc']
        req=dict(kind='punch',label='本件已配数冲工位',source=source,count=len(layer),segments=segments,arcs=arcs)
        config.setdefault('requirements',{})[n]=drawing_checks.requirements([*[r for r in checks if r['kind']!='punch'],req])
        remember_change(config,n,selected[0],old,checks)


def apply_hardware(config, part, decision, question, value, payload, source):
    if isinstance(value,str) and value.startswith('spec:'):
        if value not in {o['value'] for o in question['options']}:
            abort(400,'该规格不适用于当前材料和型号。')
        guide=config['guides'][int(value[5:])]
        diameter=guide['diameter']
    else:
        diameter=work.number(value,'安装底孔直径 mm',True)
    side=work.text_field(payload.get('face',''),'压入面',60,True)
    n=str(part['n'])
    old=copy.deepcopy(config['part_edits'].get(n,{}))
    edit=copy.deepcopy(old)
    processes=edit.setdefault('processes',[])
    changes=edit.setdefault('hole_diameters',{})
    for link in question['links']:
        if link['hole_id'] in changes and not math.isclose(changes[link['hole_id']],diameter):
            abort(409,'该孔已有其他孔径依据，请在零件编辑器中核实。')
        changes[link['hole_id']]=diameter
        x,y,z=link['point']
        axis=max(range(3),key=lambda k:abs(link['normal'][k]))
        view,xy=[('right',(y,z)),('front',(x,z)),('top',(x,y))][axis]
        processes.append(dict(kind='press',model=link['model'],face=side,hole_id=link['hole_id'],label=f"{link['model']} · {side} · {link['hole_id']}",
                              view=view,x=xy[0],y=xy[1]))
        decision.setdefault('hardware',{})[link['unit']]=dict(group=question['links'][0]['unit'],hole=link['hole_id'],model=link['model'],diameter=diameter,
                                                              material=part['material'],face=side,source=source)
        for m in link['fitting_parts']:
            key=str(m)
            fitted=config['decisions'].setdefault(key,{})
            if fitted.get('supply') not in ('buy',None) or (fitted.get('model') and fitted['model']!=link['model']):
                abort(409,'装配五金已有不同的供货决定，请先核实。')
            fitting_edit=config['part_edits'].get(key,{})
            config['part_edits'][key]=work.part_edit({**fitting_edit,'classification':'buy','part_name':link['model'],'evidence':source})
            fitted.update(supply='buy',model=link['model'],supply_source=source)
    edit['evidence']=edit.get('evidence') or source
    config['part_edits'][n]=work.part_edit(edit,prior=edit)
    rows=config.setdefault('requirements',{}).get(n,[])
    req=dict(kind='hole',label=question['model']+' 安装底孔',count=len(question['hole_ids']),
             hole_ids=question['hole_ids'],diameter=diameter,source=source)
    config['requirements'][n]=drawing_checks.requirements([*rows,req])
    remember_change(config,n,question['links'][0]['unit'],old,copy.deepcopy(rows))
