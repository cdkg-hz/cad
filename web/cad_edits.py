"""Validated, deterministic edits to an exported sheet-metal DXF."""
import hashlib
import math
import os
from pathlib import Path

import ezdxf
import numpy as np
from shapely import STRtree
from shapely.affinity import translate
from shapely.geometry import LineString, LinearRing, Polygon

from profile_measure import points_of, read_cut_loops


class EditError(ValueError):
    pass


def _cut_ring_id(ring):
    points = [(round(x, 5) or 0.0, round(y, 5) or 0.0) for x,y in ring.coords[:-1]]
    first = min(range(len(points)), key=points.__getitem__)
    forward = points[first:] + points[:first]
    canonical = min(forward, forward[:1] + forward[:0:-1])
    return 'C' + hashlib.sha256(repr(canonical).encode('ascii')).hexdigest()


def inner_cut_contours(outline):
    """Identify inner rings in the DXF's local millimetre coordinate system."""
    outline = translate(outline, xoff=-outline.bounds[0], yoff=-outline.bounds[1])
    result = []
    for ring in outline.interiors:
        result.append(dict(id=_cut_ring_id(ring),bounds=[round(v, 4) for v in ring.bounds],
                           center=[round(v, 4) for v in Polygon(ring).centroid.coords[0]]))
    return result


def _exclude_cut_contours(doc, outline, identifiers):
    if not identifiers:
        return outline, set()
    if not isinstance(identifiers, list) or any(not isinstance(key,str) for key in identifiers):
        raise EditError('切割内轮廓选择格式有误。')
    rings = {_cut_ring_id(ring):ring for ring in outline.interiors}
    if len(rings)!=len(outline.interiors) or len(set(identifiers))!=len(identifiers) or set(identifiers)-rings.keys():
        raise EditError('所选切割内轮廓已失效、重复或属于外边界，请在当前展开图重新选择。')
    entities = [entity for entity in doc.modelspace() if entity.dxf.layer=='CUT']
    lines = [LineString(points_of(entity)) for entity in entities]
    index = STRtree(lines)
    excluded = set()
    for key in identifiers:
        ring = rings[key]
        band = ring.buffer(.008)
        candidates = [int(i) for i in index.query(band) if band.covers(lines[i])]
        loops, duplicates = read_cut_loops(entities[i] for i in candidates)
        if (duplicates or len(loops)!=1 or not loops[0].is_ring or
                ring.hausdorff_distance(loops[0])>.008 or excluded.intersection(candidates)):
            raise EditError('当前切割图未能唯一重定位所选内轮廓，请复核位置、重线和边界。')
        excluded.update(candidates)
    handles = {entities[i].dxf.handle for i in excluded}
    for i in excluded:
        doc.modelspace().delete_entity(entities[i])
    selected = set(identifiers)
    return Polygon(outline.exterior, [ring for key,ring in rings.items() if key not in selected]), handles


def _number(value, label):
    if isinstance(value, bool):
        raise EditError(f'{label} 必须是有限毫米数。')
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise EditError(f'{label} 必须是有限毫米数。') from None
    if not math.isfinite(result):
        raise EditError(f'{label} 必须是有限毫米数。')
    return result


def _point(value, label):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise EditError(f'{label} 必须是两个坐标。')
    return [_number(value[0],label), _number(value[1],label)]


ARC_FIELDS = ('x', 'y', 'radius', 'start_angle', 'end_angle')
FLAT_PROCESS_LAYERS = {'mark':'MARK', 'punch':'PUNCH', 'cut_open':'CUT_OPEN'}


def arc_geometry(values):
    x, y, radius, start, end = (_number(v, '圆弧参数') for v in values)
    start, end = start % 360, end % 360
    if radius <= 0 or abs(start-end) < 1e-9:
        raise EditError('圆弧半径须为正值，起止角不能重合。')
    return x, y, radius, start, end


def arc_entity_geometry(entity):
    center = entity.dxf.center
    return arc_geometry((center.x,center.y,entity.dxf.radius,
                         entity.dxf.start_angle,entity.dxf.end_angle))


