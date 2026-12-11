"""Read actual STEP solids in millimetres and generate per-instance drawing candidates."""
import collections
import json
import math
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import ezdxf
from ezdxf import bbox
import numpy as np
from assembly_geometry import named_occurrences, projected_views, write_projection_edges
from bend_extents import apply_bend_extents
from bend_parameters import (LEGACY_ANGLE_TOLERANCE, MEASUREMENT_DIGITS, RIGHT_ANGLE, deduction_allowance,
                             matching_bend_rule, ordinary_angle)
from local_edges import apply_edge_edit, clip_edited_bends
from shared_rules import material_rules
from worker_progress import publish
from geometry_checkpoint import Checkpoints
from intake_parts import resolve_material, source_unit
from step_reuse import face_layout, proper_fit
from step_units import SYSTEM_LENGTH_MM, inspect_source_units
from cad_edits import EditError, contour_polygon, edit_dxf, inner_cut_contours, inspect_dxf, validate_basis
from shapely import union_all
from shapely.affinity import affine_transform
from shapely.geometry import LineString, Polygon
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.Bnd import Bnd_Box
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepGProp import BRepGProp
from OCP.BRepTools import BRepTools, BRepTools_WireExplorer
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Cylinder, GeomAbs_Line, GeomAbs_Plane
from OCP.GCPnts import GCPnts_QuasiUniformDeflection
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import (TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED, TopAbs_SOLID,
                        TopAbs_VERTEX, TopAbs_WIRE)
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopTools import TopTools_IndexedMapOfShape
from OCP.TopoDS import TopoDS


class NeedsExpert(ValueError):
    pass


class MissingDeduction(NeedsExpert):
    def __init__(self, thickness, radius, angle=RIGHT_ANGLE):
        self.radius, self.angle = radius, angle
        super().__init__(f'缺少板厚 {thickness:g} mm、内半径 {radius:g} mm 的 {angle:g}° 折弯扣除值。')


class UnfoldCoverageError(NeedsExpert):
    def __init__(self, represented, source, tolerance):
        super().__init__(f'普通展开覆盖的板料体积 {represented:.2f} mm³ 与实体 '
                         f'{source:.2f} mm³ 不符，请核查回折、成形或未覆盖的板面。')
        self.evidence = dict(code='unfold_volume_not_covered', covered_volume_mm3=represented,
                             source_volume_mm3=source, allowed_error_mm3=tolerance)


def has_annotations(source):
    # STEP representations can carry manufacturing information outside the solid.
    # Recognised annotation entities force review even if the geometry looks simple.
    keywords = re.compile(rb'\b(?:[A-Z_]*TOLERANCE|ANNOTATION_[A-Z_]+|DRAUGHTING_CALLOUT|'
                          rb'DIMENSIONAL_(?:SIZE|LOCATION)|DESCRIPTIVE_REPRESENTATION_ITEM|'
                          rb'SURFACE_(?:TEXTURE|ROUGHNESS)[A-Z_]*|WELD[A-Z_]*|GEOMETRIC_DIMENSION)\s*\(',re.I)
    tail = b''
    with source.open('rb') as stream:
        while chunk := stream.read(1024*1024):
            block = tail+chunk
            if keywords.search(block):
                return True
            tail = block[-512:]
    return False


def items(shape, kind, cast):
    iterator = TopExp_Explorer(shape, kind)
    while iterator.More():
        yield cast(iterator.Current())
        iterator.Next()


def geometry_evidence(solid):
    edges = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(solid,TopAbs_EDGE,edges)
    curves = collections.Counter()
    for i in range(1,edges.Extent()+1):
        edge = TopoDS.Edge_s(edges.FindKey(i))
        kind = ('Degenerate' if BRep_Tool.Degenerated_s(edge) else
                BRepAdaptor_Curve(edge).GetType().name.removeprefix('GeomAbs_'))
        curves[kind] += 1
    surfaces = collections.Counter(BRepAdaptor_Surface(face).GetType().name.removeprefix('GeomAbs_')
                                   for face in items(solid, TopAbs_FACE, TopoDS.Face_s))
    return dict(valid_solid=BRepCheck_Analyzer(solid).IsValid(), face_types=dict(surfaces),
                edge_types=dict(curves))


def vec(point):
    return np.array(point.Coord())


def unit(vector):
    return vector / np.linalg.norm(vector)


def basis(normal):
    seed = np.eye(3)[np.argmin(abs(normal))]
    horizontal = unit(seed - normal * (seed @ normal))
    return np.stack([horizontal, np.cross(normal, horizontal)])


def flat_frame(face, matrix, offset):
    """Persist a placed face witness and its transform to DXF coordinates."""
    return dict(center=face['center'].round(8).tolist(), normal=(face['n'].round(12) + 0.).tolist(),
                area=round(face['area'], 8), matrix=(matrix.round(12) + 0.).tolist(),
                offset=(offset.round(8) + 0.).tolist())


