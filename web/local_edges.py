"""Work-order corrections in the original flat-pattern coordinate system (mm)."""
import hashlib
import math

import numpy as np
from shapely import normalize, set_precision
from shapely.affinity import translate
from shapely.geometry import LineString, Point, Polygon, box

from cad_edits import EditError


def shell_key(shell):
    stable = set_precision(Polygon(shell.exterior).simplify(.000001), .00001)
    return hashlib.sha256(normalize(stable).wkb).hexdigest()


def make_edge_edit(shell, reference, windows, evidence):
    if not evidence.strip() or not isinstance(windows,list) or not 1 <= len(windows) <= 32:
        raise EditError('局部修边需要工艺依据及 1 至 32 个矩形范围。')
    regions = []
    boxes = []
    for bounds in windows:
        if (not isinstance(bounds,list) or len(bounds)!=4 or
                not all(type(n) in (int,float) and math.isfinite(n) for n in bounds) or
                bounds[0]>=bounds[2] or bounds[1]>=bounds[3]):
            raise EditError('修边范围须为左、下、右、上四个毫米坐标。')
        window = box(*bounds)
        if any(window.intersects(other) for other in boxes):
            raise EditError('局部修边范围不能相互重叠。')
        boxes.append(window)
        before, after = shell.intersection(window), reference.intersection(window)
        if (before.geom_type!='Polygon' or after.geom_type!='Polygon' or
                before.is_empty or after.is_empty or after.interiors or
                before.area >= shell.area-.001 or before.symmetric_difference(after).area<.00001):
            raise EditError('范围内须包含可定位的局部外边差异。')
        # At the boundary of the window both cuts must already coincide.
        crossing = window.boundary.intersection(shell.exterior)
        target = window.boundary.intersection(reference.exterior)
        if crossing.geom_type!='MultiPoint' or target.geom_type!='MultiPoint' or len(crossing.geoms)!=2 or len(target.geoms)!=2 or crossing.hausdorff_distance(target)>.00001:
            raise EditError('请将范围两端放在两图已重合的割线上。')
        regions.append(dict(bounds=bounds, perimeter=np.round(after.exterior.coords,6).tolist()))
    return dict(source_shell=shell_key(shell),regions=regions,evidence=evidence)


def apply_edge_edit(outline, edit):
    origin = outline.bounds[:2]
    local = translate(outline,-origin[0],-origin[1])
    shell = Polygon(local.exterior)
    if shell_key(shell)!=edit['source_shell']:
        raise EditError('展开外边已变化，请撤销局部修边并按当前图重新配准。')
    for region in edit['regions']:
        window, patch = box(*region['bounds']), Polygon(region['perimeter'])
        shell = set_precision(shell,.000001).difference(window).union(set_precision(patch,.000001))
        if shell.geom_type!='Polygon' or shell.interiors or not shell.is_valid:
            raise EditError('局部修边导致外边断开或出现新内圈。')
    final = Polygon(shell.exterior,local.interiors)
    if not final.is_valid or not all(shell.contains(Polygon(r)) for r in local.interiors):
        raise EditError('局部修边穿过孔槽。')
    return translate(final,*origin)


def clip_edited_bends(bends, old, new, edit):
    """Extend only old boundary ends inside reviewed windows. Split at new cuts."""
    windows = [translate(box(*r['bounds']),*old.bounds[:2]) for r in edit['regions']]
    for bend in bends:
        corrected = []
        for points in bend['lines']:
            a,b = np.asarray([points[0],points[-1]])
            axis = (b-a)/np.linalg.norm(b-a)
            ends = []
            original = LineString([a,b])
            if not any(w.intersects(original) for w in windows):
                corrected.append(points)
                continue
            for tip, direction in [(a,-axis),(b,axis)]:
                window = next((w for w in windows if w.covers(Point(tip))),None)
                if window is not None and old.exterior.distance(Point(tip))<.002:
                    reach = np.linalg.norm(np.ptp(window.exterior.coords,axis=0))
                    limit = window.intersection(LineString([tip,tip+direction*reach]))
                    if limit.geom_type=='LineString':
                        tip = np.asarray(limit.coords[-1])
                ends.append(tip)
            cut = new.intersection(LineString(ends))
            for piece in getattr(cut,'geoms',[cut]):
                if piece.geom_type=='LineString' and not piece.is_empty:
                    stations = (np.asarray(piece.coords)-a) @ axis
                    if min(stations.max(),original.length)-max(stations.min(),0)>.0001:
                        corrected.append([a+stations.min()*axis,a+stations.max()*axis])
        if not corrected:
            raise EditError('局部修边移除了整道折位，请核对折弯工艺。')
        bend['lines'] = corrected