def same_arc(first, second, tolerance):
    if max(abs(a-b) for a,b in zip(first[:3],second[:3])) > tolerance:
        return False
    first_sweep = (first[4]-first[3]) % 360
    second_sweep = (second[4]-second[3]) % 360
    differences = [abs(first_sweep-second_sweep),
                   *(abs((a-b+180)%360-180) for a,b in zip(first[3:],second[3:]))]
    return math.radians(max(differences))*max(first[2],second[2]) <= tolerance


def contour_polygon(contours):
    if not isinstance(contours, list) or not contours:
        raise EditError('手绘轮廓需要至少一条闭合外边界。')
    rings = []
    for i, ring in enumerate(contours):
        if not isinstance(ring, list) or len(ring)<4:
            raise EditError('手绘轮廓至少需要三个不同点并闭合。')
        points = [_point(p, '轮廓坐标') for p in ring]
        if math.dist(points[0],points[-1]) > .001:
            raise EditError('手绘轮廓必须首尾闭合。')
        points[-1] = points[0]
        if len(set(map(tuple,points[:-1]))) < 3 or not LinearRing(points).is_simple:
            raise EditError('手绘轮廓相交或退化。')
        rings.append(points)
    result = Polygon(rings[0],rings[1:])
    if not result.is_valid or result.is_empty or result.area < 1:
        raise EditError('手绘轮廓无法组成有效板件。')
    return result


def validate_basis(basis):
    if not isinstance(basis, dict):
        raise EditError('手绘板件缺少带符号的绘图基准。')
    vectors = []
    for key in ('origin','x_axis','y_axis'):
        value = basis.get(key)
        if not isinstance(value,(list,tuple)) or len(value)!=3:
            raise EditError(f'绘图基准 {key} 需要三个坐标。')
        vectors.append(np.array([_number(x,key) for x in value]))
    x,y = vectors[1:]
    if abs(np.linalg.norm(x)-1)>1e-5 or abs(np.linalg.norm(y)-1)>1e-5 or abs(x@y)>1e-5:
        raise EditError('绘图基准轴必须为正交单位向量。')
    return {key:v.round(8).tolist() for key,v in zip(('origin','x_axis','y_axis'),vectors)}


def _fit_circle(points):
    pts = np.array(points,dtype=float)
    if len(pts)<12:
        return None
    if np.linalg.norm(pts[0]-pts[-1])<1e-6:
        pts = pts[:-1]
    x,y = pts[:,0],pts[:,1]
    matrix = np.column_stack((2*x,2*y,np.ones(len(pts))))
    center_x, center_y, constant = np.linalg.lstsq(matrix,x*x+y*y,rcond=None)[0]
    radius = math.sqrt(max(0,constant+center_x**2+center_y**2))
    if radius < .1 or np.max(abs(np.hypot(x-center_x,y-center_y)-radius))>max(.015,radius*.0002):
        return None
    return center_x,center_y,radius


def _features(doc, outline):
    interior = []
    for ring in outline.interiors:
        fit = _fit_circle(list(ring.coords))
        if fit:
            interior.append(fit)
    found = []
    for entity in doc.modelspace():
        if entity.dxf.layer != 'CUT':
            continue
        fit = None
        if entity.dxftype()=='CIRCLE':
            cx,cy = entity.dxf.center.x,entity.dxf.center.y
            fit = cx,cy,float(entity.dxf.radius)
        elif entity.dxftype()=='LWPOLYLINE' and entity.closed and not any(abs(p[4])>1e-10 for p in entity.get_points('xyseb')):
            fit = _fit_circle([(p[0],p[1]) for p in entity.get_points('xy')])
        if fit and any(math.hypot(fit[0]-x,fit[1]-y)<.08 for x,y,r in interior):
            found.append((fit,entity))
    found.sort(key=lambda item:(round(item[0][0],4),round(item[0][1],4),round(item[0][2],4)))
    return [(dict(id=f'H{i:03d}',x=round(fit[0],4),y=round(fit[1],4),
                  diameter=round(2*fit[2],4)), entity)
            for i,(fit,entity) in enumerate(found,1)]


