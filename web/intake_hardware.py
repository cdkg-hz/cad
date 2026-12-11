"""Connect a modelled fastener to a witnessed sheet hole in assembly coordinates."""
import math
from collections import defaultdict

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Cylinder
from OCP.TopAbs import TopAbs_FACE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS


def fitting_axis(solid):
    cylinders = []
    faces = TopExp_Explorer(solid, TopAbs_FACE)
    while faces.More():
        surface = BRepAdaptor_Surface(TopoDS.Face_s(faces.Current()))
        if surface.GetType() == GeomAbs_Cylinder:
            cyl = surface.Cylinder()
            direction = np.array(cyl.Axis().Direction().Coord())
            origin = np.array(cyl.Location().Coord())
            limits = [surface.FirstVParameter(), surface.LastVParameter()]
            if all(math.isfinite(v) for v in limits):
                cylinders.append((origin, direction, [origin+direction*v for v in limits], cyl.Radius()))
        faces.Next()
    if not cylinders:
        return None
    origin, axis = cylinders[0][:2]
    if any(abs(a@axis)<.99999 or np.linalg.norm(np.cross(o-origin,axis))>.02 for o,a,_,_ in cylinders):
        return None
    positions = sorted(float((point-origin)@axis) for _,_,ends,_ in cylinders for point in ends)
    return dict(origin=origin.tolist(), axis=axis.tolist(), limits=[positions[0],positions[-1]],
                radius=max(r for _,_,_,r in cylinders))


def locate_holes(part, faces, frames):
    lower = np.array(part['drawing_origin'])
    by_xy = defaultdict(list)
    for feature in part.get('hole_features',[]):
        by_xy[tuple(round(feature[k],2) for k in ('x','y'))].append(feature)
    for i,(matrix,offset) in frames.items():
        for wire in faces[i]['wires'][1:]:
            if not wire or any(c.GetType()!=GeomAbs_Circle for c in wire):
                continue
            circle = wire[0].Circle()
            origin = np.array(circle.Location().Coord())
            if (any(np.linalg.norm(np.array(c.Circle().Location().Coord())-origin)>1e-5 or
                    abs(c.Circle().Radius()-circle.Radius())>1e-5 for c in wire)
                    or abs(sum(abs(c.LastParameter()-c.FirstParameter()) for c in wire)-math.tau)>1e-5):
                continue
            xy = matrix@origin + offset-lower
            for f in by_xy.get(tuple(round(float(v),2) for v in xy),[]):
                if abs(f.get('original_diameter',f['diameter'])-2*circle.Radius()) < .01:
                    f.update(world_center=origin.round(5).tolist(),world_axis=faces[i]['n'].round(7).tolist())


def associate(parts):
    """Only offer a single coaxial interface per physical fastener; competing plates stay open."""
    holes = [(row,f) for row in parts if not row.get('fitting_model')
             for f in row.get('hole_features',[]) if 'world_center' in f]
    units = defaultdict(list)
    for p in parts:
        p.pop('hardware_links',None)
        if p.get('fitting_model') and p.get('fitting_axis'):
            units[p['supply_unit']].append(p)
    hosts = defaultdict(list)
    for members in units.values():
        hits = {}
        for fitting in members:
            cyl=fitting['fitting_axis']
            origin,axis = np.array(cyl['origin']),np.array(cyl['axis'])
            for plate, f in holes:
                normal = np.array(f['world_axis'])
                delta = np.array(f['world_center']) - origin
                if abs(axis@normal)<.99999 or np.linalg.norm(np.cross(delta,axis))>.02:
                    continue
                at = float(delta@axis)
                far = at - float(axis@normal)*plate['thickness']
                left, right = sorted([at,far])
                if right<cyl['limits'][0]-.02 or left>cyl['limits'][1]+.02:
                    continue
                if cyl['radius']+.02 < min(f.get('original_diameter',f['diameter']),f['diameter'])/2:
                    continue
                distances = [abs(at-sum(cyl['limits'])/2),abs(far-sum(cyl['limits'])/2)]
                hits[plate['n'],f['id']] = (plate,f,
                    (np.array(f['world_center']) if distances[0]<=distances[1] else
                     np.array(f['world_center'])-normal*plate['thickness']).round(5).tolist())
        if len(hits)==1:
            plate,f,point=next(iter(hits.values()))
            hosts[plate['n'],f['id']].append((plate,dict(
                model=members[0]['fitting_model'], hole_id=f['id'], point=point, normal=f['world_axis'],
                fitting_parts=[p['n'] for p in members],unit=members[0]['supply_unit'])))
    for matches in hosts.values():
        if len(matches)==1:
            plate,link=matches[0]
            plate.setdefault('hardware_links',[]).append(link)
