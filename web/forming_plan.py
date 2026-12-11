"""Versioned seam, hem and bending decisions for one source body in an order."""
from contextlib import closing
from copy import deepcopy
from functools import lru_cache
import hashlib
import io
import json
import math
import tempfile
import uuid
import zipfile
from pathlib import Path

import ezdxf
from flask import abort,jsonify,request,send_file
from shapely.geometry import Polygon

import forming_parts as fp
import work_orders as work


EMPTY=dict(number='',revision='',source='',seams=[],hems=[],sequence=[],added_bends=[],order_source='',
           setup_source='',setup_verified=False,brake={},assembly=dict(status='unverified',source='',parts=[]))


def number(val,label,*,low=0,high=20000,optional=False):
    if optional and val in ('',None):
        return None
    if type(val) not in (int,float) or not low<=val<=high or not math.isfinite(val):
        raise ValueError(f'请核对{label}。')
    return float(val)


def endpoints(row):
    pts=row.get('points')
    if not isinstance(pts,list) or len(pts)!=2 or any(not isinstance(p,list) or len(p)!=2 for p in pts):
        raise ValueError('请指定同一张展开图上的两个端点。')
    pts=[[number(v,'位置',low=-20000) for v in p] for p in pts]
    if math.dist(*pts)<=fp.EPS:
        raise ValueError('两个端点过于接近。')
    return pts


def rows(plan,key,limit):
    val=plan.get(key,[])
    if not isinstance(val,list) or len(val)>limit or any(not isinstance(x,dict) for x in val):
        raise ValueError('工序条目格式或数量无效。')
    return val


def field(row,key,limit=400):
    return work.text_field(row.get(key,'') or '',key,limit)


def choice(row,key,allowed,default=None):
    val=row.get(key,default)
    if val not in allowed:
        raise ValueError(f'{key} 选择无效。')
    return val


def normalize(plan):
    if not isinstance(plan,dict):
        raise ValueError('请提交本件拆缝与折弯方案。')
    p=dict(number=field(plan,'number',120),revision=field(plan,'revision',80),source=field(plan,'source'),
           order_source=field(plan,'order_source'),setup_source=field(plan,'setup_source'),setup_verified=plan.get('setup_verified') is True)
    p['seams']=[dict(points=endpoints(s),gap_mm=number(s.get('gap_mm') or 0,'拼缝间隙',high=500)) for s in rows(plan,'seams',24)]
    p['added_bends']=[dict(points=endpoints(b),angle=number(b.get('angle'),'折弯角',low=.01,high=180),
                          radius=number(b.get('radius'),'内半径'),direction=choice(b,'direction',('UP','DOWN')),
                          allowance_mm=number(b.get('allowance_mm'),'展开弧长',low=.001,optional=True),
                          parameter_source=field(b,'parameter_source'))
                      for b in rows(plan,'added_bends',96)]
    p['hems']=[]
    for h in rows(plan,'hems',96):
        p['hems'].append(dict(bend=field(h,'bend',30),side=choice(h,'side',('left','right')),
            verified=h.get('verified') is True,datum=field(h,'datum'),source=field(h,'source'),
            value_mode=choice(h,'value_mode',('measured_flat','outside_minus_deduction'),'measured_flat'),
            pre_angle_deg=number(h.get('pre_angle_deg'),'预折角',low=.01,high=179.99,optional=True),
            closed_gap_mm=number(h.get('closed_gap_mm'),'压合间隙',optional=True),
            return_mm=number(h.get('return_mm'),'成形回边外尺寸',low=.001,optional=True),
            deduction_mm=number(h.get('deduction_mm'),'每边压合扣除',optional=True),
            flat_mm=number(h.get('flat_mm'),'折位到割边尺寸',low=.001,optional=True)))
        hem=p['hems'][-1]
        if hem['value_mode']=='outside_minus_deduction':
            hem['flat_mm']=None
            if hem['return_mm'] is not None and hem['deduction_mm'] is not None:
                hem['flat_mm']=number(hem['return_mm']-hem['deduction_mm'],'以所选基准计算的压死边下料回边',low=.001)
    p['sequence']=[dict(id=field(s,'id',30),flip=choice(s,'flip',(True,False),False),
                        moving_side=choice(s,'moving_side',('left','right'),'left')) for s in rows(plan,'sequence',240)]
    ids=[x['id'] for x in p['sequence']]
    if len(set(ids))!=len(ids):
        raise ValueError('折序中同一折位重复。')
    assembly=plan.get('assembly',{})
    if not isinstance(assembly,dict):
        raise ValueError('装配项目格式无效。')
    parts=assembly.get('parts',[])
    if not isinstance(parts,list) or len(parts)>50 or any(type(n)!=int or n<1 for n in parts):
        raise ValueError('请从源装配选择配合实体。')
    p['assembly']=dict(status=choice(assembly,'status',('unverified','collision','checked','independent'),'unverified'),
                       source=field(assembly,'source'),parts=sorted(set(parts)))
    brake=plan.get('brake') or {}
    if not isinstance(brake,dict) or len(json.dumps(brake,ensure_ascii=False,allow_nan=False))>500000:
        raise ValueError('设备刀模资料无效或过大。')
    p['brake']=brake
    return p