def read_face(face):
    surface = BRepAdaptor_Surface(face)
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    record = dict(area=props.Mass(), center=vec(props.CentreOfMass()), rings=[], edges=[], wires=[])
    if surface.GetType() == GeomAbs_Plane:
        plane = surface.Plane()
        normal = vec(plane.Axis().Direction())
        record.update(origin=vec(plane.Location()), n=-normal if face.Orientation() == TopAbs_REVERSED else normal)
    elif surface.GetType() == GeomAbs_Cylinder:
        cylinder = surface.Cylinder()
        record.update(origin=vec(cylinder.Location()), axis=vec(cylinder.Axis().Direction()),
                      r=cylinder.Radius(), angle=surface.LastUParameter()-surface.FirstUParameter())
    outer = BRepTools.OuterWire_s(face)
    for wire in sorted(items(face, TopAbs_WIRE, TopoDS.Wire_s), key=lambda w: not w.IsSame(outer)):
        iterator = BRepTools_WireExplorer(wire, face)
        points, keys, curves = [], [], []
        while iterator.More():
            edge = iterator.Current()
            curve = BRepAdaptor_Curve(edge)
            start, end = curve.FirstParameter(), curve.LastParameter()
            count = 1
            if curve.GetType() == GeomAbs_Circle:
                radius = curve.Circle().Radius()
                step = min(.18, 2 * math.acos(max(-1, 1 - .003/radius)))
                count = max(2, math.ceil(abs(end-start)/step))
            elif curve.GetType() != GeomAbs_Line:
                samples = GCPnts_QuasiUniformDeflection(curve,.003)
                if not samples.IsDone() or samples.NbPoints()<2:
                    raise NeedsExpert('自由曲线采样失败，请师傅确认。')
                params = [samples.Parameter(k) for k in range(1,samples.NbPoints()+1)]
            if curve.GetType() in (GeomAbs_Line,GeomAbs_Circle):
                params = np.linspace(start,end,count+1)
            if edge.Orientation() == TopAbs_REVERSED:
                params = params[::-1]
            points.extend(vec(curve.Value(t)) for t in params[:-1])
            keys.append(hash(edge.Oriented(TopAbs_REVERSED)))
            curves.append(curve)
            iterator.Next()
        if len(points) < 3:
            raise NeedsExpert('模型的面边界不完整，需要检查原文件。')
        record['rings'].append(np.array(points))
        record['edges'].extend(keys)
        record['wires'].append(curves)
    return record


def parallel_faces(faces):
    planes = [i for i, face in enumerate(faces) if 'n' in face]
    if not planes:
        raise NeedsExpert('没有找到可作为板面的平面。')
    largest_plane = max(faces[i]['area'] for i in planes)
    # Rigidly placed copies can acquire tiny surface-integration differences.
    root = next(i for i in planes if math.isclose(faces[i]['area'], largest_plane,
                                                 rel_tol=1e-12, abs_tol=1e-9))
    top = faces[root]
    options = []
    for i in planes:
        face = faces[i]
        thickness = abs((face['origin']-top['origin']) @ top['n'])
        if (face['n'] @ top['n'] < -.999999 and .1 <= thickness <= 25
                and face['area'] >= .80*top['area']):
            options.append((face['area'], i, round(float(thickness), MEASUREMENT_DIGITS)))
    if not options:
        raise NeedsExpert('无法确认这是等厚板件，请师傅判断。')
    largest_area = max(option[0] for option in options)
    equally_supported = (option for option in options
                         if math.isclose(option[0], largest_area, rel_tol=1e-9, abs_tol=1e-6))
    # A return flange can offer the same opposing area across its full height.
    # When areas agree to numerical precision, the nearer plane is the stock mate.
    _, mate, thickness = min(equally_supported, key=lambda option: (option[2], -option[0], -option[1]))
    return root, mate, thickness


def is_flat(solid, faces, root, mate, thickness):
    top = faces[root]
    for i, face in enumerate(faces):
        if i in (root, mate):
            continue
        if 'n' in face and abs(face['n'] @ top['n']) < 1e-7:
            continue
        if 'axis' in face and abs(face['axis'] @ top['n']) > .9999999:
            continue
        return False
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(solid, props)
    area = top['area']
    return (abs(area-faces[mate]['area']) < max(.0001, area*1e-8)
            and abs(props.Mass()-area*thickness) < max(.001, area*thickness*1e-7))


def simple_bent_prism(solid, faces, bends):
    """Only a constant, unpierced L section with two congruent end faces."""
    cylinders = [f for f in faces if 'axis' in f]
    if (len(faces)!=10 or len(cylinders)!=2 or len(bends)!=1 or len(bends[0]['lines'])!=1
            or any(len(f['rings'])!=1 for f in faces)):
        return False
    axis = cylinders[0]['axis']
    caps = [f for f in faces if 'n' in f and abs(f['n'] @ axis)>.99999999]
    if len(caps)!=2 or caps[0]['n'] @ caps[1]['n']>-.99999999:
        return False
    for face in faces:
        if 'n' not in face and 'axis' not in face:
            return False
        if 'n' in face and not any(face is c for c in caps) and abs(face['n'] @ axis)>1e-7:
            return False
    u = basis(axis)
    first, second = (polygon([c['rings'][0] @ u.T]) for c in caps)
    if first.symmetric_difference(second).area>max(.002,first.area*1e-6):
        return False
    distance = abs((caps[1]['origin']-caps[0]['origin']) @ axis)
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(solid,props)
    expected = caps[0]['area']*distance
    return abs(props.Mass()-expected)<max(.001,expected*1e-7)


def bend_graph(faces, thickness):
    neighbors = collections.defaultdict(set)
    for i, face in enumerate(faces):
        for edge in face['edges']:
            neighbors[edge].add(i)
    cylinders = [f for f in faces if 'axis' in f and f['angle'] <= math.pi+.0001]
    graph = collections.defaultdict(list)
    for i, face in enumerate(faces):
        if 'axis' not in face or face['angle'] > math.pi+.0001:
            continue
        axis, origin = face['axis'], face['origin']
        tangent = []
        for j in sorted(set().union(*(neighbors[e] for e in face['edges']))):
            panel = faces[j]
            if 'n' in panel and abs(axis @ panel['n']) < .000001:
                distance = abs((panel['origin']-origin) @ panel['n'])
                if abs(distance-face['r']) < .0001:
                    tangent.append(j)
        if len(tangent) != 2:
            continue
        for other in cylinders:
            if abs(abs(other['r']-face['r'])-thickness) > .0001:
                continue
            if abs(other['axis'] @ axis) < .999999 or abs(other['angle']-face['angle']) > .0001:
                continue
            if np.linalg.norm(np.cross(other['origin']-origin, axis)) > .001:
                continue
            if unit(np.cross(face['center']-origin, axis)) @ unit(np.cross(other['center']-origin, axis)) < .96:
                continue
            a, b = tangent
            graph[a].append((i, b))
            graph[b].append((i, a))
            break
    return graph


