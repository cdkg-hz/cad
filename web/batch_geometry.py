"""Locate placed STEP sheet neighbours and their contact geometry on a current blank."""
from collections import defaultdict
from functools import lru_cache
from hashlib import file_digest, sha256
import json
import math
import os
from pathlib import Path
from threading import Lock

import numpy as np
from OCP.Bnd import Bnd_Box
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
from OCP.BRepGProp import BRepGProp
from OCP.GeomAbs import GeomAbs_Line
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopTools import TopTools_ListOfShape
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Pnt
from shapely.geometry import LineString, MultiPoint, Polygon

from assembly_geometry import named_occurrences
from geometry import (NeedsExpert, basis, bend_graph, is_flat, items, ordinary_bend_conditions,
                      parallel_faces, read_face, read_source_solids, vec)
from intake_parts import source_unit


CONTACT_EPS = .001
LAYOUT_EPS = .02
_SOURCE_LOCK = Lock()


def _id(kind, *identity):
    seed = json.dumps(identity, separators=(',', ':'), ensure_ascii=True).encode('ascii')
    return kind + sha256(seed).hexdigest()[:20]


def _coordinates(points, digits=6):
    return np.round(np.asarray(points, dtype=float), digits).tolist()


def _file_stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _source_identity(source):
    stamp = _file_stamp(source.stat())
    with source.open('rb') as stream:
        opened = _file_stamp(os.fstat(stream.fileno()))
        digest = file_digest(stream, 'sha256').hexdigest()
        if _file_stamp(os.fstat(stream.fileno())) != opened or _file_stamp(source.stat()) != stamp:
            raise ValueError('STEP 内容在读取时发生变化，请刷新后重试。')
    return stamp, digest


@lru_cache(maxsize=2)
def _parsed_source(source, identity):
    solids, _, _ = read_source_solids(source)
    names = named_occurrences(source, solids)
    if _source_identity(source) != identity:
        raise ValueError('STEP 内容在解析时发生变化，请刷新后重试。')
    return tuple(solids), tuple(names)


def _read_faces(solid):
    return [(face, read_face(face)) for face in items(solid, TopAbs_FACE, TopoDS.Face_s)]


def _bounds(solid):
    box = Bnd_Box()
    BRepBndLib.Add_s(solid, box, False)
    return box


def _eligible_sheet(solid, faces):
    """A declared board still needs a real opposite stock face in the STEP."""
    try:
        root, mate, thickness = parallel_faces(faces)
        if is_flat(solid, faces, root, mate, thickness):
            return True
        graph = bend_graph(faces, thickness)
        return bool(ordinary_bend_conditions(faces, (root, mate), graph, thickness))
    except NeedsExpert:
        return False


def _planar_polygon(face, matrix, offset=0):
    rings = [ring @ matrix.T + offset for ring in face['rings']]
    return Polygon(rings[0], rings[1:])


def _matching_frame(frames, faces, index, thickness):
    candidate = faces[index]
    mapped = []
    for frame in frames:
        normal = np.asarray(frame['normal'])
        center = np.asarray(frame['center'])
        matrix, offset = np.asarray(frame['matrix']), np.asarray(frame['offset'])
        witnesses = [face for face in faces if 'n' in face and
                     math.isclose(face['area'], frame['area'], rel_tol=1e-8, abs_tol=.001) and
                     np.linalg.norm(face['n']-normal) < 1e-7 and
                     np.linalg.norm(face['center']-center) < CONTACT_EPS]
        if (len(witnesses) != 1 or matrix.shape != (2, 3) or offset.shape != (2,) or
                not np.all(np.isfinite(offset)) or
                not np.allclose(matrix @ matrix.T, np.eye(2), atol=1e-7, rtol=0) or
                np.linalg.norm(matrix @ normal) > 1e-7):
            continue
        witness, = witnesses
        if witness is candidate:
            mapped.append((True, matrix, offset))
            continue
        if (not thickness or witness['n'] @ candidate['n'] > -.9999999 or
                abs(abs((candidate['origin']-center) @ normal) - thickness) > CONTACT_EPS):
            continue
        # Opposite skin of the same panel. Require coincident projected
        # material (within sampling tolerance) before transferring across stock.
        a, b = (_planar_polygon(face, matrix) for face in (witness, candidate))
        if (a.is_valid and b.is_valid and a.symmetric_difference(b).area <=
                max(.001, CONTACT_EPS * (a.length + b.length))):
            mapped.append((False, matrix, offset))
    choices = [(matrix, offset) for direct, matrix, offset in mapped
               if direct or not any(row[0] for row in mapped)]
    return choices[0] if len(choices) == 1 else None


