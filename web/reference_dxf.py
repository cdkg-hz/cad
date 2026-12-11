"""Compare one millimetre flat-pattern DXF to a workbench drawing before applying any edits."""
import hashlib
import json
from pathlib import Path
import tempfile

import ezdxf
from ezdxf import bbox
import numpy as np
from shapely.geometry import LineString, Polygon, box

from profile_measure import MATRICES, align, compare_boundaries, mapped, mutual_pairs, read_cut_loops
import shared_rules

PAIR_MM = .02


def profile(file):
    doc=ezdxf.readfile(file)
    if doc.units!=4:
        raise ValueError('请提供已标明毫米单位的单件下料 DXF。')
    model=list(doc.modelspace())
    layers={e.dxf.layer.upper() for e in model}
    cutting={'CUT','INNER'} if 'CUT' in layers else {'0'}
    selected=[e for e in model if e.dxf.layer.upper() in cutting]
    if not 1<=len(selected)<=4000 or any(e.dxftype() not in ('CIRCLE','LINE','ARC','LWPOLYLINE','POLYLINE','ELLIPSE','SPLINE') for e in selected):
        raise ValueError('切割层须为单件轮廓。请从总图中单独导出，并移除图框、尺寸和注释。')
    bounds=bbox.extents(selected,fast=True)
    if not bounds.has_data or not np.isfinite(tuple(bounds.size)).all() or max(bounds.size)>20000:
        raise ValueError('单件切割图超出 20 m 比对范围，请检查单位或图框。')
    rings,duplicates=read_cut_loops(selected)
    if not rings or duplicates or any(not r.is_ring or not r.is_simple for r in rings):
        raise ValueError('切割线含断口、交叉或重线，无法可靠配准。')
    outer,*holes=sorted(rings,key=lambda r:Polygon(r).area,reverse=True)
    shape=Polygon(outer,holes)
    if not shape.is_valid or not all(Polygon(outer).contains(Polygon(r)) for r in holes):
        raise ValueError('检测到多个零件或相交轮廓。请每次提供一个板件。')
    if len(holes)>500 or sum(r.length for r in rings)>150000 or not 0<shape.area:
        raise ValueError('单件轮廓超出本机比对范围。')
    origin=np.asarray(outer.bounds[:2])
    circles=[(np.array([e.dxf.center.x,e.dxf.center.y])-origin,2*e.dxf.radius) for e in selected if e.dxftype()=='CIRCLE']
    inner=[]
    for ring in holes:
        box=np.array(ring.bounds)
        span=box[2:]-box[:2]
        center=(box[2:]+box[:2])/2-origin
        hits=[d for c,d in circles if np.linalg.norm(c-center)<.005 and max(abs(span-d))<.01]
        inner.append(dict(center_mm=center,points=np.asarray(ring.coords)-origin,diameter=hits[0] if len(hits)==1 else None))
    return dict(origin=origin,outer=np.asarray(outer.coords)-origin,envelope_mm=np.array(outer.bounds[2:])-origin,inner=inner)