def _replace_circle(entity, feature, diameter):
    radius = diameter/2
    if entity.dxftype()=='CIRCLE':
        entity.dxf.radius = radius
    else:
        points = entity.get_points('xy')
        old = feature['diameter']/2
        cx,cy = feature['x'],feature['y']
        entity.set_points([(cx+(x-cx)*radius/old,cy+(y-cy)*radius/old)
                           for x,y in points], format='xy')


def _check_holes(outline, features):
    outer = Polygon(outline.exterior)
    circles = []
    for feature in features:
        from shapely.geometry import Point
        circle = Point(feature['x'],feature['y']).buffer(feature['diameter']/2,quad_segs=48)
        if not outer.buffer(.001).covers(circle):
            raise EditError(f"孔 {feature['id']} 超出外轮廓。")
        if any(circle.distance(other)<-.001 or circle.intersects(other) for other in circles):
            raise EditError(f"孔 {feature['id']} 与其他孔相交。")
        circles.append(circle)


def _updated_preview(outline, before, expected):
    updates = {old['id']:(old,new) for old,new in zip(before,expected)
               if abs(old['diameter']-new['diameter'])>.0001}
    rings = []
    for ring in outline.interiors:
        points = np.array(ring.coords)
        fit = _fit_circle(points)
        match = next(((old,new) for old,new in updates.values()
                      if fit and math.hypot(fit[0]-old['x'],fit[1]-old['y'])<.08),None)
        if match:
            old,new = match
            center = np.array([old['x'],old['y']])
            points = center+(points-center)*new['diameter']/old['diameter']
        rings.append(points)
    result = Polygon(outline.exterior,rings)
    if not result.is_valid:
        raise EditError('修改后的孔与轮廓或其他孔相交。')
    preview = result.simplify(.025,preserve_topology=True)
    return [(np.array(r.coords)).round(3).tolist() for r in [preview.exterior,*preview.interiors]]