def _common(a, b):
    # Cached B-reps are shared between catalog calls. Keep any tolerance
    # adjustments and split edges created by the operation in its result.
    arguments, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
    arguments.Append(a)
    tools.Append(b)
    overlap = BRepAlgoAPI_Common()
    overlap.SetArguments(arguments)
    overlap.SetTools(tools)
    overlap.SetNonDestructive(True)
    overlap.Build()
    if not overlap.IsDone():
        raise ValueError('STEP 接触边的几何求交失败，请核对源模型。')
    return overlap.Shape()


def _contact_patches(host_faces, neighbours):
    """Return coplanar opposing material patches with nonzero exact overlap."""
    candidates = defaultdict(list)
    for index, (host_shape, host) in enumerate(host_faces):
        if 'n' not in host:
            continue
        normal = host['n']
        plane = float(host['origin'] @ normal)
        axes = basis(normal)
        host_polygon = _planar_polygon(host, axes)
        if not host_polygon.is_valid:
            continue
        for member, faces in neighbours.items():
            for shape, face in faces:
                if ('n' not in face or normal @ face['n'] > -.9999999 or
                        abs(face['origin'] @ normal - plane) > CONTACT_EPS):
                    continue
                projection = _planar_polygon(face, axes)
                if not projection.is_valid or not host_polygon.intersects(projection):
                    continue
                props = GProp_GProps()
                BRepGProp.SurfaceProperties_s(_common(host_shape, shape), props)
                if props.Mass() > CONTACT_EPS ** 2:
                    candidates[index].append((member, face))
    return candidates


def _endpoints(curve):
    return np.array([vec(curve.Value(t)) for t in (curve.FirstParameter(), curve.LastParameter())])


def _local_ends(points, name):
    placement = np.asarray(name['placement']['matrix'])
    rotation = placement[:, :3]
    if not np.allclose(rotation.T @ rotation, np.eye(3), atol=1e-8, rtol=0):
        raise ValueError('STEP 装配实例的位置变换无法确认，请重新导出装配。')
    local = (points - placement[:, 3]) @ rotation
    return sorted(tuple(round(float(value), 4) or 0 for value in point) for point in local)


def _straight_edges(face):
    return (_endpoints(curve) for wire in face['wires'] for curve in wire
            if curve.GetType() == GeomAbs_Line)


def _covered_contact_edges(world, points, host, matrix, offset, interior, stock):
    """Clip source lines against the analytic STEP face when they approach a cutout."""
    if interior.covers(LineString(points)):
        pieces = [world]
    else:
        shape = BRepBuilderAPI_MakeEdge(*[gp_Pnt(*point) for point in world]).Edge()
        common = _common(host, shape)
        pieces = [_endpoints(BRepAdaptor_Curve(edge)) for edge in items(common, TopAbs_EDGE, TopoDS.Edge_s)]
    for piece in pieces:
        flat = piece @ matrix.T + offset
        if math.dist(*flat) > CONTACT_EPS and stock.covers(LineString(flat)):
            yield piece, flat


def _no_candidates(message):
    return dict(groups=[], footprints=[], contacts=[], warning=message)


