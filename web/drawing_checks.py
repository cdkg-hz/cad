"""Check order-specific drawing requirements against the saved laser DXF."""
from functools import lru_cache
import json
import re

import ezdxf
from flask import abort

from cad_edits import EditError, _fit_circle, arc_entity_geometry, arc_geometry, same_arc
import work_orders as work

# Numerical readback precision in mm, independent of manufacturing tolerances.
READBACK_MM = .001


def requirements(rows):
    if not isinstance(rows,list) or len(rows)>100:
        abort(400,'每个零件最多可登记 100 项工艺要求。')
    result=[]
    scopes=set()
    for row in rows:
        if not isinstance(row,dict) or row.get('kind') not in ('hole','mark','punch','cut_open','manual','interference'):
            abort(400,'请选择有效的核对类别。')
        kind=row['kind']
        item=dict(kind=kind,label=work.text_field(row.get('label',''),'要求名称',140,True),
                  source=work.text_field(row.get('source',''),'工单、图纸或规格依据',400,True))
        scope=(kind,item['label'])
        if kind not in ('manual','interference'):
            count=row.get('count')
            item['count']=0 if type(count) is int and count==0 else work.quantity(count,'每件要求数量')
        if kind=='hole':
            item['diameter']=work.number(row.get('diameter'),'要求孔径',True)
            ids=row.get('hole_ids',[])
            if (not isinstance(ids,list) or len(ids)>3000 or
                    any(not isinstance(k,str) or not re.fullmatch(r'H[0-9]{3,7}',k) for k in ids) or
                    len(set(ids))!=len(ids) or ids and len(ids)!=item['count']):
                abort(400,'限定孔号须各不相同，数量应等于要求孔数，例如 H001。')
            item['hole_ids']=sorted(ids)
            scope=(kind,item['diameter'],tuple(item['hole_ids']))
        if kind in ('mark','punch','cut_open'):
            lines,arcs=row.get('segments',[]),row.get('arcs',[])
            if not isinstance(lines,list) or not isinstance(arcs,list) or len(lines)+len(arcs)>1000:
                abort(400,'每项最多录入 1000 条目标线段或圆弧。')
            if kind=='cut_open' and arcs:
                abort(400,'独立激光割线按两个端点核对。')
            if (lines or arcs) and len(lines)+len(arcs)!=item['count']:
                abort(400,'目标线段与圆弧的行数之和须等于要求条数。')
            item['segments']=[work.point(line,4) for line in lines]
            keys=[line_key(line) for line in item['segments']]
            if len(set(keys))!=len(keys) or any(k[:2]==k[2:] for k in keys):
                abort(400,'目标线段重复或长度为零。')
            if arcs:
                try:
                    item['arcs']=[list(arc_geometry(work.point(arc,5))) for arc in arcs]
                except EditError as exc:
                    abort(400,str(exc))
                if len({arc_key(arc) for arc in item['arcs']})!=len(arcs):
                    abort(400,'目标打标圆弧重复。')
            scope=(kind,)  # One requirement describes each entire process layer.
        if scope in scopes:
            abort(400,'同一核对范围已有要求，请合并或区分孔组。')
        scopes.add(scope)
        result.append(item)
    groups=[r for r in result if r['kind']=='hole']
    for index,row in enumerate(groups):
        for other in groups[:index]:
            shared=set(row['hole_ids']).intersection(other['hole_ids'])
            overlaps=abs(row['diameter']-other['diameter'])<=2*READBACK_MM and (not row['hole_ids'] or not other['hole_ids'])
            if shared or overlaps:
                abort(400,'底孔核对范围重叠，请分别指定孔号或合并要求。')
    return result


def line_key(line):
    x,y,xx,yy=(round(v,5) for v in line)
    return min((x,y,xx,yy),(xx,yy,x,y))


def arc_key(arc):
    x,y,r,start,end=(round(v,5) for v in arc)
    return x,y,r,start%360,end%360


def facts(doc, known):
    if doc.units!=4:
        raise ValueError('切割图缺少毫米单位')
    holes={}
    centers={(round(f['x'],3),round(f['y'],3)):f['id'] for f in known}
    if len(centers)!=len(known):
        raise ValueError('圆孔中心重合，无法逐孔识别')
    lines=[]
    cuts=[]
    punches=[]
    layers={'MARK':lines,'CUT_OPEN':cuts,'PUNCH':punches}
    for entity in doc.modelspace():
        layer=entity.dxf.layer
        if layer in layers and entity.dxftype()=='LINE':
            a,b=entity.dxf.start,entity.dxf.end
            layers[layer].append(line_key((a.x,a.y,b.x,b.y)))
        elif layer in ('MARK','PUNCH') and entity.dxftype()=='ARC':
            layers[layer].append(arc_key(arc_entity_geometry(entity)))
        if layer!='CUT' or not centers:
            continue
        circle=None
        if entity.dxftype()=='CIRCLE':
            c=entity.dxf.center
            circle=(c.x,c.y,entity.dxf.radius)
        elif entity.dxftype()=='LWPOLYLINE' and entity.closed and not entity.has_arc:
            circle=_fit_circle(list(entity.get_points('xy')))
        if circle:
            x,y,r=circle
            key=(round(round(x,4),3),round(round(y,4),3))
            hid=centers.get(key)
            if hid:
                if hid in holes:
                    raise ValueError('切割图存在重叠孔')
                holes[hid]=2*r
    if set(holes)!=set(centers.values()):
        raise ValueError('切割图与当前孔位记录不一致')
    return holes,lines,cuts,punches


