"""Developed-stock operations in the original blank's millimetre coordinate system."""
import copy
import json
import math
from pathlib import Path
import shutil

import ezdxf
import numpy as np
from shapely.errors import GEOSException
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import nearest_points, split

import work_orders as work
from reference_dxf import profile


EPS=.003


def rings(poly):
    return [[[float(x),float(y)] for x,y in ring.coords] for ring in [poly.exterior,*poly.interiors]]


def stock_at(path):
    measured=profile(path)
    origin=measured['origin']
    return Polygon(measured['outer']+origin,[h['points']+origin for h in measured['inner']])


def divide(stock,seams):
    pieces=[stock]
    for index,seam in enumerate(seams,1):
        segment=LineString(seam['points'])
        options=[]
        for i,part in enumerate(pieces):
            if any(part.exterior.distance(Point(p))>EPS for p in segment.coords):
                continue
            a,b=[np.asarray(nearest_points(part.exterior,Point(p))[0].coords[0]) for p in segment.coords]
            if np.linalg.norm(a-b)<=EPS:
                continue
            segment2=LineString([a,b])
            if not Polygon(part.exterior).buffer(EPS/10).covers(segment2) or part.exterior.intersection(segment2).length>EPS:
                continue
            direction=(b-a)/np.linalg.norm(b-a)
            cutter=LineString([a-EPS*direction,b+EPS*direction])
            gap=seam['gap_mm']
            if any(cutter.distance(r)<=gap/2+EPS for r in part.interiors):
                raise ValueError(f'拆缝 {index} 穿过内孔或间隙侵入孔边。')
            fragments=split(part,cutter)
            if len(fragments.geoms)!=2:
                continue
            if gap:
                # Remove only the connected strip at this seam. A concave blank
                # may cross the very same infinite line again beyond the endpoint.
                x,y,X,Y=part.bounds
                reach=math.hypot(X-x,Y-y)+gap
                strip=LineString([a-direction*reach,b+direction*reach]).buffer(gap/2,cap_style=2)
                overlap=part.intersection(strip)
                bands=[g for g in getattr(overlap,'geoms',[overlap]) if g.geom_type=='Polygon'
                       and g.buffer(EPS/10).covers(segment2)]
                if len(bands)!=1 or any(bands[0].distance(r)<=EPS for r in part.interiors):
                    continue
                fragments=part.difference(bands[0])
            polys=[p for p in getattr(fragments,'geoms',[]) if p.geom_type=='Polygon' and p.area>0]
            if len(polys)==2 and all(p.is_valid and p.area>=1 for p in polys):
                options.append((i,sorted(polys,key=lambda p:p.bounds)))
        if len(options)!=1:
            raise ValueError(f'拆缝 {index} 的两端须位于同一块板坯外边界，且能分成两块完整板坯。')
        i,new=options[0]
        pieces[i:i+1]=new
    return pieces


def apply_hem(stock,bend,hem):
    """Move the straight terminal edge of a selected return, without scaling its holes."""
    a,b=np.asarray(bend['points'][0]),np.asarray(bend['points'][-1])
    axis=(b-a)/np.linalg.norm(b-a)
    normal=np.array([-axis[1],axis[0]])*(1 if hem['side']=='left' else -1)
    points=np.asarray(stock.exterior.coords[:-1])
    stations=(points-a)@axis
    offsets=(points-a)@normal
    leg=float(max(offsets))
    tips=np.flatnonzero(abs(offsets-leg)<EPS)
    if (len(tips)<2 or leg<=EPS or
            abs(min(stations[tips]))>EPS or abs(max(stations[tips])-np.linalg.norm(b-a))>EPS or
            sum((i+1)%len(points) in tips for i in tips)!=len(tips)-1):
        raise ValueError('压死边端部并非与所选折位同宽的一段直边，请用分件图确定局部轮廓。')
    flange=Polygon([a,b,b+leg*normal,a+leg*normal])
    if not Polygon(stock.exterior).buffer(EPS).covers(flange) or not stock.buffer(EPS).covers(LineString([a,b])):
        raise ValueError('压死边回边上有台阶、缺口或不连续的折位，请先核实局部回边轮廓。')
    target=hem['flat_mm']
    if abs(target-leg)<1e-8:
        return stock
    if any(max((np.asarray(r.coords)-a)@normal)>=min(target,leg)-EPS for r in stock.interiors):
        raise ValueError('压死边调整区经过内孔，请核实孔位基准。')
    p=points.copy()
    p[tips]+=(target-leg)*normal
    updated=Polygon(p,[r.coords for r in stock.interiors])
    if not updated.is_valid or updated.area<1 or not updated.covers(LineString([a,b])):
        raise ValueError('压死边调整后轮廓无效。')
    return updated