def inspect_batch_geometry(source: Path, number: int, detail: dict, config: dict) -> dict:
    """Read source occurrences in world mm and locate them in the saved flat frame."""
    target = next((part for part in detail.get('parts', []) if part['n'] == number), {})
    title = f'零件 #{number:02d}'
    if target.get('source_n') is not None or target.get('forming_parent') is not None:
        return _no_candidates(f'{title} 是分件或补充下料件，请选择原 STEP 实体。')
    if target.get('state') not in ('draft', 'auto') or not target.get('preview'):
        return _no_candidates(f'请先为{title}生成可核对的展开图。')
    if target.get('kind') == '手绘板件':
        return _no_candidates(f'{title}使用手绘轮廓，请先从 STEP 重新展开该零件。')
    if not target.get('flat_frames'):
        return _no_candidates(f'{title}的旧展开缺少坐标基准。请点「重新计算本单」，或在逐件工作台点「重新计算」，重新展开后再打开批量候选。')

    try:
        original = Path(source).resolve(strict=True)
        identity = _source_identity(original)
        if config.get('source_sha256') and config['source_sha256'] != identity[1]:
            return _no_candidates('原 STEP 内容已变化，请重新上传原件。')
        # Serialize cache misses as well as the cache lookup so simultaneous
        # requests for different positions reuse the same STEP transfer.
        with _SOURCE_LOCK:
            solids, names = _parsed_source(original, identity)
    except (OSError, ValueError, RuntimeError) as exc:
        return _no_candidates(f'无法读取或唯一对应原 STEP 装配实例。请核对源文件并重新计算。{exc}')
    if not 1 <= number <= len(solids):
        return _no_candidates(f'{title}无法对应原 STEP 实体，请重新导入。')
    for part in detail['parts']:
        n = part['n']
        if (1 <= n <= len(names) and any(part.get(key) != names[n-1][key] for key in
                                        ('occurrence_key', 'definition_id', 'sub_solid', 'placement'))):
            return _no_candidates(f'{title}无法确认本版结果对应的 STEP 装配位置，请重新展开。')
    host_solid = solids[number-1]
    try:
        host_faces = _read_faces(host_solid)
    except NeedsExpert as exc:
        return _no_candidates(f'{title}的源面无法核对。{exc}')
    host_bounds = _bounds(host_solid)
    host_bounds.Enlarge(CONTACT_EPS)
    by_number = {part['n']: part for part in detail['parts']}
    neighbours = {}
    for member, (solid, name) in enumerate(zip(solids, names, strict=True), 1):
        if member == number:
            continue
        decision = config.get('decisions', {}).get(str(member), {})
        if (decision.get('supply') in ('buy', 'outsource') or
                (not decision.get('supply') and source_unit(name)[0]) or
                config.get('part_edits', {}).get(str(member), {}).get('classification') == 'buy' or
                host_bounds.IsOut(_bounds(solid))):
            continue
        row = by_number.get(member, {})
        try:
            faces = _read_faces(solid)
        except NeedsExpert:
            continue
        if (row.get('kind') == '原生展开' and row.get('flat_frames') or
                _eligible_sheet(solid, [face for _, face in faces])):
            neighbours[member] = faces

    patches = _contact_patches(host_faces, neighbours)
    if not patches:
        return _no_candidates(f'{title}没有测得与其它钣金零件接触的板面。')
    if len(patches) != 1:
        return _no_candidates(f'{title}的多个板面有钣金接触，无法唯一确定加工面。请核对接触侧后手动选线。')
    (index, touching), = patches.items()
    host_shape, host = host_faces[index]
    frame = _matching_frame(target['flat_frames'], [face for _, face in host_faces], index, target.get('thickness'))
    if frame is None:
        return _no_candidates(f'{title}的接触面无法唯一映射到当前展开。请以接触面为固定面重新展开，或手动选线。')
    matrix, offset = frame
    region = _planar_polygon(host, matrix, offset)
    stock = Polygon(target['preview'][0], target['preview'][1:])
    if not (region.is_valid and stock.is_valid):
        return _no_candidates(f'{title}的接触面或当前切割轮廓无法核对，请重新展开。')

    # The inset exceeds STEP curve sampling deflection. Edges near its
    # perimeter are intersected with the original face rather than the inset.
    interior, stock_check = region.buffer(-.004), stock.buffer(LAYOUT_EPS)
    groups, footprints, contacts, lengths = {}, [], {}, {}
    for member in sorted({member for member, _ in touching}):
        name = names[member-1]
        identity = name['definition_id'], name['sub_solid']
        group = groups.setdefault(identity, dict(id=_id('G', *identity), label='', members=[]))
        group['members'].append(member)
        projected = np.concatenate([ring @ matrix.T + offset for _, face in neighbours[member]
                                    for ring in face['rings']])
        hull = MultiPoint(projected).convex_hull
        if hull.geom_type != 'Polygon':
            return _no_candidates(f'接触件 #{member:02d} 的投影范围无法确认。')
        footprint = dict(member=member, group=group['id'], points=_coordinates(hull.exterior.coords[:-1]),
                         straight_edges=[])
        footprints.append(footprint)
        if not group['label']:
            corners = list(hull.minimum_rotated_rectangle.exterior.coords)
            width, height = sorted([math.dist(*corners[:2]), math.dist(*corners[1:3])], reverse=True)
            lengths[group['id']] = width
            width, height = (f'{dimension:.3f}'.rstrip('0').rstrip('.') for dimension in (width, height))
            group['label'] = f'投影 {width} × {height} mm'
        for _, face in (patch for patch in touching if patch[0] == member):
            for world in _straight_edges(face):
                projected = world @ matrix.T + offset
                if math.dist(*projected) <= CONTACT_EPS:
                    continue
                footprint['straight_edges'].append(_coordinates(projected))
                family = _id('F', group['id'], _local_ends(world, name))
                for piece, points in _covered_contact_edges(world, projected, host_shape, matrix, offset,
                                                             interior, stock_check):
                    id_ = _id('W', name['occurrence_key'], family, _local_ends(piece, name))
                    contacts[id_] = dict(id=id_, group=group['id'], member=member, family=family,
                                         points=_coordinates(sorted(points.tolist())))
    warning = '' if contacts else '已找到钣金接触面，未找到完全落在板料上的直线接触边。'
    catalog = dict(groups=list(groups.values()), footprints=footprints, contacts=list(contacts.values()),
                   warning=warning,
                   contact_plane=dict(normal=_coordinates(host['n']), center=_coordinates(host['center'])),
                   frame_region=[_coordinates(wire.coords) for wire in [region.exterior, *region.interiors]],
                   stock=target['preview'])
    if len(groups) == 2 and max(lengths.values()) - min(lengths.values()) > LAYOUT_EPS:
        try:
            _layout_bounds(footprints)
        except ValueError:
            pass
        else:
            longer, shorter = sorted(groups.values(), key=lambda group: lengths[group['id']], reverse=True)
            longer['label'] = '长加筋 · ' + longer['label']
            shorter['label'] = '短加筋 · ' + shorter['label']
    return catalog