def compare_files(program_file,reference_file,features):
    program,manual=profile(program_file),profile(reference_file)
    a,b=program['inner'],manual['inner']
    result=dict(program_size=program['envelope_mm'].round(4).tolist(),reference_size=manual['envelope_mm'].round(4).tolist(),
                counts=[len(a),len(b)],matches=0,changes={},differences=[],unique=False,outer_gap=None,inner_gap=None)
    if len(a)<3 or len(b)<3:
        result['reason']='独立定位特征不足三个，未建立孔位配准。'
        return result
    reg,_=align(manual,program)
    pairs=reg['matches']
    if len(pairs)<3:
        result['reason']='两图共同定位特征不足，无法建立可靠配准。'
        return result
    pc=np.array([x['center_mm'] for x in a]);mc=np.array([x['center_mm'] for x in b])
    noncollinear=np.linalg.svd(mc-mc.mean(axis=0),compute_uv=False)[-1]>.1
    orientations=[]
    for rotation in MATRICES:
        m=np.array(rotation); pts=pc@m.T
        shift=(manual['envelope_mm']-m@program['envelope_mm'])/2
        tentative=mutual_pairs(mc,pts+shift)
        if not tentative:continue
        shift=np.median([mc[j]-pts[i] for j,i,_ in tentative],axis=0)
        hits=mutual_pairs(mc,pts+shift)
        if len(hits)==len(a)==len(b) and max(d for _,_,d in hits)<=PAIR_MM:
            orientations.append(dict(matrix=rotation,translation_mm=shift.tolist(),matches=hits))
    unique=noncollinear and len(orientations)==1
    if unique:
        reg=orientations[0];pairs=reg['matches']
    result.update(unique=bool(unique),matches=len(pairs),matrix=reg['matrix'],translation=reg['translation_mm'],
                  max_center_gap=round(max(d for _,_,d in pairs),5),reason='' if unique else '轮廓未完整唯一配准，或存在对称方向；仅展示候选差异。')
    auto_edge=LineString(mapped(program['outer'],reg))
    ref_edge=LineString(manual['outer'])
    boundary=compare_boundaries(auto_edge,ref_edge)
    result['outer_gap']=round(boundary['maximum_mm'],5)
    if result['outer_gap']>.01:
        direct=boundary['program_to_manual']['distance_mm']>=boundary['manual_to_program']['distance_mm']
        hit=boundary['program_to_manual' if direct else 'manual_to_program']
        tip=np.array([hit['sample_xy_mm'],hit['nearest_xy_mm']])
        x,y=tip.mean(axis=0);half=max(4,min(80,2*result['outer_gap']))
        window=box(x-half,y-half,x+half,y+half)
        def clip(line):
            section=line.intersection(window)
            return [np.asarray(piece.coords).round(4).tolist() for piece in getattr(section,'geoms',[section])
                    if piece.geom_type=='LineString' and not piece.is_empty]
        result['outer_detail']=dict(bounds=list(window.bounds),program=clip(auto_edge),manual=clip(ref_edge),
                                    gap=tip.round(4).tolist(),reference_point=tip[1 if direct else 0].round(3).tolist())
    deltas=[]
    for j,i,gap in pairs:
        auto,ref=a[i],b[j]
        delta=compare_boundaries(LineString(mapped(auto['points'],reg)),LineString(ref['points']))['maximum_mm']
        deltas.append(delta)
        if delta<=.01 and (auto['diameter'] is None or ref['diameter'] is None or abs(auto['diameter']-ref['diameter'])<=.001):
            continue
        center=auto['center_mm']+program['origin']
        found=[f for f in features if np.linalg.norm(np.array([f['x'],f['y']])-center)<.01]
        hid=None
        if unique and len(found)==1 and auto['diameter'] is not None and ref['diameter'] is not None and abs(auto['diameter']-found[0]['diameter'])<.005 and abs(ref['diameter']-auto['diameter'])>.001:
            hid=found[0]['id']
            result['changes'][hid]=round(ref['diameter'],4)
        result['differences'].append(dict(hole=hid,center=center.round(4).tolist(),current=auto['diameter'],target=ref['diameter'],edge_gap=round(delta,5)))
    result['inner_gap']=round(max(deltas),5)
    return result