def snapshot(part,path):
    stock=None
    issue=''
    if path.is_file() and part.get('size'):
        try:
            stock=stock_at(path)
        except (ValueError,ezdxf.DXFError,GEOSException) as exc:
            issue=f'原切割图不能识别为单一有效板坯。{exc}'
    bends=[]
    for i,bend in enumerate(part.get('bends',[]),1):
        bends.append({**bend,'id':f'B{i}'})
    form=dict(outline=rings(stock) if stock is not None else [],bends=bends,holes=part.get('hole_features',[]),
              thickness=part.get('thickness'),material=part.get('material'),size=part.get('size'),
              occurrence=part.get('occurrence_key'),formed_bends=part.get('formed_bends',[]))
    if issue:
        form['outline_issue']=issue
    form['signature']=work.digest(form)
    return form


def lines(geom):
    if geom.geom_type=='LineString' and geom.length>EPS:
        return [geom]
    return [g for g in getattr(geom,'geoms',[]) if g.geom_type=='LineString' and g.length>EPS]


def scheduled_bends(members,sequence):
    """A shared fold may have an independent station and orientation on each blank."""
    ids={step['id'] for step in sequence}
    scoped={b['id'] for m in members for b in m['bends'] if f"P{m['index']}-{b['id']}" in ids}
    for m in members:
        for b in m['bends']:
            if b['id'] in scoped:
                b['source_bend']=b['id']
                b['id']=f"P{m['index']}-{b['id']}"


def build(base,plan):
    if not base['outline']:
        return [],[],[base.get('outline_issue') or '本件尚无可用板坯，请先核对固定面、材料和展开依据。']
    stock=Polygon(base['outline'][0],base['outline'][1:])
    bends=copy.deepcopy(base['bends'])
    for i,b in enumerate(plan['added_bends'],1):
        line=LineString(b['points'])
        if not stock.buffer(EPS).covers(line):
            raise ValueError('新增折位跨出板料或穿过孔。')
        if any(line.hausdorff_distance(LineString(x['points']))<EPS for x in bends):
            raise ValueError('新增折位与已有折位重合。')
        bends.append(dict(b,id=f'A{i}'))
    by_id={b['id']:b for b in bends}
    issues=[]
    hem_ids=set()
    for hem in plan['hems']:
        b=by_id.get(hem['bend'])
        if not b or abs(abs(b['angle'])-180)>.01:
            raise ValueError('压死边须关联本版 180° 折位，漏展时可按图新增折位。')
        if b['id'] in hem_ids:
            raise ValueError('同一压死边重复登记。')
        hem_ids.add(b['id'])
        if not all([hem['datum'],hem['source'],hem['verified'],hem['return_mm'] is not None,
                    hem['deduction_mm'] is not None,hem['flat_mm'] is not None]):
            issues.append(f"{b['id']} 压死边缺经核实的回边外尺寸、折位到割边尺寸、每边扣除或量取基准。")
        if hem.get('pre_angle_deg') is None or hem.get('closed_gap_mm') is None:
            issues.append(f"{b['id']} 缺预折角或终压间隙的压合工艺依据。")
        if hem['flat_mm'] is not None:
            try:
                stock=apply_hem(stock,b,hem)
            except ValueError as exc:
                issues.append(f"{b['id']} {exc}")
        b['hem']=hem
        b['deduction_mm']=hem['deduction_mm']
        b['parameter_source']=hem['source']
    for b in bends:
        if abs(abs(b['angle'])-180)<.01 and b['id'] not in hem_ids:
            issues.append(f"{b['id']} 180° 折位缺压死边工艺。")
    if sum(abs(abs(b['angle'])-180)<.01 for b in base['formed_bends'])>sum(abs(abs(b['angle'])-180)<.01 for b in bends):
        issues.append('成形模型的 180° 回折多于展开折位，须复核漏展。')
    pieces=divide(stock,plan['seams'])
    members=[]
    for i,poly in enumerate(pieces,1):
        kept=[]
        for bend in bends:
            segments=lines(poly.intersection(LineString(bend['points'])))
            for seg in segments:
                # A former fold that now lies on a separated blank's cut edge is a seam.
                if poly.exterior.intersection(seg).length>=seg.length-EPS:
                    continue
                kept.append(dict(bend,points=[list(seg.coords[0]),list(seg.coords[-1])]))
        x,y,X,Y=poly.bounds
        members.append(dict(index=i,name=f'板坯 {i}',outline=rings(poly),size=[X-x,Y-y],area_mm2=poly.area,bends=kept))
    return members,bends,issues