def _rectangular_footprint(footprint):
    polygon = Polygon(footprint['points'])
    rectangle = polygon.minimum_rotated_rectangle
    error = f"接触件 #{footprint['member']:02d} 未形成可核对的长条投影，请核对所选零件组。"
    if not polygon.is_valid or rectangle.geom_type != 'Polygon':
        raise ValueError(error)
    if rectangle.symmetric_difference(polygon).area > max(.001, LAYOUT_EPS * rectangle.length):
        raise ValueError(error)
    corners = np.asarray(rectangle.exterior.coords[:4])
    sides = corners[[1, 2]] - corners[:2]
    lengths = np.linalg.norm(sides, axis=1)
    major, minor = np.argsort(lengths)[::-1]
    if lengths[major] <= 1.5 * lengths[minor]:
        raise ValueError(error)
    # The two long outer sides must have actual, straight contact-edge
    # witnesses. Rectangular bounding boxes alone can include empty space.
    edges = [LineString(edge) for edge in footprint['straight_edges']]
    for i in (int(major), int(major)+2):
        side = LineString([corners[i], corners[(i+1) % 4]])
        if not any(edge.buffer(LAYOUT_EPS).covers(side) for edge in edges):
            raise ValueError(error)
    return corners, sides[major] / lengths[major]


