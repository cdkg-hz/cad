"""Find localized displaced sheet features and place explicitly chosen punch tools."""
from collections import defaultdict
from hashlib import sha256
import math
import re

import numpy as np
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.gp import gp_Pnt
from OCP.TopAbs import TopAbs_IN
from shapely.geometry import Point, Polygon

from cad_edits import _cut_ring_id


ALIGN_MM = .05
LINE_FIELDS = ('x', 'y', 'x2', 'y2')


def _point_list(point, digits=5):
    return [round(float(v), digits) or 0.0 for v in point]


def _unit(vector):
    return vector / np.linalg.norm(vector)


def _basis(normal):
    seed = np.eye(3)[np.argmin(abs(normal))]
    east = _unit(seed - normal * (seed @ normal))
    return np.stack([east, np.cross(normal, east)])


def _footprint(outline):
    points = np.array(outline.minimum_rotated_rectangle.exterior.coords[:4])
    sides = points[1:3] - points[:2]
    lengths = np.linalg.norm(sides, axis=1)
    longest = int(np.argmax(lengths))
    major, minor = lengths[longest], lengths[1-longest]
    axis = _unit(sides[longest]) if major > 1.15 * minor else None
    if axis is not None and axis[np.argmax(abs(axis))] < 0:
        axis = -axis
    return major, minor, axis


def _reachable_faces(host_index, edge_ids, faces, edge_faces, matrix, aperture):
    """Follow real ring topology locally, including sidewalls and bridge ramps."""
    visited = {host_index}
    frontier = {i for edge in edge_ids for i in edge_faces[edge]} - visited
    local = aperture.buffer(ALIGN_MM)
    for _ in range(4):
        if not frontier:
            break
        visited.update(frontier)
        connected = [i for i in sorted(frontier) if faces[i]['area'] <= 3 * aperture.area and
                     local.covers(Point(matrix @ faces[i]['center']))]
        yield from (faces[i] for i in connected)
        frontier = {j for i in connected for edge in faces[i]['edges'] for j in edge_faces[edge]} - visited


def _displaced_caps(classifier, face, nearby, matrix, aperture, thickness):
    normal, origin = face['n'], face['origin']
    stock_height = float(origin @ normal)
    caps = []
    for candidate in nearby:
        if 'n' not in candidate or float(candidate['n'] @ normal) < .99999:
            continue
        level = float(candidate['origin'] @ normal)
        height = level - stock_height
        if not max(.05, thickness * .05) < height <= max(5, thickness * 6):
            continue
        rings = [ring @ matrix.T for ring in candidate['rings']]
        patch = Polygon(rings[0], rings[1:])
        if not patch.is_valid or patch.area < .2 * aperture.area:
            continue
        overlap = patch.intersection(aperture)
        if overlap.area < .8 * patch.area or not overlap.covers(aperture.centroid):
            continue
        location = matrix.T @ np.array(overlap.representative_point().coords[0]) + normal * level
        # A cap and an IN witness immediately below it rule out an empty through-hole.
        probe = location - normal * min(.05, thickness / 10, height / 5)
        classifier.Perform(gp_Pnt(*[float(v) for v in probe]), 1e-6)
        if classifier.State() == TopAbs_IN:
            caps.append(height)
    return caps


def _flat_witness(record, frame, part, ring):
    matrix, offset = frame
    shift = offset - np.asarray(part['drawing_origin'])
    record['flat_center'] = _point_list(matrix @ record['world_center'] + shift)
    if record['direction'] is not None:
        record['flat_direction'] = _point_list(_unit(matrix @ record['direction']), 7)
    outline = Polygon(ring @ matrix.T + shift)
    matches = [c['id'] for c in part.get('inner_cut_contours', [])
               if math.dist(c['center'], record['flat_center']) <= ALIGN_MM and
               max(abs(a - b) for a, b in zip(c['bounds'], outline.bounds)) <= ALIGN_MM]
    if len(matches) != 1 or record['status'] != 'needs_confirmation':
        return
    exact = matches[0] == _cut_ring_id(outline.exterior)
    # A polyline simplification or grid snap can change a fingerprint. In that
    # case require the full projected boundary to agree with the visible ring.
    nearby = [Polygon(points) for points in part.get('preview', [])[1:]
              if len(points) >= 4 and math.dist(Polygon(points).centroid.coords[0], record['flat_center']) <= ALIGN_MM]
    if exact or sum(p.is_valid and p.boundary.hausdorff_distance(outline.boundary) <= ALIGN_MM for p in nearby) == 1:
        record['inner_contour'] = matches[0]