def polygon(rings):
    p = Polygon(rings[0], rings[1:])
    if p.is_empty or not p.is_valid:
        raise NeedsExpert('展开边界不闭合或有交叉。')
    return p


def tangent_contacts(cylinder, panels, axis, middle, along):
    curves = [c for wire in cylinder['wires'] for c in wire]
    sides = []
    for panel in panels:
        shared = set(panel['edges'])
        side = []
        for key, curve in zip(cylinder['edges'], curves):
            if key in shared and curve.GetType() == GeomAbs_Line:
                endpoints = [vec(curve.Value(t)) for t in (curve.FirstParameter(), curve.LastParameter())]
                if np.linalg.norm(np.cross(endpoints[1]-endpoints[0], axis)) < .00001:
                    side.append([middle+along*((v-cylinder['origin']) @ axis) for v in endpoints])
        sides.append(side)
    return sides


@dataclass
class FoldDevelopment:
    polygons: list
    bends: list
    frames: dict

    def in_placement(self, fit, root, root_basis):
        """Bring the unsnapped development into this occurrence's flat basis."""
        flat_rotation = root_basis @ fit.rotation @ self.frames[root][0].T
        flat_offset = root_basis @ fit.translation
        affine = [*flat_rotation.ravel(), *flat_offset]

        def move_line(line):
            return (np.asarray(line) @ flat_rotation.T + flat_offset).tolist()

        polygons = [affine_transform(item, affine) for item in self.polygons]
        bends = [dict(bend, lines=[move_line(line) for line in bend['lines']],
                      contact_sides=[[move_line(line) for line in side] for side in bend['contact_sides']])
                 for bend in self.bends]
        frames = {}
        for index, (matrix, offset) in self.frames.items():
            current = flat_rotation @ matrix @ fit.rotation.T
            frames[index] = current, flat_rotation @ offset + flat_offset - current @ fit.translation
        return FoldDevelopment(polygons, bends, frames)


@dataclass
class DevelopedPart:
    number: int
    solid: object
    faces: list
    graph: dict
    development: FoldDevelopment


def ordinary_bend_parameters(panel, end_panel, cylinder, thickness):
    origin, radius = cylinder['origin'], cylinder['r']
    u = panel['n'] * np.sign((panel['origin']-origin) @ panel['n'])
    v = end_panel['n'] * np.sign((end_panel['origin']-origin) @ end_panel['n'])
    theta = math.acos(np.clip(u @ v, -1, 1))
    if not ordinary_angle(round(math.degrees(theta), MEASUREMENT_DIGITS)) or abs(theta-cylinder['angle']) > 1e-5:
        return None
    inner = round(float(radius-thickness if u @ panel['n'] > 0 else radius), MEASUREMENT_DIGITS)
    if inner < 0 or (u @ panel['n']) * (v @ end_panel['n']) <= 0:
        return None
    return u, v, theta, inner


def ordinary_bend_conditions(faces, roots, graph, thickness):
    """Measure radius and rotation on connected stock faces before looking up deductions."""
    pending = list(roots)
    seen, conditions = set(), set()
    while pending:
        panel = pending.pop()
        if panel in seen:
            continue
        seen.add(panel)
        for cylinder, end in graph[panel]:
            params = ordinary_bend_parameters(faces[panel], faces[end], faces[cylinder], thickness)
            if params is not None:
                conditions.add((params[3], round(math.degrees(params[2]), MEASUREMENT_DIGITS)))
            if end not in seen:
                pending.append(end)
    return [dict(radius=radius, angle=angle) for radius, angle in sorted(conditions)]


