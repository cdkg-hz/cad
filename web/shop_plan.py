"""Order-scoped machining instructions and append-only first-article measurements."""
from contextlib import closing
from copy import deepcopy
from decimal import Decimal
import io
import json
import math
import re
import uuid
import zipfile

from flask import abort, jsonify, request, send_file

import drawing_workflow
from intake_parts import source_unit
import work_orders as work


SCHEMA = """
CREATE TABLE IF NOT EXISTS shop_articles (
 id INTEGER PRIMARY KEY, job TEXT NOT NULL, part INTEGER NOT NULL, edition TEXT NOT NULL,
 run TEXT NOT NULL, created TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
 record TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS shop_article_part ON shop_articles(job,part,edition,id);
"""
LABELS = dict(tap='攻牙', countersink='锥形沉孔', counterbore='柱形沉孔', weld='焊接', finish='表面处理', dimension='关键尺寸')
BORES = {'tap','countersink','counterbore'}
EMPTY = dict(number='', revision='', source='', require_first_article=False, operations=[])
CONTACT_IDENTITY = ('occurrence_key','definition_id','sub_solid','placement')
CONTACT_STALE = '焊接接触边须按本版展开图和装配核对。请在后工序中移除或重选无法核实的接触边。'


def number(value, label, *, minimum=None, positive=False):
    if (isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value)
            or abs(value)>1e7 or minimum is not None and value<minimum or positive and value<=0):
        abort(422, f'请核对{label}的数值。')
    return value


def text(row, key, label, limit, required=True):
    result=' '.join(work.text_field(row.get(key,''),label,limit,required).splitlines())
    if any(ord(c)<32 for c in result):
        abort(422, f'{label}含有无法写入图表的控制字符。')
    return result


def bool_field(row,key):
    if not isinstance(row.get(key),bool):
        abort(422,'请明确选择工序或首件状态。')
    return row[key]


def locations(row,part,detail):
    view=row.get('view','flat')
    if view=='flat' and part.get('size'):
        origin,size=(0,0),part['size']
    else:
        actual=next((v for v in detail.get('views',[]) if v['name']==view),None)
        if not actual:
            abort(422,'所选视图尚无有效几何。')
        origin,size=actual['origin'],actual['size']
    points=row.get('points')
    if not isinstance(points,list) or len(points)!=2:
        abort(422,'请在同一视图选择两个端点。')
    for p in points:
        if not isinstance(p,list) or len(p)!=2:
            abort(422,'工艺位置需要二维坐标。')
        for i,val in enumerate(p):
            number(val,'位置')
            if val<origin[i]-.01 or val>origin[i]+size[i]+.01:
                abort(422,'端点超出所选视图的范围，请核实坐标基准。')
    if math.dist(*points)<.0001:
        abort(422,'两个端点重合。')
    return dict(view=view,points=points)


def weld_contact(row, part, detail):
    if not isinstance(row,dict):
        abort(422,'焊接接触边格式无效。')
    keys={key:text(row,key,'接触边位置',160,required=key!='family') for key in ('id','group','family')}
    member=row.get('member')
    if type(member) is not int or member<=0:
        abort(422,'接触边缺少有效的装配实体编号。')
    loc=locations(dict(view='flat',points=row.get('points')),part,detail)
    return dict(**keys,member=member,points=loc['points'])


def contact_context(part, parts_by_number, cfg, members):
    """A cheap witness for the run geometry and the assembly members that produced a group."""
    def identity(row):
        return [row.get(k) for k in CONTACT_IDENTITY]

    def member_context(number):
        row=parts_by_number.get(number,{})
        supply=cfg.get('decisions',{}).get(str(number),{}).get('supply') or source_unit(row)[0]
        edited=cfg.get('part_edits',{}).get(str(number),{}).get('classification')
        eligible=supply not in ('buy','outsource') and edited!='buy'
        native_frame=row.get('contact_native_frame',row.get('kind')=='原生展开')
        return [number,identity(row),bool(row),eligible,native_frame]

    proof=part.get('dxf_validation') or {}
    host=[identity(part),part.get('contact_basis') or part.get('batch_basis'),part.get('forming_stock_edited'),
          part.get('forming_parent'),part.get('source_n'),proof.get('passed')]
    return work.digest([1,host,[member_context(n) for n in sorted(set(members))]])