def candidates(solid, faces, frames, part):
    """Propose formed features from the original solid, before flat edits."""
    thickness = part.get('thickness')
    if not isinstance(thickness, (int, float)) or not .1 <= thickness <= 25:
        return []
    hosts = [(i, face) for i, face in enumerate(faces) if 'n' in face and len(face['rings']) > 1]
    if not hosts:
        return []
    edge_faces = defaultdict(set)
    for i, face in enumerate(faces):
        for edge in face['edges']:
            edge_faces[edge].add(i)
    classifier = BRepClass3d_SolidClassifier(solid)
    found = {}
    for i, host in hosts:
        normal = host['n']
        matrix = _basis(normal)
        stock_height = float(host['origin'] @ normal)
        edge_start = len(host['wires'][0])
        for ring, wire in zip(host['rings'][1:], host['wires'][1:]):
            edge_end = edge_start + len(wire)
            ring_edges = host['edges'][edge_start:edge_end]
            edge_start = edge_end
            aperture = Polygon(ring @ matrix.T)
            if not aperture.is_valid or not .1 <= aperture.area <= .2 * host['area']:
                continue
            nearby = _reachable_faces(i, ring_edges, faces, edge_faces, matrix, aperture)
            caps = _displaced_caps(classifier, host, nearby, matrix, aperture, thickness)
            if not caps:
                continue
            major, minor, axis = _footprint(aperture)
            if minor <= .05:
                continue
            centroid = matrix.T @ np.array(aperture.centroid.coords[0]) + normal * stock_height
            center, side = _point_list(centroid), _point_list(normal, 7)
            key = 'P' + sha256(repr([center, side, round(major, 4), round(minor, 4)]).encode('ascii')).hexdigest()[:24]
            record = dict(id=key, kind='formed_bridge' if major >= 2 * minor else 'emboss',
                          world_center=center, normal=side, direction=_point_list(matrix.T @ axis, 7) if axis is not None else None,
                          footprint=_point_list((major, minor), 4), offset=round(max(caps), 4),
                          status='needs_confirmation' if len(caps) == 1 else 'ambiguous',
                          evidence='内圈与局部成形面拓扑相连，沿板面外法向在凸出面内验证到实体材料。')
            if key in found:
                record['status'] = 'ambiguous'
            if i in frames and 'drawing_origin' in part:
                _flat_witness(record, frames[i], part, ring)
            found[key] = record
    return sorted(found.values(), key=lambda item: (item['world_center'], item['normal']))


def _dimension(value, label):
    if type(value) not in (int, float) or not math.isfinite(value) or value <= .001:
        raise ValueError(f'{label}须填写大于 0.001 mm 的工装实际尺寸。')
    return float(value)


def _vector(value, label):
    if (not isinstance(value, (list, tuple)) or len(value) != 2 or
            any(type(v) not in (int, float) or not math.isfinite(v) or abs(v) > 1e6 for v in value)):
        raise ValueError(f'请在当前展开图确认{label}的两个分量。')
    return np.asarray(value, dtype=float)


def place_tool(candidate, *, tool, confirmation):
    """Form a PUNCH payload using order-confirmed tool geometry and coordinates."""
    name, tool_source, order_source = tool.get('name'), tool.get('source'), confirmation.get('source')
    if any(not isinstance(s, str) or not s.strip() for s in (name, tool_source, order_source)):
        raise ValueError('请填写数冲模具名称、尺寸来源及本单定位依据。')
    if candidate.get('status') == 'ambiguous':
        raise ValueError('同一处有多个成形面，需先在当前工件上辨明数冲位置。')
    length = _dimension(tool.get('length'), '长度')
    center = _vector(confirmation.get('center'), '工位中心')
    direction = _vector(confirmation.get('direction'), '模具轴线方向')
    if np.linalg.norm(direction) < 1e-7:
        raise ValueError('数冲模具轴线方向不可为零。')
    axis = _unit(direction)
    if 'flat_center' in candidate and np.linalg.norm(center - candidate['flat_center']) > ALIGN_MM:
        raise ValueError('所选中心与当前已配准工位不一致。')
    if 'flat_direction' in candidate and abs(float(axis @ candidate['flat_direction'])) < .99985:
        raise ValueError('所选方向与当前已配准工位轴线不一致。')
    excluded = confirmation.get('exclude_contour')
    if excluded is not None and (not isinstance(excluded, str) or not re.fullmatch(r'C[0-9a-f]{64}', excluded) or
                                 excluded != candidate.get('inner_contour')):
        raise ValueError('只可移出本工位唯一配准且已确认的切割内圈。')
    start, end = center - axis * length / 2, center + axis * length / 2
    shape = tool.get('shape')
    if shape == 'axis':
        segments = [(start, end)]
        dimensions = f'轴线长 {length:g} mm'
    elif shape == 'rectangle':
        width = _dimension(tool.get('width'), '宽度')
        across = np.array([-axis[1], axis[0]]) * width / 2
        points = [start - across, end - across, end + across, start + across]
        segments = list(zip(points, points[1:] + points[:1]))
        dimensions = f'{length:g} × {width:g} mm'
    else:
        raise ValueError('请选择数冲模具轴线或四边外框模板。')
    processes = [dict(kind='punch', view='flat', label=f'数冲 {name.strip()}',
                      **dict(zip(LINE_FIELDS, _point_list([*a, *b])))) for a, b in segments]
    evidence = f'数冲 {name.strip()}，{dimensions}。工装依据《{tool_source.strip()}》，定位依据《{order_source.strip()}》。'
    return dict(processes=processes, excluded_inner_contours=[excluded] if excluded else [], evidence=evidence)