def register(app,connect,mutex,one,present,folder,schedule):
    from contextlib import closing
    from flask import abort,jsonify,request
    import work_orders as work

    @app.post('/api/jobs/<job_id>/parts/<int:n>/reference-dxf')
    def reference_dxf(job_id,n):
        run=request.form.get('run')
        upload=request.files.get('file')
        filename=Path((upload.filename or '').replace('\\','/')).name if upload else ''
        if not filename.lower().endswith('.dxf') or len(filename)>160:
            abort(400,'请选择单件人工下料 DXF。')
        raw=upload.stream.read(12*1024*1024+1)
        if not raw or len(raw)>12*1024*1024:
            abort(400,'单件核对 DXF 上限为 12 MB。')
        apply=request.form.get('apply')=='yes'
        local = request.form.get('apply_edges')=='yes'
        with closing(connect()) as db:
            job=one(db,'jobs',job_id)
            if job['state']!='done' or job['run']!=run:
                abort(409,'图纸版次已变化，请重新比对。')
            info=present(db,job,geometry=False)
            part=next((p for p in info['parts'] if p['n']==n),None)
            if info['stale'] or info.get('needs_upgrade') or not part or part['classification']!='make' or not part.get('size'):
                abort(409,'请先得到当前版本的自制件展开图。')
            dest=folder(job)
            if local and (part.get('kind')!='折弯件' or part.get('edit',{}).get('local_edges')):
                abort(409,'请使用普通展开的折弯件；修改已有修边前请先撤销旧修订。')
        try:
            with tempfile.TemporaryDirectory() as temp:
                target=Path(temp)/'ref.dxf'
                target.write_bytes(raw)
                features=json.loads((dest/f'{n}-detail.json').read_text(encoding='utf8')).get('hole_features',[])
                report=compare_files(dest/f'{n}-cut.dxf',target,features)
                if local:
                    from local_edges import apply_edge_edit, make_edge_edit
                    if not apply or not report['unique']:
                        abort(409,'局部修边须经本版人工图孔系唯一配准。')
                    reason=request.form.get('evidence','').strip()
                    if not reason or len(reason)>600:
                        abort(400,'请填写本件局部割边的图纸及现场依据（最多 600 字）。')
                    bounds=json.loads(request.form.get('windows','[]'))
                    if not isinstance(bounds,list) or not 1<=len(bounds)<=32:
                        abort(400,'请填写人工下料坐标系内的局部修边范围。')
                    ref=profile(target)
                    base=profile(dest/f'{n}-cut.dxf')
                    matrix=np.array(report['matrix'])
                    shift=np.array(report['translation'])
                    manual=Polygon((ref['outer']-shift)@matrix)
                    windows=[]
                    for coords in bounds:
                        if not isinstance(coords,list) or len(coords)!=4 or any(type(v) not in (float,int) or not np.isfinite(v) for v in coords) or coords[0]>=coords[2] or coords[1]>=coords[3]:
                            abort(400,'范围须是四个有效坐标：左、下、右、上。')
                        corners=(np.array(coords).reshape(2,2)-shift)@matrix
                        windows.append(np.r_[corners.min(axis=0),corners.max(axis=0)].round(6).tolist())
                    shell=Polygon(base['outer'])
                    edge_edit=make_edge_edit(shell,manual,windows,reason)
                    candidate=apply_edge_edit(Polygon(base['outer'],[h['points'] for h in base['inner']]),edge_edit)
                    existing=part.get('edit',{})
                    if np.linalg.norm(candidate.bounds[:2])>.0001 and (existing.get('excluded_inner_contours') or any(p['kind'] in ('mark','punch','cut_open') for p in existing.get('processes',[]))):
                        abort(409,'修边会移动下料坐标原点，请先复核并移除原坐标的内圈选择及平面工艺线。')
        except (ezdxf.DXFError,ValueError,OSError,ArithmeticError) as exc:
            abort(422,str(exc)[:300])
        if not apply:return jsonify(report)
        if (not local and not report['changes']) or request.form.get('checked')!='yes':
            abort(409,'须确认图号、版次与方向，且有唯一匹配的圆孔。')
        digest=hashlib.sha256(raw).hexdigest()
        with mutex,closing(connect()) as db:
            current=one(db,'jobs',job_id)
            if current['run']!=run or shared_rules.revision(db)!=current['revision']:
                abort(409,'工单或测试规则已变更，请重新比对。')
            config=json.loads(current['config'])
            edit=config.setdefault('part_edits',{}).setdefault(str(n),{})
            if not local:
                edit.setdefault('hole_diameters',{}).update(report['changes'])
            else:
                edit['local_edges']=dict(edge_edit,reference_file=filename,reference_sha256=digest,
                                        reference_windows=bounds)
            source=f'{filename} · SHA256 {digest}'
            item=dict(kind='manual',label='按同版人工图复核局部修边、非圆孔、工艺及朝向',source=source)
            if local:
                item['label']='复核修边后的折弯顺序、割边及配合件间隙'
            checks=config.setdefault('requirements',{}).setdefault(str(n),[])
            if item not in checks:checks.append(item)
            schedule(db,current,config)
        return jsonify(ok=True,applied=len(windows) if local else len(report['changes']))