def develop_folds(faces, root, graph, t, rules, solid_volume=None):
    placements = {root: (basis(faces[root]['n']), np.zeros(2))}
    queue = collections.deque([root])
    polygons, bends, seen = [], [], set()
    represented_volume = 0.0
    while queue:
        j = queue.popleft()
        p = faces[j]
        represented_volume += p['area'] * t
        transform, offset = placements[j]
        polygons.append(polygon([ring @ transform.T + offset for ring in p['rings']]))
        for i, end in graph[j]:
            if i in seen:
                continue
            seen.add(i)
            cylinder, q = faces[i], faces[end]
            origin, radius = cylinder['origin'], cylinder['r']
            parameters = ordinary_bend_parameters(p, q, cylinder, t)
            if parameters is None:
                if math.degrees(cylinder['angle']) >= 179.99:
                    raise NeedsExpert('此件含回折或压死边，须按专用工艺核算。')
                raise NeedsExpert('圆柱折弯与相邻板面无法可靠配对，须核对成形结构。')
            u, v, theta, inner = parameters
            angle_deg = round(math.degrees(theta), MEASUREMENT_DIGITS)
            # The annular stock volume uses the mid-thickness radius. It does
            # not depend on the shop's allowance or the length drawn in the DXF.
            mid_radius = radius + (-.5 if u @ p['n'] > 0 else .5) * t
            represented_volume += cylinder['area'] * t * mid_radius / radius
            rule = matching_bend_rule(rules, inner, t, angle_deg)
            if rule is None:
                raise MissingDeduction(t, inner, angle_deg)
            length = deduction_allowance(inner, t, angle_deg, rule['deduction'])
            if length is None:
                raise NeedsExpert('折弯参数会产生非正的展开长度。')
            axis = unit(np.cross(u, v))
            tangent_u, tangent_v = np.cross(axis,u), np.cross(axis,v)
            anchor = transform @ (origin+radius*u) + offset
            along, across = transform @ axis, transform @ tangent_u
            strip = []
            for ring in cylinder['rings']:
                delta = ring-origin
                angle = np.arctan2(delta @ tangent_u, delta @ u)
                if angle.min() < -1e-5 or angle.max() > theta+1e-5:
                    raise NeedsExpert('折弯面的起止角度不一致。')
                strip.append(anchor + np.outer(delta @ axis, along) + np.outer(angle*length/theta, across))
            band = polygon(strip)
            polygons.append(band)
            middle = anchor+length*.5*across
            reach = max(np.linalg.norm(point-middle) for point in band.exterior.coords)+1
            section = band.intersection(LineString([middle-reach*along, middle+reach*along]))
            segments = [list(s.coords) for s in getattr(section,'geoms',[section]) if s.geom_type=='LineString']
            if not segments:
                raise NeedsExpert('未找到连续折弯线。')
            bends.append(dict(lines=segments, source_face=i, angle=angle_deg, direction='UP' if tangent_v @ p['n'] > 0 else 'DOWN', radius=inner,
                              deduction_mm=rule['deduction'],parameter_source=rule.get('source',''),
                              contact_sides=tangent_contacts(cylinder, (p,q), axis, middle, along), half_allowance=length/2))
            if end in placements:
                raise NeedsExpert('板面形成闭环，需要指定开缝位置。')
            next_matrix = np.outer(along,axis)+np.outer(across,tangent_v)
            placements[end] = next_matrix, anchor+across*length-next_matrix @ (origin+radius*v)
            queue.append(end)
    if not bends:
        raise NeedsExpert('此结构未识别为连续的普通折弯。')
    if solid_volume is not None:
        tolerance = max(.01, 2e-5 * solid_volume)
        if abs(represented_volume - solid_volume) > tolerance:
            raise UnfoldCoverageError(represented_volume, solid_volume, tolerance)
    return FoldDevelopment(polygons, bends, placements)


def finish_development(development, faces, circle_witness=None, face_frames=None):
    outline = union_all(development.polygons, grid_size=.001)
    if (outline.geom_type != 'Polygon' or abs(sum(p.area for p in development.polygons) - outline.area) >
            max(.1,.00002*outline.area)):
        raise NeedsExpert('展开后板面分离或重叠。')
    if circle_witness is not None:
        for index,(transform,offset) in development.frames.items():
            for wire in faces[index]['wires'][1:]:
                if not wire or any(c.GetType()!=GeomAbs_Circle for c in wire):
                    continue
                first=wire[0].Circle()
                center,radius=vec(first.Location()),first.Radius()
                if (all(np.linalg.norm(vec(c.Circle().Location())-center)<1e-6 and
                        abs(c.Circle().Radius()-radius)<1e-6 for c in wire)
                        and abs(sum(abs(c.LastParameter()-c.FirstParameter()) for c in wire)-2*math.pi)<1e-6):
                    circle_witness.append((transform@center+offset,radius))
    if face_frames is not None:
        face_frames.update(development.frames)
    return outline, development.bends


def unfold(faces, root, graph, t, rules, circle_witness=None, *, solid_volume=None, face_frames=None):
    development = develop_folds(faces, root, graph, t, rules, solid_volume)
    return finish_development(development, faces, circle_witness, face_frames)


def develop_part(solid, faces, root, graph, thickness, rules, cached, frames):
    for candidate in cached:
        if graph != candidate.graph:
            continue
        fit = proper_fit(candidate.solid, solid, candidate.faces, faces)
        if fit is None:
            continue
        try:
            aligned = candidate.development.in_placement(fit, root, basis(faces[root]['n']))
            circles = []
            outline, bends = finish_development(aligned, faces, circles, frames)
        except NeedsExpert:
            continue
        return outline, bends, circles, None, dict(source_part=candidate.number, basis=fit.basis)

    properties = GProp_GProps()
    BRepGProp.VolumeProperties_s(solid, properties)
    development = develop_folds(faces, root, graph, thickness, rules, properties.Mass())
    circles = []
    outline, bends = finish_development(development, faces, circles, frames)
    return outline, bends, circles, development, None


def exact_flat(ms, face, matrix, lower):
    def uv(p):
        return matrix @ vec(p)-lower
    for wire in face['wires']:
        for curve in wire:
            a, b = curve.FirstParameter(), curve.LastParameter()
            attr = {'layer':'CUT'}
            if curve.GetType() == GeomAbs_Line:
                ms.add_line(uv(curve.Value(a)), uv(curve.Value(b)), dxfattribs=attr)
                continue
            circle = curve.Circle()
            center = uv(circle.Location())
            if abs(b-a-2*math.pi)<1e-7:
                ms.add_circle(center, circle.Radius(), dxfattribs=attr)
                continue
            angles = [math.degrees(math.atan2(*(uv(curve.Value(t))-center)[::-1])) for t in (a,b)]
            if np.dot(np.cross(matrix[0],matrix[1]),vec(circle.Axis().Direction()))<0:
                angles.reverse()
            ms.add_arc(center, circle.Radius(), *angles, dxfattribs=attr)