def weld_contexts(plan, part, parts_by_number, cfg):
    return {op['id']:contact_context(part,parts_by_number,cfg,[line['member'] for line in op['contacts']])
            for op in plan['operations'] if op.get('kind')=='weld' and op.get('contacts')}


def normalize(plan,part,detail,cfg,*,catalog=None,parts_by_number=None):
    if not isinstance(plan,dict):
        abort(400,'请提交本件的工艺方案。')
    out=dict(number=text(plan,'number','工程图号',120),revision=text(plan,'revision','工程图版次',80),
             source=text(plan,'source','图纸或工艺依据',400),require_first_article=bool_field(plan,'require_first_article'))
    rows=plan.get('operations')
    if not isinstance(rows,list) or len(rows)>160 or out['require_first_article'] and not rows:
        abort(422,'需首件检验时至少登记一道工序，每件最多 160 道。')
    known={h['id']:h for h in detail.get('hole_features',[])}
    n=str(part['n'])
    previous=cfg.get('shop_plans',{}).get(n,{})
    prior_plan=previous.get('plan',EMPTY)
    prior_witnesses=previous.get('weld_contexts',{})
    contexts=weld_contexts(prior_plan,part,parts_by_number or {},cfg)
    previous_welds={op['id']:{line['id']:line for line in op['contacts']}
                    for op in prior_plan['operations'] if op['id'] in contexts and contexts[op['id']]==prior_witnesses.get(op['id'])}
    weld_catalog=None
    assigned_contacts=set()
    seen=set()
    targets={}
    choices=set()
    out['operations']=[]
    for row in rows:
        if not isinstance(row,dict):
            abort(422,'工序格式无效。')
        hid=row.get('id')
        kind=row.get('kind')
        if not isinstance(hid,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',hid) or hid in seen or not isinstance(kind,str) or kind not in LABELS:
            abort(422,'工序编号重复或工序类型无效。')
        seen.add(hid)
        op=dict(id=hid,kind=kind)
        if kind!='dimension':
            op['face']=text(row,'face','加工面',80)
        if kind in BORES:
            selected=row.get('holes')
            if (not isinstance(selected,list) or not selected or
                    any(not isinstance(h,str) or h not in known for h in selected) or len(set(selected))!=len(selected)):
                abort(422,'请选择本版展开图中可唯一定位的圆孔。')
            d=number(row.get('base_diameter_mm'),'下料底孔直径',positive=True)
            if abs(d-round(d,4))>1e-9:
                abort(422,'底孔直径最多保留四位小数。')
            op.update(holes=selected,base_diameter_mm=d,centers={h:[known[h]['x'],known[h]['y']] for h in selected})
            for h in selected:
                key=(h,'tap' if kind=='tap' else 'recess',op['face'] if kind!='tap' else '')
                if key in choices or h in targets and targets[h]!=d:
                    abort(422,'同一孔的底孔尺寸或重复的同面加工要求有冲突。')
                choices.add(key)
                targets[h]=d
            if kind=='tap':
                op.update(thread=text(row,'thread','螺纹规格',80),pitch_mm=number(row.get('pitch_mm'),'螺距',positive=True),
                          through=bool_field(row,'through'))
                if not op['through']:
                    op['depth_mm']=number(row.get('depth_mm'),'有效牙深',positive=True)
            else:
                op['diameter_mm']=number(row.get('diameter_mm'),'沉孔口径',positive=True)
                if op['diameter_mm']<=d:
                    abort(422,'沉孔口径须大于底孔。')
                if kind=='countersink':
                    op['angle_deg']=number(row.get('angle_deg'),'锥角',positive=True)
                    if op['angle_deg']>=180:
                        abort(422,'锥角须小于 180°。')
                else:
                    op['depth_mm']=number(row.get('depth_mm'),'沉台深度',positive=True)
        if kind=='weld' and 'contacts' in row:
            contacts=row['contacts']
            if row.get('view','flat')!='flat' or not isinstance(contacts,list) or not 1<=len(contacts)<=256:
                abort(422,'请在展开图选取 1 至 256 条焊接接触边。')
            selected=[]
            for item in contacts:
                line=weld_contact(item,part,detail)
                ident=line['id']
                if ident in assigned_contacts:
                    abort(422,'同一装配接触边只能登记在一道焊接工序。')
                if previous_welds.get(hid,{}).get(ident)!=line:
                    if weld_catalog is None:
                        result=catalog() if catalog else {}
                        weld_catalog={str(candidate['id']): candidate for candidate in result.get('contacts',[])}
                    candidate=weld_catalog.get(ident)
                    if not candidate or line!=weld_contact(candidate,part,detail):
                        abort(422,'所选接触边已变化或无法在本版装配中核实，请重新选取。')
                selected.append(line)
                assigned_contacts.add(ident)
            op.update(view='flat',contacts=sorted(selected,key=lambda line:(line['member'],line['id'])))
        elif kind in ('weld','dimension') or kind=='finish' and row.get('points'):
            op.update(locations(row,part,detail))
        if kind=='weld':
            op.update(method=text(row,'method','焊接方法',100),requirement=text(row,'requirement','焊缝要求',400))
        if kind=='finish':
            op.update(treatment=text(row,'treatment','处理方式',100),requirement=text(row,'requirement','处理要求',400))
        if kind=='dimension':
            axis=row.get('axis','aligned')
            if axis not in ('aligned','x','y') or row.get('unit','mm')!='mm':
                abort(422,'请选择毫米和有效的测量方向。')
            op.update(label=text(row,'label','尺寸名称',140),axis=axis,unit='mm',
                      nominal=number(row.get('nominal'),'公称尺寸',positive=True),
                      minus=number(row.get('minus'),'下偏差幅值',minimum=0),
                      plus=number(row.get('plus'),'上偏差幅值',minimum=0))
            a,b=op['points']
            op['drawing_mm']=math.dist(a,b) if axis=='aligned' else abs(b['xy'.index(axis)]-a['xy'.index(axis)])
        out['operations'].append(op)
    mandatory=dict(cfg.get('drawing_workflow',{}).get(n,{}).get('hole_diameters',{}))
    for rule in cfg.get('requirements',{}).get(n,[]):
        if rule.get('kind')=='hole':
            for h in rule.get('hole_ids',[]):
                if h in targets and abs(rule['diameter']-targets[h])>.0001:
                    abort(409,'底孔尺寸与本件已登记的孔径要求冲突。')
    if any(h in mandatory and abs(mandatory[h]-d)>.0001 for h,d in targets.items()):
        abort(409,'底孔尺寸与本件已确认的图纸工艺冲突。')
    return out,targets


def describe(op):
    k=op['kind']
    if k in BORES:
        tail=(f"{op['thread']} P{op['pitch_mm']:g} "+('通牙' if op['through'] else f"牙深 {op['depth_mm']:g} mm")
              if k=='tap' else f"Ø{op['diameter_mm']:g} "+(f"{op['angle_deg']:g}°" if k=='countersink' else f"深 {op['depth_mm']:g} mm"))
        return f"{LABELS[k]} {tail} · 底孔 Ø{op['base_diameter_mm']:g} · {op['face']}"
    if k=='dimension':
        return f"{op['label']} {op['nominal']:g} +{op['plus']:g}/-{op['minus']:g} mm"
    parts=[op.get('method') or op['treatment'],op['face'],op['requirement']]
    if op.get('contacts'):
        parts.append(f"{len(op['contacts'])} 条接触边")
    return ' · '.join(parts)


def limits(op):
    n,m,p=(Decimal(str(op[k])) for k in ('nominal','minus','plus'))
    return float(n-m),float(n+p)


def inspection(plan):
    rows=[]
    for op in plan['operations']:
        label=describe(op)
        if op['kind']=='dimension':
            lo,hi=limits(op)
            rows.append(dict(id=op['id'],operation=op['id'],label=label,kind='numeric',unit='mm',nominal=op['nominal'],lower=lo,upper=hi))
        else:
            for h in op.get('holes',[None]):
                ident=op['id']+('.'+h if h else '')
                if h:
                    for key,name,unit in [('base_diameter_mm','底孔直径','mm'),('diameter_mm','沉孔口径','mm'),
                                          ('angle_deg','锥角','°'),('depth_mm','牙深' if op['kind']=='tap' else '沉台深度','mm')]:
                        if key in op:
                            rows.append(dict(id=ident+'.'+key,operation=op['id'],hole=h,label=f'{h} · {name}',kind='numeric',
                                             unit=unit,nominal=op[key],lower=None,upper=None,requirement='记录实测值，按图纸或检具判定本孔'))
                rows.append(dict(id=ident,operation=op['id'],hole=h,label=label+(f' · {h}' if h else ''),kind='visual',
                                 requirement='按图或检具核实加工结果',unit='',nominal=None,lower=None,upper=None))
    return rows


def binding(db,job,part,cfg):
    n=str(part['n'])
    doc=db.execute('SELECT id,sha256 FROM order_drawings WHERE job=? AND part=? AND active=1',(job['id'],part['n'])).fetchone()
    return work.digest([job['digest'],drawing_workflow.binding_context(part,cfg),list(doc) if doc else None,
                        drawing_workflow.attachments_for_rule(db,job['id'],part['n']),cfg.get('acceptance',{}).get(n),
                        cfg.get('part_edits',{}).get(n,{}),cfg.get('requirements',{}).get(n,[]),
                        cfg.get('drawing_workflow',{}).get(n)]+([part.get('geometry_signature'),
                        part.get('forming_offset_mm'),part.get('forming_index')] if part.get('forming_stock_edited') else []))


def geometry_problem(saved,part):
    plan=saved['plan']
    proof=part.get('dxf_validation') or {}
    facts=proof.get('drawing_facts')
    centers=proof.get('measured',{}).get('circle_features_mm',[])
    for op in plan['operations']:
        if op['kind'] in BORES:
            for h,xy in op['centers'].items():
                if (not facts or abs(facts[0].get(h,-1)-op['base_diameter_mm'])>.01 or
                        sum(math.dist(c['center_mm'],xy)<=.01 and abs(c['diameter_mm']-op['base_diameter_mm'])<=.01 for c in centers)!=1):
                    return f'{h} 的孔位或底孔直径未通过本版切割 DXF 回读，请核对。'
        if op['kind']=='dimension':
            low,high=limits(op)
            if not low-1e-8<=op['drawing_mm']<=high+1e-8:
                return f"{op['label']} 图上两点间距 {op['drawing_mm']:g} mm 超出所填公差，请核对标注。"
    return ''


def entries(db,job,n,edition=None):
    sql='SELECT * FROM shop_articles WHERE job=? AND part=?'
    args=[job,n]
    if edition is not None:
        sql+=' AND edition=?'
        args.append(edition)
    return [dict(json.loads(row['record']),run=row['run'],version=row['edition'],created=row['created'],id=row['id'])
            for row in db.execute(sql+' ORDER BY id DESC',args)]


def decorate(db, job, part, cfg, *, parts_by_number=None):
    saved=cfg.get('shop_plans',{}).get(str(part['n']))
    if not saved:
        expected=cfg.get('expected_shop_plans',{}).get(str(part['n']))
        if expected:
            part['shop_problem']=f"上次签发含 {expected['number']} {expected['revision']} 后工序，请在本单重新核实。"
        return
    plan=saved['plan']
    rows=entries(db,job['id'],part['n'],saved['edition'])
    stale_weld=weld_contexts(plan,part,parts_by_number or {},cfg)!=saved.get('weld_contexts',{})
    problem=(CONTACT_STALE if stale_weld else
             '材料、图纸或零件几何条件已变更，请在后工序中核对并保存新版。'
             if saved['binding']!=binding(db,job,part,cfg) else geometry_problem(saved,part))
    physical=next((r for r in rows if not r['trial']),None)
    hold=('本件实物首件有不合格项。' if physical and physical['status']=='fail' else
          '本件实物首件检验尚未填完。' if physical and physical['status']=='pending' else
          '本件须完成实物首件检验。' if plan['require_first_article'] and (not physical or physical['status']!='pass') else '')
    part.update(shop_plan=plan,shop_edition=saved['edition'],shop_problem=problem,shop_hold=hold,
                shop_inspection=inspection(plan),shop_article=rows[0] if rows else None,shop_physical=physical)


def register(app,connect,mutex,one,present,folder,schedule,*,batch_catalog=None):
    base='/api/jobs/<job_id>/parts/<int:n>/shop-plan'

    def current(db,job_id,n,run=None):
        job=one(db,'jobs',job_id)
        if job['state']!='done' or run is not None and run!=job['run']:
            abort(409,'计算版本已变化，请刷新工单。')
        info=present(db,job,geometry=False)
        if info['stale'] or info['needs_upgrade'] or not info['source_integrity_verified']:
            abort(409,'请先用当前版本重算并核实原 STEP。')
        part=next((p for p in info['parts'] if p['n']==n),None)
        if not part or part['classification']!='make':
            abort(409,'请选择本工单的自制件。')
        path=folder(job)/f'{n}-detail.json'
        detail=json.loads(path.read_bytes()) if path.is_file() else {}
        cfg=json.loads(job['config'])
        version=work.digest([job['run'],binding(db,job,part,cfg),part.get('shop_edition'),(part.get('shop_article') or {}).get('id')])
        return job,info,part,cfg,detail,version

    @app.get(base)
    def get_shop_plan(job_id,n):
        with mutex,closing(connect()) as db:
            job,_,p,cfg,detail,v=current(db,job_id,n,request.args.get('run'))
            return jsonify(run=job['run'],version=v,plan=p.get('shop_plan',EMPTY),holes=detail.get('hole_features',[]),
                           outline=detail.get('preview',[]),views=detail.get('views',[]),inspection=p.get('shop_inspection',[]),
                           article=p.get('shop_article'),history=entries(db,job_id,n),problem=p.get('shop_problem',''),
                           hold=p.get('shop_hold',''),edition=p.get('shop_edition'))

    def validate(v,data):
        if data.get('version')!=v:
            abort(409,'资料或首件记录已更新，请刷新后再操作。')

    @app.put(base)
    def put_shop_plan(job_id,n):
        data=request.get_json()
        if not isinstance(data,dict):
            abort(400,'工艺方案格式无效。')
        with mutex,closing(connect()) as db:
            job,info,part,cfg,detail,v=current(db,job_id,n,data.get('run',''))
            validate(v,data)
        parts_by_number={p['n']:p for p in info['parts']}
        def catalog():
            if (not part.get('size') or part.get('forming_parent',n)!=n or part.get('forming_stock_edited')
                    or part.get('failure_code') or part.get('dxf_validation_problem')):
                abort(409,'请在有效的原始板件展开图中选取装配接触边。')
            return batch_catalog(job,n,cfg,folder(job)) if batch_catalog else {}
        plan,targets=normalize(data.get('plan'),part,detail,cfg,catalog=catalog,parts_by_number=parts_by_number)
        with mutex,closing(connect()) as db:
            live,_,_,_,_,new_version=current(db,job_id,n,job['run'])
            validate(new_version,data)
            if live['config']!=job['config']:
                abort(409,'工单设置已变化，请刷新后重新选择。')
            key=str(n)
            doc=db.execute('SELECT number,revision FROM order_drawings WHERE job=? AND part=? AND active=1',(job_id,n)).fetchone()
            spec=cfg.get('acceptance',{}).get(key)
            if doc and (doc['number'],doc['revision'])!=(plan['number'],plan['revision']) or spec and (spec['drawing'],spec['drawing_revision'])!=(plan['number'],plan['revision']):
                abort(409,'工艺图号或版次与本件当前有效依据不符。')
            store=cfg.setdefault('shop_plans',{})
            old=store.get(key,{})
            if plan==old.get('plan') and not part.get('shop_problem'):
                return jsonify(ok=True,run=job['run'])
            edit=deepcopy(cfg['part_edits'].get(key,{}))
            before=dict(edit.get('hole_diameters',{}))
            holes=dict(before)
            drawing=cfg.get('drawing_workflow',{}).get(key,{})
            for h,d in old.get('owned',{}).items():
                if holes.get(h)==d:
                    if h not in targets and drawing.get('hole_diameters',{}).get(h)==d:
                        # The independently approved drawing now owns the edit.
                        if drawing['prior_holes'].get(h)==d:
                            if h in old['prior']:
                                drawing['prior_holes'][h]=old['prior'][h]
                            else:
                                drawing['prior_holes'].pop(h)
                        continue
                    if h in old['prior']:
                        holes[h]=old['prior'][h]
                    else:
                        holes.pop(h)
            prior={h:holes[h] for h in targets if h in holes}
            original={h['id']:h.get('original_diameter',h['diameter']) for h in detail.get('hole_features',[])}
            owned={h:d for h,d in targets.items() if holes.get(h,original[h])!=d}
            holes.update(owned)
            if holes!=before:
                if part.get('forming_stock_edited'):
                    abort(409,'此后工序会改底孔。请在「拆缝与折弯」恢复原板后改孔，再应用拆缝。')
                edit['hole_diameters']=holes
                cfg['part_edits'][key]=edit
            store[key]=dict(plan=plan,edition=uuid.uuid4().hex,owned=owned,prior=prior,binding=binding(db,job,part,cfg),
                            weld_contexts=weld_contexts(plan,part,parts_by_number,cfg))
            run=schedule(db,live,cfg,reuse=folder(live) if holes==before else None)
            return jsonify(ok=True,run=run)

    @app.post(base+'/article')
    def post_shop_article(job_id,n):
        data=request.get_json()
        if not isinstance(data,dict):
            abort(400,'请提交首件记录。')
        with mutex,closing(connect()) as db:
            job,_,p,_,_,v=current(db,job_id,n,data.get('run',''))
            validate(v,data)
            if not p.get('shop_inspection') or p['shop_problem'] or p.get('dxf_validation_problem'):
                abort(409,p.get('shop_problem') or p.get('dxf_validation_problem') or '请先确认有效工艺及检验项目。')
            rows={r['id']:r for r in p['shop_inspection']}
            values=data.get('values')
            if not isinstance(values,dict) or not values or set(values)-set(rows):
                abort(422,'请填写本版检验项目的实测值或判定。')
            results={}
            for ident,val in values.items():
                r=rows[ident]
                if r['kind']=='numeric':
                    number(val,'实测值',minimum=0)
                    results[ident]=('recorded' if r['lower'] is None else
                                    'pass' if r['lower']<=val<=r['upper'] else 'fail')
                elif val in ('pass','fail'):
                    results[ident]=val
                else:
                    abort(422,'定性检验项目请选择合格或不合格。')
            status='fail' if 'fail' in results.values() else 'pass' if len(results)==len(rows) else 'pending'
            record=dict(inspector=text(data,'inspector','检验人',80),sample=text(data,'sample','样件标识',120),
                        trial=bool_field(data,'trial'),note=text(data,'note','备注',400,False),values=values,
                        status=status,results=results,number=p['shop_plan']['number'],revision=p['shop_plan']['revision'],
                        inspection=list(rows.values()))
            db.execute('INSERT INTO shop_articles(job,part,edition,run,record) VALUES(?,?,?,?,?)',
                       (job_id,n,p['shop_edition'],job['run'],json.dumps(record,ensure_ascii=False)))
            return jsonify(ok=True,status=status)

    @app.get(base+'/download')
    def download_shop_plan(job_id,n):
        import shop_plan_export
        with mutex,closing(connect()) as db:
            job,info,p,_,_,v=current(db,job_id,n,request.args.get('run',''))
            validate(v,request.args)
            if not p.get('shop_plan'):
                abort(409,'请先保存本件工艺。')
            output=io.BytesIO()
            with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as archive:
                shop_plan_export.write_review(archive,'',info,p,folder(job))
            output.seek(0)
            return send_file(output,as_attachment=True,mimetype='application/zip',download_name=f'零件{n:03d}_工艺与首件核对稿.zip')