def assign_processes(members,processes):
    from cad_edits import FLAT_PROCESS_LAYERS
    by_piece=[[] for _ in members]
    for p in processes:
        if p['kind'] not in FLAT_PROCESS_LAYERS or p.get('geometry') in ('circle','arc'):
            raise ValueError('拆缝改变坐标基准，本件已有加工面或圆弧工序，请先核对、撤回后在新板坯定位。')
        line=LineString([(p['x'],p['y']),(p['x2'],p['y2'])])
        matches=[i for i,m in enumerate(members) if Polygon(m['outline'][0],m['outline'][1:]).buffer(.001).covers(line)]
        if len(matches)!=1:
            raise ValueError('拆缝切断已有工艺线，须先调整工艺线或拆缝。')
        i=matches[0]
        x,y,_,_=Polygon(members[i]['outline'][0]).bounds
        by_piece[i].append(dict(p,x=p['x']-x,y=p['y']-y,x2=p['x2']-x,y2=p['y2']-y))
    return by_piece


def materialize(folder,parts,cfg):
    """Replace the source stock with counted physical blanks on this run only."""
    from geometry import export_part
    from cad_edits import edit_dxf
    extras=[]
    for part in parts:
        n=part['n']
        key=str(n)
        saved=cfg.get('forming_plans',{}).get(key)
        if not saved:
            continue
        path=folder/f'{n}-cut.dxf'
        base=snapshot(part,path)
        (folder/f'{n}-forming-base.json').write_text(json.dumps(base,ensure_ascii=False),encoding='utf8')
        if path.is_file():
            shutil.copyfile(path,folder/f'{n}-forming-base.dxf')
        part['forming_parent']=n
        if base['signature']!=saved['signature']:
            part['forming_error']='源板坯、材料或折位已变化，请重新配准拆缝与折弯方案。'
            continue
        members,bends,issues=build(base,saved['plan'])
        scheduled_bends(members,saved['plan']['sequence'])
        if not members:
            part['forming_error']='。'.join(issues)
            continue
        source=copy.deepcopy(part)
        seq={r['id']:(i,r) for i,r in enumerate(saved['plan']['sequence'],1)}
        changed=len(members)>1 or members[0]['outline']!=base['outline']
        procs=cfg['part_edits'].get(key,{}).get('processes',[])
        by_piece=assign_processes(members,procs) if changed else [procs]
        for k,m in enumerate(members):
            row=part if k==0 else dict(source)
            num=n if k==0 else saved['child_ids'][k-1]
            poly=Polygon(m['outline'][0],m['outline'][1:])
            origin=np.asarray(poly.bounds[:2]) if changed else np.zeros(2)
            arranged=[]
            for bend in sorted(m['bends'],key=lambda b:seq.get(b['id'],(999,{}))[0]):
                i,step=seq.get(bend['id'],(None,{}))
                arranged.append(dict(bend,points=(np.asarray(bend['points'])-origin).tolist(),sequence=i,
                                     flip=step.get('flip'),moving_side=step.get('moving_side')))
            if changed:
                # Break any reuse/checkpoint hardlink before writing new geometry.
                (folder/f'{num}-cut.dxf').unlink(missing_ok=True)
                circles=[(np.array([h['x'],h['y']]),h['diameter']/2) for h in base['holes']]
                row.update(export_part(folder,num,poly,[],circle_witness=circles,native_bends=arranged))
                row.update(edit_dxf(folder/f'{num}-cut.dxf',poly,dict(processes=by_piece[k])))
                row['forming_processes']=by_piece[k]
            else:
                row['bends']=arranged
            row.update(n=num,forming_parent=n,forming_index=k+1,forming_count=len(members),
                       forming_stock_edited=changed,forming_offset_mm=origin.tolist())
            if len(members)>1:
                row['forming_per_set']=cfg['part_edits'].get(key,{}).get('per_set',1)
                row['forming_name']=f"{source.get('part_name') or n} · 板坯 {k+1}/{len(members)}"
            if k:
                row.update(source_n=n,view_source_n=n)
                extras.append(row)
    parts.extend(extras)