def export_part(folder, number, outline, bends, flat_face=None, circle_witness=(), *, native_bends=None, selections=None):
    left, bottom, right, top = outline.bounds
    lower = np.array([left,bottom])
    width, height = right-left, top-bottom
    doc = ezdxf.new('R2010', units=4)
    doc.layers.new('CUT', dxfattribs={'color':7})
    if flat_face:
        exact_flat(doc.modelspace(),flat_face,basis(flat_face['n']),lower)
        # The preview's sampled arcs may miss the analytic cutting extrema.
        extents = bbox.extents(doc.modelspace()).size
        width, height = extents.x, extents.y
    else:
        for index,ring in enumerate([outline.exterior,*outline.interiors]):
            points=np.array(ring.coords[:-1])
            # Only restore a STEP circular wire that survived union as an entire inner loop.
            circle=None
            if index and len(points)>=12:
                for center,radius in circle_witness:
                    delta=points-center
                    if np.max(abs(np.linalg.norm(delta,axis=1)-radius))>.001:
                        continue
                    angles=np.unwrap(np.arctan2(delta[:,1],delta[:,0]).tolist()+[math.atan2(delta[0,1],delta[0,0])])
                    if abs(abs(angles[-1]-angles[0])-2*math.pi)<1e-6 and max(abs(np.diff(angles)))<.25:
                        circle=(center-lower,radius)
                        break
            if circle is None:
                doc.modelspace().add_lwpolyline(points-lower,close=True,dxfattribs={'layer':'CUT'})
            else:
                doc.modelspace().add_circle(*circle,dxfattribs={'layer':'CUT'})
    doc.saveas(folder/f'{number}-cut.dxf')
    bend_lines = native_bends if native_bends is not None else []
    for bend in bends:
        for line in bend['lines']:
            bend_lines.append(dict(points=(np.array(line)-lower).round(4).tolist(),
                                   angle=bend['angle'],direction=bend['direction'], radius=bend['radius'],
                                   deduction_mm=bend.get('deduction_mm'),parameter_source=bend.get('parameter_source',''),
                                   contact_sides=[[(np.array(edge)-lower).tolist() for edge in side]
                                                  for side in bend.get('contact_sides', [])],
                                   half_allowance=bend.get('half_allowance')))
    apply_bend_extents(bend_lines, outline, {} if selections is None else selections)
    preview = outline.simplify(.025,preserve_topology=True)
    rings = [(np.array(r.coords)-lower).round(3).tolist() for r in [preview.exterior,*preview.interiors]]
    return dict(size=[round(width,3),round(height,3)], holes=len(outline.interiors),
                bends=bend_lines, preview=rings, inner_cut_contours=inner_cut_contours(outline),
                drawing_origin=lower.round(4).tolist())


def edited_thickness(value):
    if isinstance(value,bool):
        raise EditError('手绘板件需要 0.1–25 mm 的明确板厚。')
    try:
        thickness = float(value)
    except (TypeError,ValueError):
        raise EditError('手绘板件需要 0.1–25 mm 的明确板厚。') from None
    if not math.isfinite(thickness) or not .1 <= thickness <= 25:
        raise EditError('手绘板件需要 0.1–25 mm 的明确板厚。')
    return thickness


def link_output(source, dest):
    try:
        os.link(source, dest)
    except OSError:
        shutil.copyfile(source, dest)


def _fold_axes(faces, graph):
    axes = {}
    for panel, neighbors in graph.items():
        for i, _ in neighbors:
            cyl = faces[i]
            axis = cyl['axis']
            origin = cyl['origin']
            ends = (cyl['rings'][0]-origin) @ axis
            points = [list(np.round(origin+axis*v, 3)) for v in (min(ends), max(ends))]
            inner = float(cyl['r'])
            key = tuple(sorted(tuple(p) for p in points))
            if key not in axes or inner < axes[key]['radius']:
                axes[key] = dict(points=points, radius=round(inner, 4),
                                 angle=round(math.degrees(cyl['angle']), 3))
    return list(axes.values())


def read_source_solids(source, progress_folder=None):
    reader = STEPControl_Reader()
    if reader.ReadFile(str(source)) != IFSelect_RetDone:
        raise ValueError('无法读取 STP，请重新导出完整文件。')
    source_units = inspect_source_units(reader)
    reader.SetSystemLengthUnit(SYSTEM_LENGTH_MM)
    if progress_folder is not None:
        publish(progress_folder,'SPLITTING')
    if not reader.TransferRoots() or reader.OneShape().IsNull():
        raise ValueError('文件没有可读取的模型。')
    shape = reader.OneShape()
    solids = list(items(shape,TopAbs_SOLID,TopoDS.Solid_s))
    if not solids:
        raise ValueError('文件没有封闭实体，请导出实体模型。')
    partial = any(TopExp_Explorer(shape,kind,TopAbs_SOLID).More() for kind in (TopAbs_FACE,TopAbs_EDGE,TopAbs_VERTEX))
    partial = partial or reader.NbShapes() < reader.NbRootsForTransfer()
    return solids, source_units, partial


def preview_source(source):
    solids, units, _ = read_source_solids(source)
    _, _, inventory = named_occurrences(source, solids, include_inventory=True)
    bounds = Bnd_Box()
    for solid in solids:
        BRepBndLib.Add_s(solid, bounds)
    limits = bounds.Get()
    return dict(source_units=units, solid_count=len(solids),
                source_bounds_mm=[round(limits[i+3]-limits[i], 3) for i in range(3)],
                source_inventory={k: inventory[k] for k in ('leaf_definition_count','solid_definition_count')})