def edit_dxf(path, outline, edit):
    """Read, mutate, save, reopen and verify DXF. Returns report fields."""
    path = Path(path)
    if not path.is_file() or not isinstance(edit,dict):
        raise EditError('待编辑的零件 DXF 或编辑配置不存在。')
    outline = translate(outline,xoff=-outline.bounds[0],yoff=-outline.bounds[1])
    doc = ezdxf.readfile(path)
    features = [(f,e,e.dxf.handle) for f,e in _features(doc,outline)]
    outline, excluded = _exclude_cut_contours(doc,outline,edit.get('excluded_inner_contours',[]))
    before = [(f,e) for f,e,handle in features if handle not in excluded]
    changes = edit.get('hole_diameters',{})
    if not isinstance(changes,dict):
        raise EditError('孔径修改必须按孔编号提交。')
    known = {f['id']:(f,e) for f,e in before}
    if set(changes)-set(known):
        raise EditError('孔编号已失效，请刷新图纸后重选。')
    for id_, raw in changes.items():
        diameter = _number(raw,f'孔 {id_} 直径')
        if not .2 <= diameter <= 10000:
            raise EditError(f'孔 {id_} 直径超出合理范围。')
        feature,entity = known[id_]
        _replace_circle(entity,feature,diameter)
    processes = edit.get('processes',[])
    if not isinstance(processes,list):
        raise EditError('工艺线格式有误。')
    recorded = []
    for entry in processes:
        if not isinstance(entry,dict) or entry.get('kind') not in (*FLAT_PROCESS_LAYERS,'press','weld','assembly','bend','hem','note'):
            raise EditError('工艺类型无效。')
        kind = entry['kind']
        item = dict(entry)
        if kind in FLAT_PROCESS_LAYERS:
            layer = FLAT_PROCESS_LAYERS[kind]
            if layer not in doc.layers:
                doc.layers.new(layer,dxfattribs={'color':{'mark':3,'punch':1,'cut_open':7}[kind]})
            if entry.get('geometry')=='arc':
                if kind=='cut_open':
                    raise EditError('独立激光割线需要两个端点。')
                params = arc_geometry(entry.get(k) for k in ARC_FIELDS)
                doc.modelspace().add_arc(params[:2],*params[2:],dxfattribs={'layer':layer})
                item.update(zip(ARC_FIELDS,params))
            else:
                coords = [_number(entry.get(k),k) for k in ('x','y','x2','y2')]
                if math.dist(coords[:2],coords[2:])<.001:
                    raise EditError('工艺线不能为零长度。')
                doc.modelspace().add_line(coords[:2],coords[2:],dxfattribs={'layer':layer})
                item.update(zip(('x','y','x2','y2'),coords))
        recorded.append(item)
    # Build expected dimensions before writing, then validate the reread file.
    expected = [dict(f,diameter=round(_number(changes.get(f['id'],f['diameter']),'孔径'),4)) for f,_ in before]
    _check_holes(outline,expected)
    preview = _updated_preview(outline,[f for f,_ in before],expected)
    temp = path.with_name(path.stem+'.editing.dxf')
    try:
        cut_handles = {e.dxf.handle for e in doc.modelspace() if e.dxf.layer=='CUT'}
        doc.saveas(temp)
        reread = ezdxf.readfile(temp)
        auditor = reread.audit()
        if auditor.has_errors:
            raise EditError('编辑后的 DXF 未通过格式验证。')
        if excluded and {e.dxf.handle for e in reread.modelspace() if e.dxf.layer=='CUT'}!=cut_handles:
            raise EditError('编辑后的切割轮廓未通过回读核验。')
        actual = [f for f,_ in _features(reread,outline)]
        if len(actual)!=len(expected) or any(abs(a['diameter']-b['diameter'])>.03 or
            abs(a['x']-b['x'])>.03 or abs(a['y']-b['y'])>.03 for a,b in zip(actual,expected)):
            raise EditError('编辑后的 DXF 孔位或孔径核验失败。')
        for kind,layer in FLAT_PROCESS_LAYERS.items():
            rows = [p for p in recorded if p['kind']==kind]
            arcs = [tuple(p[k] for k in ARC_FIELDS) for p in rows if p.get('geometry')=='arc']
            lines = reread.modelspace().query(f'LINE[layer=="{layer}"]')
            actual_arcs = sorted(arc_entity_geometry(e) for e in reread.modelspace().query(f'ARC[layer=="{layer}"]'))
            if (len(lines)!=len(rows)-len(arcs) or
                    len(actual_arcs)!=len(arcs) or
                    any(not same_arc(a,b,.0001) for a,b in zip(actual_arcs,sorted(arcs)))):
                raise EditError('编辑后的工艺线核验失败。')
            if kind=='cut_open':
                expected_cuts=sorted(tuple(p[k] for k in ('x','y','x2','y2')) for p in rows)
                actual_cuts=sorted((e.dxf.start.x,e.dxf.start.y,e.dxf.end.x,e.dxf.end.y) for e in lines)
                if any(max(abs(a-b) for a,b in zip(actual_cut,expected_cut))>.0001
                       for actual_cut,expected_cut in zip(actual_cuts,expected_cuts)):
                    raise EditError('独立激光割线端点未通过回读核验。')
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)
    for old,new in zip((f for f,_ in before),actual):
        new['id'] = old['id']
        new['original_diameter'] = old['diameter']
    result = dict(hole_features=actual,processes=recorded,preview=preview)
    if excluded:
        result['holes'] = len(outline.interiors)
    return result


def inspect_dxf(path, outline):
    outline = translate(outline,xoff=-outline.bounds[0],yoff=-outline.bounds[1])
    features = [f for f,_ in _features(ezdxf.readfile(path),outline)]
    for feature in features:
        feature['original_diameter'] = feature['diameter']
    return features