@lru_cache(maxsize=32)
def mating(source,sha,n,peers):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from geometry import read_source_solids
    solids,_,_=read_source_solids(source)
    if n in peers or not 1<=n<=len(solids) or any(i>len(solids) for i in peers):
        raise ValueError('配合位置须为不同的原 STEP 实体。')
    results=[]
    for i in peers:
        op=BRepAlgoAPI_Common(solids[n-1],solids[i-1])
        if not op.IsDone():
            raise ValueError('装配实体求交未完成，请核对源模型。')
        props=GProp_GProps()
        BRepGProp.VolumeProperties_s(op.Shape(),props)
        results.append(dict(part=i,overlap_mm3=abs(props.Mass()),center_mm=list(props.CentreOfMass().Coord()) if props.Mass()>1e-8 else None))
    return results


def assess(base,plan,part,cfg,job,path):
    from brake_clearance import evaluate_clearance
    members,bends,issues=fp.build(base,plan)
    if not all(plan[k] for k in ('number','revision','source')):
        issues.append('缺分件图号、版次或本件工艺依据。')
    if any(m['outline']!=base['outline'] for m in members):
        fp.assign_processes(members,cfg['part_edits'].get(str(part['n']),{}).get('processes',[]))
    stations=[dict(m,bends=[dict(b) for b in m['bends']]) for m in members]
    fp.scheduled_bends(stations,plan['sequence'])
    ops={b['id'] for m in stations for b in m['bends']}
    order=[s['id'] for s in plan['sequence']]
    if set(order)!=ops:
        issues.append('折序须逐道覆盖拆缝后仍需加工的折位。同一折位按板坯单独排工步时，每块各选一次。')
    if ops and not plan['order_source']:
        issues.append('缺本件折弯顺序、翻面及靠位的依据。')
    if ops and not (plan['setup_source'] and plan['setup_verified']):
        issues.append('缺轴向刀模端部、夹持、吨位及道间换位的实际工位核查记录。')
    template=cfg.get('process_template') or {}
    expected={'machine':template['machine_id']} if template.get('machine_id') else None
    if ops and template.get('tooling_id') and plan['brake'].get('tooling_set_id')!=template['tooling_id']:
        issues.append(f"工位上下模组合须与本单工艺模板的刀模组 {template['tooling_id']} 一致。")
    for bend in plan['added_bends']:
        if bend['angle']<179.9 and (not bend['parameter_source'] or bend['allowance_mm'] is None):
            issues.append('新增折位缺沿中性层的展开弧长或其工艺依据。')
    brake_reports=[]
    for m in stations:
        if not m['bends']:
            continue
        by_id={b['id']:b for b in m['bends']}
        ordered=[dict(by_id[s['id']],**s) for s in plan['sequence'] if s['id'] in by_id]
        if not ordered or len(ordered)!=len(m['bends']):
            issues.append(f"板坯 {m['index']} 缺完整逐道工位。")
            continue
        spec=deepcopy(plan['brake'])
        if len(members)>1 and isinstance(spec.get('steps'),list):
            spec['steps']=[s for s in spec['steps'] if isinstance(s,dict) and s.get('id') in by_id]
        result=evaluate_clearance(spec,expected_bends=ordered,thickness_mm=base['thickness'],
                                  flat_outline=m['outline'],expected_equipment=expected)
        result['member']=m['index']
        brake_reports.append(result)
        if result['status']!='clear':
            issues.append(f"板坯 {m['index']}（{'、'.join(b['id'] for b in ordered)}）{result['summary']}")
    if ops and not all(isinstance(plan['brake'].get(k),dict) and plan['brake'][k].get('source') for k in ('machine','punch','die')):
        issues.append('缺实际折弯机、上模或下模的有来源截面及行程资料。')
    assembly=plan['assembly']
    pairs=[]
    if assembly['status']=='collision':
        issues.append('已登记装配干涉，须调整配合并复测。')
    elif assembly['status']=='checked' and assembly['parts'] and assembly['source']:
        pairs=mating(str(path),job['digest'],part['n'],tuple(assembly['parts']))
        if any(r['overlap_mm3']>1e-6 for r in pairs):
            issues.append('原 STEP 配合实体验出正体积相交，请核对位置和装配要求。')
        edited=cfg['part_edits'].get(str(part['n']),{})
        if plan['seams'] or plan['hems'] or plan['added_bends'] or any(edited.get(k) for k in ('local_edges','contours','hole_diameters','excluded_inner_contours')):
            issues.append('已测原 STEP 装配；拆缝、修边或压合后的成形实体验证仍缺依据。')
    elif assembly['status']!='independent' or not assembly['source']:
        issues.append('缺配合件定位与装配依据，或独立交付说明。')
    return members,bends,dict(status='blocked' if issues else 'clear',issues=list(dict.fromkeys(issues)),
                  brake=next((r for r in brake_reports if r['status']!='clear'),brake_reports[0] if brake_reports else {}),
                  brake_members=brake_reports,assembly_pairs=pairs,sequence=plan['sequence'])