def analyze(source, folder, config, *, previous=None, affected=()):
    source, folder = Path(source), Path(folder)
    publish(folder,'PARSING')
    solids, source_units, partial = read_source_solids(source, folder)
    annotations = has_annotations(source)
    edits = config.get('part_edits',{})
    if not isinstance(edits,dict):
        raise ValueError('零件编辑配置格式有误。')
    extra = config.get('extra_blanks',[])
    if not isinstance(extra,list):
        raise ValueError('补充下料件格式有误。')
    extra_numbers = {item.get('n') for item in extra if isinstance(item,dict) and type(item.get('n')) is int}
    expected_numbers = set(range(1,len(solids)+1)) | extra_numbers
    if any(not isinstance(key,str) or not key.isdecimal() or int(key) not in expected_numbers
           for key in edits):
        raise ValueError('零件编辑目标编号不存在。')
    intake = bool(config.get('intake_version'))
    affected = set(affected)
    # Cached primary rows may already represent the first of several blanks.
    # Rebuild their source geometry before applying a new or unchanged plan.
    affected.update(int(n) for n in config.get('forming_plans',{}))
    old = json.loads((previous/'result.json').read_text(encoding='utf8')) if previous else {}
    if previous and (not old.get('source_inventory') or old.get('source_units') != source_units):
        # Runs without matching import evidence cannot supply reusable geometry.
        previous, old = None, {}
    prior = {row['n']:row for row in old.get('parts',[])}
    if previous:
        name_keys = ('part_name','occurrence_name','assembly_path','instance','sub_solid','assembly_nodes',
                     'definition_id','definition_name','occurrence_key','source_materials','solid_count','placement',
                     'supply_candidate','supply_unit','supply_definition','supply_name','fitting_model','fitting_axis')
        names = [{k:prior[n][k] for k in name_keys if k in prior[n]} for n in range(1,len(solids)+1)]
        references = old['references']
        source_inventory = old['source_inventory']
    else:
        names, references, source_inventory = named_occurrences(
            source, solids, intake=intake, include_inventory=True)
        if intake:
            from intake_hardware import fitting_axis
            for n, part_name in enumerate(names, 1):
                disposition, node, model = source_unit(part_name)
                part_name.update(supply_candidate=disposition, supply_unit=node['unit'],
                                 supply_definition=node['definition'], supply_name=node.get('definition_name') or node['name'],
                                 fitting_model=model)
                if model:
                    part_name['fitting_axis'] = fitting_axis(solids[n-1])
    for name in names:
        note = config.get('drawing_stock', {}).get(name.get('occurrence_key'))
        if note:
            name['part_name'] = note['part_name']
    partial = partial or bool(references) or bool(source_inventory['unmapped_solid_count'])
    source_evidence = dict(source_units=source_units, source_inventory=source_inventory)
    if intake:
        inventory = [dict(name,n=n,kind='识别中',state='processing',
                          material=resolve_material(config,dict(name,n=n))) for n,name in enumerate(names,1)]
        temporary = folder/'inventory.tmp'
        temporary.write_text(json.dumps(dict(parts=inventory,references=references,**source_evidence),
                                        ensure_ascii=False),encoding='utf8')
        temporary.replace(folder/'inventory.json')
    assembly_views = old['assembly_views'] if previous else projected_views(solids)
    projection_file = 'assembly-edges.jsonl.gz'
    if previous:
        link_output(previous/projection_file,folder/projection_file)
        projection_edges = old['projection_geometry']['edges']
    else:
        projection_edges = write_projection_edges(folder/projection_file,solids)
    parts = []
    checkpoints = Checkpoints(folder)
    developments = collections.defaultdict(list)
    for n, solid in enumerate(solids,1):
        if parts:
            checkpoints.save(parts[-1])
        started = time.perf_counter()
        publish(folder,'RECOGNIZING',part=n,total=len(solids))
        restored = checkpoints.restore(n,names[n-1])
        if restored is not None:
            parts.append(restored)
            continue
        if previous and n not in affected:
            parts.append({**prior[n], 'calculation_ms':None})
            for suffix in ('-cut.dxf','-native.log'):
                path = previous/f'{n}{suffix}'
                if path.is_file():
                    link_output(path,folder/path.name)
            continue
        name = names[n-1]
        material = resolve_material(config,dict(name,n=n))
        edit = edits.get(str(n),{})
        row = dict(n=n, material=material, kind='待判定', state='expert',
                   **name, views=prior[n]['views'] if n in prior else projected_views([solid]))
        decision = config.get('decisions',{}).get(str(n),{})
        if intake and (edit.get('classification')=='buy' or
                       name.get('supply_candidate')=='buy' and not decision.get('supply') and not edit):
            row.update(kind='采购件' if edit.get('classification')=='buy' else '采购候选',
                       reason='核对采购型号、每套数量和装配位置。')
            row['calculation_ms']=round((time.perf_counter()-started)*1000,3)
            parts.append(row)
            continue
        overrides = [r for r in decision.get('bend_rules',[]) if r['material']==material]
        local_config = {**config,'rules':overrides+config['rules']} if overrides else config
        faces=[]
        frames={}
        try:
            if not isinstance(edit,dict):
                raise EditError('零件编辑格式有误。')
            row['geometry_evidence'] = geometry_evidence(solid)
            if not row['geometry_evidence']['valid_solid']:
                raise NeedsExpert('实体未通过几何完整性检查。')
            edge_edit = edit.get('local_edges')
            if edge_edit and (edit.get('native_unfold') or 'contours' in edit):
                raise EditError('更换展开方式前请先撤销本件的局部修边。')
            if edit.get('native_unfold'):
                from native_unfold import unfold_solid
                try:
                    publish(folder,'UNFOLDING',part=n,total=len(solids))
                    native = unfold_solid(solid,local_config,edit,material,folder,n)
                except ValueError as exc:
                    raise EditError(str(exc)) from exc
                outline = contour_polygon(native['contours'])
                thickness = edited_thickness(native['thickness'])
                row.update(kind='原生展开',thickness=thickness,
                           fixed_face=native.get('fixed_face'))
                row.update(export_part(folder,n,outline,[],native_bends=native['bends'],selections=edit.get('bend_extents')))
                row.update(edit_dxf(folder/f'{n}-cut.dxf',outline,edit))
                frame = native['flat_frame']
                row['flat_frames'] = [dict(frame, offset=(np.asarray(frame['offset']) - outline.bounds[:2]).tolist())]
                row.update(state='draft',reason='原生展开初稿，请师傅核对折弯与切割。')
                if intake:
                    faces=[read_face(f) for f in items(solid,TopAbs_FACE,TopoDS.Face_s)]
                parts.append(row)
                continue
            if 'contours' in edit:
                outline = contour_polygon(edit['contours'])
                basis_record = validate_basis(edit.get('basis'))
                thickness = edited_thickness(edit.get('thickness'))
                if not material:
                    raise EditError('手绘板件需要明确材料。')
                row.update(kind='手绘板件',thickness=thickness,draw_basis=basis_record,
                           evidence=str(edit.get('evidence',''))[:1000])
                row.update(export_part(folder,n,outline,[],selections=edit.get('bend_extents')))
                row.update(edit_dxf(folder/f'{n}-cut.dxf',outline,edit))
                row.update(state='draft',reason='手绘轮廓与原 STEP 不同，请师傅核对后核准。')
                parts.append(row)
                continue
            faces = [read_face(f) for f in items(solid,TopAbs_FACE,TopoDS.Face_s)]
            root, mate, t = parallel_faces(faces)
            row['thickness'] = t
            row['thickness_evidence'] = dict(method='opposed_planar_faces', face_indices_1based=[root+1,mate+1],
                face_areas_mm2=[faces[root]['area'],faces[mate]['area']], normal_dot=float(faces[root]['n'] @ faces[mate]['n']),
                plane_distance_mm=float(abs((faces[mate]['origin']-faces[root]['origin']) @ faces[root]['n'])),
                minimum_area_ratio=.80, reporting_resolution_mm=.0001, confidence='candidate')
            rules = [r for r in material_rules(local_config,material) if abs(r['thickness']-t)<.001]
            top = faces[root]
            flat = is_flat(solid,faces,root,mate,t)
            if flat:
                publish(folder,'UNFOLDING',part=n,total=len(solids))
                if edge_edit:
                    raise EditError('此局部修边适用于普通折弯展开，请重新核对板件类型。')
                row['kind'] = '平板'
                if any(c.GetType() not in (GeomAbs_Line,GeomAbs_Circle) for wire in top['wires'] for c in wire):
                    raise NeedsExpert('平板边界含自由曲线，需师傅确认加工公差并出图。')
                outline = polygon([r @ basis(top['n']).T for r in top['rings']])
                frames[root] = (basis(top['n']), np.zeros(2))
                if min(outline.bounds[2]-outline.bounds[0],outline.bounds[3]-outline.bounds[1])<3*t:
                    raise NeedsExpert('短边与厚度接近，需核实是否为钣金。')
                row.update(export_part(folder,n,outline,[],top,selections=edit.get('bend_extents')))
            else:
                graph = bend_graph(faces,t)
                if intake:
                    row['formed_bends'] = _fold_axes(faces,graph)
                if not graph[root] and not graph[mate]:
                    raise NeedsExpert('含成形、台阶或其他非普通折弯结构，请师傅处理。')
                row['kind'] = '折弯件'
                if intake:
                    row['bend_input_conditions'] = ordinary_bend_conditions(faces, (root, mate), graph, t)
            if not material:
                row.update(state='material',reason='请选择或填写这个零件的材料。')
            else:
                if not flat:
                    last = None
                    reuse = source_units['automatic_release_allowed'] and not edit and not overrides
                    layout = face_layout(faces) if reuse else None
                    publish(folder,'UNFOLDING',part=n,total=len(solids))
                    rules_key = json.dumps(rules, sort_keys=True) if reuse else None
                    for face in (root,mate):
                        try:
                            key = (material, t, rules_key, layout, face)
                            cached = developments.get(key, ()) if reuse else ()
                            outline, bends, circles, development, reused = develop_part(
                                solid, faces, face, graph, t, rules, cached, frames)
                            if reuse and development is not None:
                                developments[key].append(DevelopedPart(n, solid, faces, graph, development))
                            if reused:
                                row['unfold_reuse'] = reused
                            break
                        except NeedsExpert as exc:
                            last = exc
                    else:
                        raise last
                    if edge_edit:
                        revised = apply_edge_edit(outline,edge_edit)
                        clip_edited_bends(bends,outline,revised,edge_edit)
                        outline = revised
                    row.update(export_part(folder,n,outline,bends,circle_witness=circles,selections=edit.get('bend_extents')))
                if flat:
                    eligible = any(r['flat'] for r in rules)
                else:
                    first_bend = bends[0]
                    applied = matching_bend_rule(rules, first_bend['radius'], t, first_bend['angle'])
                    eligible = (abs(first_bend['angle']-RIGHT_ANGLE) <= LEGACY_ANGLE_TOLERANCE and
                                applied.get('single_bend') and
                                simple_bent_prism(solid, faces, bends))
                automatic = (source_units['automatic_release_allowed'] and len(solids)==1 and
                             not partial and not annotations and eligible and not edit)
                reason = ('此件符合已验证的直接出图规则。' if automatic else source_units['reason'] or
                          '请核对外形、孔、定位标记及后续工序，再核准此版本。')
                row.update(state='auto' if automatic else 'draft', reason=reason)
            if 'size' in row:
                row['thickness_evidence']['confidence'] = 'flat_solid_verified' if flat else 'fold_model_verified'
                path = folder/f'{n}-cut.dxf'
                if edit:
                    row.update(edit_dxf(path,outline,edit))
                else:
                    row['hole_features'] = inspect_dxf(path,outline)
                    row['processes'] = []
                lower = np.array(outline.bounds[:2])
                row['flat_frames'] = [flat_frame(faces[i], matrix, offset-lower)
                                      for i, (matrix, offset) in frames.items()]
                if intake:
                    from intake_hardware import locate_holes
                    from viewer_review import features
                    locate_holes(row, faces, frames)
                    bend_faces = [] if flat else [bend['source_face'] for bend in bends for line in bend['lines']]
                    try:
                        row['review_features'] = features(row, faces, frames, bend_faces, local_edges=bool(edge_edit))
                    except (ValueError, RuntimeError, ArithmeticError) as exc:
                        print(f'part {n} review features: {exc}', file=sys.stderr)
        except EditError as exc:
            (folder/f'{n}-cut.dxf').unlink(missing_ok=True)
            row.update(state='expert',reason=str(exc))
            row['failure_code']='EDIT_GEOMETRY'
        except NeedsExpert as exc:
            (folder/f'{n}-cut.dxf').unlink(missing_ok=True)
            row['reason'] = str(exc)
            if isinstance(exc,MissingDeduction):
                row['missing_radius'] = exc.radius
                row['missing_angle'] = exc.angle
            row['failure_code']='MISSING_BEND_RULE' if isinstance(exc,MissingDeduction) else 'GEOMETRY_REVIEW'
            if isinstance(exc, UnfoldCoverageError):
                row['unfold_failure'] = exc.evidence
                row['failure_code']='UNFOLD_COVERAGE'
        except (ValueError, RuntimeError, ArithmeticError) as exc:
            (folder/f'{n}-cut.dxf').unlink(missing_ok=True)
            row['reason'] = '此实体无法可靠展开，请师傅检查。'
            row['failure_code']='KERNEL_GEOMETRY'
            print(f'part {n}: {exc}',file=sys.stderr)
        finally:
            if intake and faces:
                from intake_punch import candidates
                try:
                    row['punch_sites']=candidates(solid,faces,frames,row)
                except (ValueError,ArithmeticError,RuntimeError) as exc:
                    row['punch_sites']=[]
                    row['process_note']='成形工位无法可靠定位，请按本件图纸核实数冲工序。'
                    print(f'part {n} forming sites: {exc}',file=sys.stderr)
            row['calculation_ms']=round((time.perf_counter()-started)*1000,3)
        parts.append(row)
    if parts:
        checkpoints.save(parts[-1])
    used = set(range(1,len(solids)+1))
    for item in extra:
        if not isinstance(item,dict) or type(item.get('n')) is not int or type(item.get('source_n')) is not int:
            raise ValueError('补充下料件编号格式有误。')
        n, source_n = item['n'],item['source_n']
        if n in used or n < 1 or not 1 <= source_n <= len(solids):
            raise ValueError('补充下料件编号或来源无效。')
        used.add(n)
        if previous and n not in affected and n in prior:
            parts.append(prior[n])
            path = previous/f'{n}-cut.dxf'
            if path.is_file():
                link_output(path,folder/path.name)
            continue
        edit = edits.get(str(n),{})
        material = config['materials'].get(str(n),config['material'])
        row = dict(n=n,source_n=source_n,view_source_n=source_n,
                   material=material,kind='补充下料件',state='expert',
                   part_name=f"{names[source_n-1]['part_name']} · 补充板件",
                   assembly_path=names[source_n-1]['assembly_path'],
                   instance=names[source_n-1]['instance'],
                   views=parts[source_n-1]['views'])
        try:
            if not isinstance(edit,dict) or 'contours' not in edit:
                raise EditError('补充下料件必须提交明确闭合轮廓。')
            outline = contour_polygon(edit['contours'])
            basis_record = validate_basis(edit.get('basis'))
            thickness = edited_thickness(edit.get('thickness'))
            if not material:
                raise EditError('补充下料件需要明确材料和 0.1–25 mm 板厚。')
            row.update(thickness=thickness,draw_basis=basis_record,
                       evidence=str(edit.get('evidence',''))[:1000])
            row.update(export_part(folder,n,outline,[],selections=edit.get('bend_extents')))
            row.update(edit_dxf(folder/f'{n}-cut.dxf',outline,edit))
            row.update(state='draft',reason='补充下料件采用手绘轮廓，请师傅核对后核准。')
        except (EditError,ValueError) as exc:
            (folder/f'{n}-cut.dxf').unlink(missing_ok=True)
            row['reason'] = str(exc)
        parts.append(row)
    if intake:
        from intake_hardware import associate
        associate(parts)
    if config.get('forming_plans'):
        from forming_parts import materialize
        materialize(folder,parts,config)
    warnings = ['文件还有独立曲面、线或未转入的模型。请师傅核对附加标记和装配要求。'] if partial else []
    if annotations:
        warnings.append('文件含尺寸、公差或文字说明类记录。请师傅核对其加工含义。')
    if source_units['reason']:
        warnings.append(source_units['reason'])
    xy, xz = assembly_views[:2]
    source_bounds = [*xy['size'], xz['size'][1]]
    return dict(parts=parts,references=references,warnings=warnings,assembly_views=assembly_views,
                source_bounds_mm=source_bounds,
                projection_geometry=dict(file=projection_file,edges=projection_edges,
                                         tolerance_mm=.02,coordinates='world-step'),
                **source_evidence)


if __name__ == '__main__':
    source, folder = map(Path,sys.argv[1:3])
    if sys.argv[3:] == ['--preview']:
        try:
            result = preview_source(source)
        except ValueError as exc:
            result = dict(error=str(exc))
        (folder/'preview.json').write_text(json.dumps(result,ensure_ascii=False),encoding='utf8')
        sys.exit(0)
    config = json.loads((folder/'input.json').read_text(encoding='utf8'))
    try:
        partial = json.loads((folder/'recompute.json').read_text(encoding='utf8')) if len(sys.argv)>3 else {}
        result = analyze(source,folder,config,previous=Path(sys.argv[3]) if len(sys.argv)>3 else None,
                         affected=partial.get('parts',[]))
    except Exception as exc:
        import traceback
        traceback.print_exc()
        result = dict(error=str(exc) if type(exc) is ValueError else '模型读取失败，请重新导出 STP。')
    (folder/'result.json').write_text(json.dumps(result,ensure_ascii=False),encoding='utf8')