def _layout_bounds(footprints):
    rectangles = [_rectangular_footprint(row) for row in footprints]
    axis = rectangles[0][1]
    if axis[np.argmax(abs(axis))] < 0:
        axis = -axis
    axes = np.stack([axis, [-axis[1], axis[0]]])
    horizontal, vertical = [], []
    for corners, major in rectangles:
        aligned = abs(major @ axis)
        if aligned > .9999999:
            bounds = horizontal
        elif aligned < 1e-6:
            bounds = vertical
        else:
            raise ValueError('所选零件的投影没有形成两组垂直的长边，请重新选择。')
        projected = corners @ axes.T
        bounds.append(np.array([projected.min(axis=0), projected.max(axis=0)]).T)
    if len(horizontal) == 3 and len(vertical) == 2:
        horizontal, vertical = [b[::-1] for b in vertical], [b[::-1] for b in horizontal]
        axes = axes[::-1]
    if len(horizontal) != 2 or len(vertical) != 3:
        raise ValueError('请选择能形成四边外框及一根中间加筋的零件组。')
    upper, lower = sorted(horizontal, key=lambda bounds: bounds[1][0])
    left, middle, right = sorted(vertical, key=lambda bounds: bounds[0][0])
    x0, x1 = left[0][0], right[0][1]
    y0, y1 = upper[1][0], lower[1][1]
    if (upper[1][1] >= lower[1][0] or left[0][1] >= middle[0][0] or middle[0][1] >= right[0][0] or
            any(not np.allclose(b[0], [x0, x1], atol=LAYOUT_EPS, rtol=0) for b in horizontal) or
            any(b[1][0] < y0-LAYOUT_EPS or b[1][0] > upper[1][1]+LAYOUT_EPS or
                b[1][1] > y1+LAYOUT_EPS or b[1][1] < lower[1][0]-LAYOUT_EPS for b in vertical)):
        raise ValueError('外框与中间加筋的投影端部未对齐，不能唯一确定四个角和中间直边。')
    return axes, (x0, x1), (y0, y1), middle


def frame_marks(catalog: dict, group_ids: list[str], length: float) -> list[dict]:
    """Return all independently selectable arms from a verified frame layout."""
    if type(length) not in (int, float) or not math.isfinite(length) or length <= CONTACT_EPS:
        raise ValueError('请输入大于 0.001 mm 的有效定位线长度。')
    if not group_ids or len(set(group_ids)) != len(group_ids):
        raise ValueError('请选择用于生成框架定位的零件组。')
    if not set(group_ids) <= {group['id'] for group in catalog['groups']}:
        raise ValueError('所选零件组已经失效，请刷新候选后重新选择。')
    footprints = [row for row in catalog['footprints'] if row['group'] in group_ids]
    axes, (x0, x1), (y0, y1), middle = _layout_bounds(footprints)
    limit = min(x1-x0, y1-y0) / 2
    if length > limit + CONTACT_EPS:
        raise ValueError(f'定位线长度不能超过 {limit:.3f} mm，否则同侧两端的定位线会重叠。')
    key = sorted(group_ids)
    region, stock = (Polygon(rings[0], rings[1:]).buffer(LAYOUT_EPS)
                     for rings in (catalog['frame_region'], catalog['stock']))
    marks = []

    def add(start, end, role, *location):
        points = _coordinates(np.array([start, end]) @ axes)
        line = LineString(points)
        row = dict(id=_id('M', key, *location), role=role, points=points)
        if not (region.covers(line) and stock.covers(line)):
            row['problem'] = '定位线经过板外、孔位或切口，请取消这条线或调整长度。'
        marks.append(row)

    for i, (x, dx) in enumerate(((x0, length), (x1, -length))):
        for j, (y, dy) in enumerate(((y0, length), (y1, -length))):
            add([x, y], [x+dx, y], 'corner', i, j, 'x')
            add([x, y], [x, y+dy], 'corner', i, j, 'y')
    for i, x in enumerate(middle[0]):
        add([x, middle[1][0]], [x, middle[1][1]], 'middle', 'middle', i)
    return marks