def bind(job,part,cfg,doc):
    n=str(part.get('forming_parent') or part['n'])
    return work.digest([job['digest'],job['revision'],cfg.get('process_template'),cfg.get('output_profile'),cfg.get('rules'),
                        cfg.get('requirements',{}).get(n),cfg.get('decisions',{}).get(n),cfg.get('part_edits',{}).get(n),
                        cfg.get('materials',{}).get(n),cfg.get('acceptance',{}).get(n),doc])


def decorate(job,part,cfg,doc):
    parent=part.get('forming_parent') or part['n']
    saved=cfg.get('forming_plans',{}).get(str(parent))
    if not saved:
        if (str(parent) in cfg.get('expected_forming',{}) or
            (part.get('has_hem') or any(abs(abs(b['angle'])-180)<.01 for b in part.get('formed_bends',[])))
            and part.get('classification')=='make'):
            part['forming_problem']='本件须在「拆缝与折弯」核实压死边或上版成形工艺及刀模。'
        return
    report=saved['report']
    issues=list(report['issues'])
    plate_limits=cfg.get('acceptance',{}).get(str(part['n']),{})
    if part.get('forming_stock_edited') and plate_limits.get('size_tolerance_mm',1)<.002:
        issues.append('本板坯的尺寸公差小于轮廓处理使用的 0.002 mm 弦差，须补充精度核验。')
    if part.get('forming_error'):
        issues.insert(0,part['forming_error'])
    if saved['context']!=bind(job,part,cfg,doc):
        issues.insert(0,'零件图纸、工单或材料已变化，请重新确认当前成形方案。')
    part.update(forming_report=report,forming_edition=saved['edition'],forming_plan=saved['plan'],
                forming_problem=' '.join(issues))