@lru_cache(maxsize=128)
def _read_snapshot(path,detail,stamp,detail_stamp):
    known=json.loads(detail.read_text(encoding='utf8')).get('hole_features',[])
    return facts(ezdxf.readfile(path),known)


def snapshot(folder,n):
    path=folder/f'{n}-cut.dxf'
    detail=folder/f'{n}-detail.json'
    try:
        return _read_snapshot(path,detail,path.stat().st_mtime_ns,detail.stat().st_mtime_ns)
    except (OSError, ValueError, ezdxf.DXFError):
        return None


def evaluate(rows, measured):
    checks=[]
    for row in rows:
        kind=row['kind']
        actual=None
        differences=[]
        state='manual'
        message='请师傅按依据核对，并逐项确认。'
        if kind!='manual':
            state='blocked'
            message='当前切割图无法实测，请先检查或重新生成。'
        if kind=='interference':
            message='已登记折后装配干涉。请复核配合件与折弯工序，并按新的验证结果更新此项。'
        if measured is not None and kind not in ('manual','interference'):
            holes,marks,*cut_layers=measured
            if kind=='hole':
                selected=row['hole_ids'] or list(holes)
                matching={h for h in selected if h in holes and abs(holes[h]-row['diameter'])<=READBACK_MM}
                actual=len(matching)
                for hid in row['hole_ids']:
                    if hid not in matching:
                        differences.append(f'{hid} · 实测 Ø{holes[hid]:.3f} mm' if hid in holes else f'{hid} · 当前展开图未识别此孔')
                message=f"要求 {row['count']} 个 Ø{row['diameter']:g} mm，图中符合 {actual} 个。"
                matched=actual==row['count']
            else:
                index=1 if kind=='punch' else 0
                lines=marks if kind=='mark' else (cut_layers[index] if len(cut_layers)>index else [])
                lines = [tuple(segment) for segment in lines]
                actual=len(set(lines))
                matched=actual==row['count'] and len(lines)==actual
                layer, shapes = {'mark':('MARK','线段或圆弧'),'punch':('PUNCH','线段或圆弧'),
                                 'cut_open':('CUT_OPEN','线段')}[kind]
                message=f"要求 {row['count']} 条，{layer} 层有 {actual} 条不同的{shapes}。"
                if len(lines)!=actual:
                    message+=f'另有 {len(lines)-actual} 条重线。'
                remaining=set(lines)
                for index,line in enumerate(row['segments'],1):
                    a,b,c,d=line
                    orientations=((a,b,c,d),(c,d,a,b))
                    hits=[s for s in remaining if len(s)==4 and any(
                        max(abs(x-y) for x,y in zip(s,o))<=READBACK_MM for o in orientations)]
                    if len(hits)==1:
                        remaining.remove(hits[0])
                    else:
                        matched=False
                        differences.append(f'第 {index} 条目标线未唯一匹配 · ({a:g}, {b:g}) → ({c:g}, {d:g}) mm')
                if row['segments']:
                    message+=f'端点匹配 {actual-len(remaining)}/{len(row["segments"])} 条。'
                arcs=row.get('arcs',[])
                arc_matches=0
                for index,arc in enumerate(arcs,1):
                    hits=[s for s in remaining if len(s)==5 and same_arc(s,arc,READBACK_MM)]
                    if len(hits)==1:
                        remaining.remove(hits[0])
                        arc_matches+=1
                    else:
                        matched=False
                        x,y,r,start,end=arc
                        differences.append(f'第 {index} 条目标圆弧未唯一匹配 · 圆心 ({x:g}, {y:g}) mm，R{r:g}，{start:g}° → {end:g}°')
                if arcs:
                    message+=f'圆弧匹配 {arc_matches}/{len(arcs)} 条。'
            state='match' if matched else 'blocked'
        checks.append(dict(id=work.digest(row),requirement=row,state=state,actual=actual,message=message,differences=differences))
    return checks


def demo_requirements(digest):
    return {}