def register(app,connect,mutex,one,present,folder,schedule):
    base='/api/jobs/<job_id>/parts/<int:n>/forming-plan'

    def current(db,job_id,n):
        job=one(db,'jobs',job_id)
        if job['state']!='done':
            abort(409,'请在计算完成后打开当前零件。')
        info=present(db,job,geometry=False)
        if info['stale'] or info['needs_upgrade'] or not info['source_integrity_verified']:
            abort(409,'工单或源文件已变化，请先重算。')
        p=next((r for r in info['parts'] if r['n']==n),None)
        if not p or p['classification']!='make' or p.get('forming_parent',n)!=n:
            abort(409,'请打开该板坯所属原自制件的拆缝与折弯方案。')
        cfg=json.loads(job['config'])
        saved=cfg.get('forming_plans',{}).get(str(n))
        directory=folder(job)
        path=directory/f'{n}-forming-base.json'
        if saved and path.is_file():
            stock=json.loads(path.read_bytes())
        else:
            detail=directory/f'{n}-detail.json'
            stock=fp.snapshot({**p,**(json.loads(detail.read_bytes()) if detail.is_file() else {})},directory/f'{n}-cut.dxf')
        return job,info,p,cfg,saved,stock

    def active_doc(db,job_id,n):
        row=db.execute('SELECT id,number,revision,sha256 FROM order_drawings WHERE job=? AND part=? AND active=1',(job_id,n)).fetchone()
        return dict(row) if row else None

    def version(job,stock,saved,ctx):
        return work.digest([job['run'],stock['signature'],saved and saved['edition'],ctx])

    @app.get(base)
    def forming_get(job_id,n):
        with mutex,closing(connect()) as db:
            job,info,p,cfg,saved,stock=current(db,job_id,n)
            if request.args.get('run',job['run'])!=job['run']:
                abort(409,'工单已换版，请刷新。')
            doc=active_doc(db,job_id,n)
            ctx=bind(job,p,cfg,doc)
            plan=saved['plan'] if saved else deepcopy(EMPTY)
            if not saved:
                plan['sequence']=[dict(id=b['id'],flip=False,moving_side='left') for b in stock['bends']]
            stale=bool(saved and (saved['context']!=ctx or saved['signature']!=stock['signature']))
            return jsonify(run=job['run'],version=version(job,stock,saved,ctx),plan=plan,**stock,
                           context_stale=stale,exportable=bool(saved and saved['members'] and not stale and not p.get('forming_error')),
                           members=(saved or {}).get('members',[]),report=(saved or {}).get('report',{}),
                           saved=bool(saved),edition=(saved or {}).get('edition'),problem=p.get('forming_problem',''),
                           parts=[dict(n=q['n'],name=q['part_name']) for q in info['parts'] if q['n']!=n and not q.get('source_n')])

    @app.put(base)
    @app.post(base+'/preview')
    def forming_change(job_id,n):
        data=request.get_json()
        if not isinstance(data,dict):
            abort(400,'请提交本件成形方案。')
        with mutex,closing(connect()) as db:
            job,info,p,cfg,old,stock=current(db,job_id,n)
            doc=active_doc(db,job_id,n)
            ctx=bind(job,p,cfg,doc)
            if data.get('run')!=job['run'] or data.get('version')!=version(job,stock,old,ctx):
                abort(409,'工单或资料已经变化，请重新打开。')
            try:
                plan=normalize(data.get('plan'))
                members,bends,report=assess(stock,plan,p,cfg,job,folder(job).parent/'source.stp')
            except (ValueError,RuntimeError,OverflowError) as exc:
                abort(422,str(exc))
            if doc and (plan['number'],plan['revision'])!=(doc['number'],doc['revision']):
                report['issues'].append('图号或版次与本件生效工艺图不符。')
            spec=cfg.get('acceptance',{}).get(str(n))
            if spec and (plan['number'],plan['revision'])!=(spec['drawing'],spec['drawing_revision']):
                report['issues'].append('图号或版次与本件验收依据不符。')
            if report['issues']:
                report['status']='blocked'
            old_ids=old['child_ids'] if old else []
            next_id=max(2000001,cfg.get('forming_next_child',0),max(r['n'] for r in info['parts'])+1)
            old_members=old['members'][1:] if old else []
            child_ids=[]
            for m in members[1:]:
                existing=next((prior['n'] for prior in old_members if prior['outline']==m['outline']),None)
                if existing is None:
                    existing=next_id
                    next_id+=1
                child_ids.append(existing)
            for m,num in zip(members,[n,*child_ids]):
                m['n']=num
            if request.method=='POST':
                return jsonify(report=report,members=members,bends=bends,outline=stock['outline'],run=job['run'])
            if not any((plan['number'],plan['source'],plan['seams'],plan['hems'],plan['sequence'])):
                abort(422,'请至少登记本件工艺或缺项来源。')
            cfg['forming_next_child']=next_id
            for removed in set(old_ids)-set(child_ids):
                for name in ('part_edits','requirements','acceptance','materials','decisions','applied_changes',
                             'drawing_workflow','shop_plans','expected_shop_plans','expected_drawings'):
                    cfg.get(name,{}).pop(str(removed),None)
            cfg.setdefault('forming_plans',{})[str(n)]=dict(plan=plan,report=report,members=members,context=ctx,
                signature=stock['signature'],child_ids=child_ids,edition=uuid.uuid4().hex)
            return jsonify(ok=True,run=schedule(db,job,cfg))

    @app.get(base+'/download')
    def forming_download(job_id,n):
        from release_quality import problem
        with mutex,closing(connect()) as db:
            job,info,p,cfg,saved,stock=current(db,job_id,n)
            if not saved or not saved['members'] or request.args.get('run')!=job['run'] or p.get('forming_error'):
                abort(409,'请按当前板坯核对并保存方案后下载。')
            if saved['context']!=bind(job,p,cfg,active_doc(db,job_id,n)):
                abort(409,'成形方案依据已失效，请重新确认。')
            directory=folder(job)
            buf=io.BytesIO()
            with zipfile.ZipFile(buf,'w',zipfile.ZIP_DEFLATED) as z:
                record=dict(saved,run=job['run'],source_sha256=job['digest'],part=n,scope='成形工艺核对稿',files=[])
                for m in saved['members']:
                    num=m['n']
                    part=next((r for r in info['parts'] if r['n']==num),None)
                    if not part or problem(directory,part):
                        abort(409,'板坯 DXF 缺失或与回读摘要不符。')
                    root=f"板坯{m['index']:02d}/"
                    cut=directory/f'{num}-validated.dxf'
                    z.write(cut,root+'切割.dxf')
                    from production_export import _drawing,_resolve_views
                    detail=json.loads((directory/f'{num}-detail.json').read_bytes())
                    _,(piece,)=_resolve_views(info,[dict(part,**detail)],directory)
                    with tempfile.TemporaryDirectory() as temp:
                        dest=Path(temp)/'engineering.dxf'
                        _drawing(ezdxf.readfile(directory/f'{num}-cut.dxf'),piece,info).saveas(dest)
                        z.write(dest,root+'折弯工程图.dxf')
                        for name,path in [('切割.dxf',cut),('折弯工程图.dxf',dest)]:
                            with path.open('rb') as stream:
                                record['files'].append(dict(path=root+name,quality=part.get('quality_level'),
                                    sha256=hashlib.file_digest(stream,'sha256').hexdigest()))
                z.writestr('拆缝与折弯.json',json.dumps(record,ensure_ascii=False,indent=2))
            buf.seek(0)
            return send_file(buf,download_name=f'零件{n:03d}_成形核对稿.zip',as_attachment=True,mimetype='application/zip')
