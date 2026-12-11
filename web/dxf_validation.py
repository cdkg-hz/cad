"""Measure the serialized manufacturing drawing against the run's cut geometry."""
from collections import Counter, defaultdict
from hashlib import sha256
import io
from itertools import pairwise
import math

import ezdxf
from shapely import set_precision
from ezdxf import bbox
from ezdxf.filemanagement import dxf_stream_info
from ezdxf.lldxf.tagger import binary_tags_loader
from ezdxf.lldxf.validator import is_dxf_stream
from shapely.errors import GEOSException
from shapely.geometry import LineString, Polygon
from shapely.strtree import STRtree

from cad_edits import ARC_FIELDS, FLAT_PROCESS_LAYERS, _fit_circle, arc_entity_geometry, arc_geometry, same_arc
from profile_measure import CHORD_MM, JOIN_MM, join_cut_paths, overlaps_straight_segment, points_of

SCHEMA = 1
READBACK_MM = .001
SIZE_MM = .01  # The reported size also includes rounding and STEP curve sampling.
PREVIEW_MM = .04  # The display contour has already been simplified by .025 mm.
ZERO_MM = 1e-9
ALLOWED = {
    'CUT': {'LINE', 'LWPOLYLINE', 'POLYLINE', 'CIRCLE', 'ARC', 'ELLIPSE', 'SPLINE'},
    'CUT_OPEN': {'LINE'},
    'MARK': {'POINT', 'LINE', 'CIRCLE', 'ARC'},
    'PUNCH': {'POINT', 'LINE', 'CIRCLE', 'ARC'},
}


class FinalDxfError(ValueError):
    def __init__(self, report):
        self.report = report
        message = '；'.join(dict.fromkeys(row['message'] for row in report['failures']))
        super().__init__(f"零件 {report['part']} 切割图校验失败：{message}")


def new_report(path, part, job):
    job = job or {}
    recorded = part.get('dxf_validation') or {}
    return dict(schema=SCHEMA, part=part['n'], source_file=path.name, source_dxf_sha256=None,
                source_step_sha256=job.get('digest'), run=job.get('run'), revision=job.get('revision'),
                algorithm_version=job.get('work_version') or recorded.get('algorithm_version'),
                definition_id=part.get('definition_id'),
                occurrence_key=part.get('occurrence_key'), basis=part.get('draw_basis', part.get('basis')),
                material=part.get('material'), thickness_mm=part.get('thickness'), sha256=None,
                tolerances_mm=dict(readback=READBACK_MM, join=JOIN_MM, chord=CHORD_MM,
                                   expected_size=SIZE_MM, preview=PREVIEW_MM, zero_length=ZERO_MM),
                expected=None, measured=None, passed=False, failures=[])


def fail(report, code, message, **detail):
    report['passed'] = False
    report['failures'].append(dict(code=code, message=message, **detail))


def read_document(data, report, stage):
    try:
        if data.startswith(b'AutoCAD Binary DXF\r\n\x1a\x00'):
            doc = ezdxf.document.Drawing.load(binary_tags_loader(data))
        else:
            signature = io.StringIO(data.decode('latin1'), newline=None)
            ending = [line.strip() for line in data[-64:].rstrip().splitlines()[-2:]]
            if not is_dxf_stream(signature) or ending != [b'0', b'EOF']:
                raise ValueError('DXF 缺少段头或 EOF 标签')
            signature.seek(0)
            info = dxf_stream_info(signature)
            doc = ezdxf.read(io.StringIO(data.decode(info.encoding, errors='surrogateescape'), newline=None))
        audit = doc.audit()
    except (ezdxf.DXFError, ValueError, TypeError, IndexError, OverflowError) as exc:
        fail(report, 'unreadable_dxf', '无法读回 DXF', stage=stage, actual=str(exc))
        raise FinalDxfError(report) from exc
    if audit.errors or audit.fixes:
        fail(report, 'dxf_audit', 'DXF 读回需要修复', stage=stage,
             actual=[str(item.message) for item in [*audit.errors, *audit.fixes]])
    return doc


def _xy(point):
    if not all(math.isfinite(value) for value in point) or abs(point.z) >= 1e-5:
        raise ValueError('坐标为非有限数值或离开展开平面')
    return point.x, point.y


def _cut_points(entity):
    kind = entity.dxftype()
    if kind in ('CIRCLE', 'ARC') and entity.dxf.radius <= ZERO_MM:
        raise ValueError('切割圆或圆弧半径须为正')
    if kind == 'POLYLINE' and not (entity.is_2d_polyline or entity.is_3d_polyline):
        raise ValueError('切割轮廓须为平面多段线')
    vertices = []
    if kind == 'LWPOLYLINE':
        vertices = list(entity.vertices())
    elif kind == 'POLYLINE':
        vertices = [tuple(v.dxf.location) for v in entity.vertices]
    if kind in ('LWPOLYLINE', 'POLYLINE'):
        if (len(vertices) < 2 or any(math.dist(a, b) <= ZERO_MM for a, b in pairwise(vertices)) or
                entity.is_closed and math.dist(vertices[0], vertices[-1]) <= ZERO_MM):
            return []
    if kind == 'LINE':
        coords = [_xy(entity.dxf.start), _xy(entity.dxf.end)]
    else:
        coords = points_of(entity)
    if any(math.dist(a, b) <= ZERO_MM for a, b in pairwise(coords)):
        return []
    return coords


def _process_values(entity):
    kind = entity.dxftype()
    if kind == 'POINT':
        return _xy(entity.dxf.location)
    if kind == 'LINE':
        return (*_xy(entity.dxf.start), *_xy(entity.dxf.end))
    if kind == 'CIRCLE':
        if abs(abs(entity.dxf.extrusion.z) - 1) > 1e-8:
            raise ValueError('工艺圆离开展开平面')
        return (*_xy(entity.ocs().to_wcs(entity.dxf.center)), entity.dxf.radius)
    if abs(entity.dxf.extrusion.z - 1) > 1e-8:
        raise ValueError('工艺圆弧坐标轴与展开平面不一致')
    _xy(entity.ocs().to_wcs(entity.dxf.center))
    return arc_entity_geometry(entity)


def process_geometry(process):
    if process.get('geometry') == 'arc':
        return 'ARC', arc_geometry(process.get(key) for key in ARC_FIELDS)
    if process.get('geometry') == 'circle':
        return 'CIRCLE', (process['x'], process['y'], process['radius'])
    if process.get('x2') is not None and process.get('y2') is not None:
        return 'LINE', tuple(process[key] for key in ('x', 'y', 'x2', 'y2'))
    return 'POINT', (process['x'], process['y'])


def same_process(first, second, tolerance=READBACK_MM):
    kind, a = first
    other, b = second
    if kind != other:
        return False
    if kind == 'ARC':
        return same_arc(a, b, tolerance)
    if kind == 'LINE' and math.dist(a, (*b[2:], *b[:2])) <= tolerance:
        return True
    return math.dist(a, b) <= tolerance


def matches_process(entity, process):
    return same_process((entity.dxftype(), _process_values(entity)), process_geometry(process))


def _measure(doc, report, stage):
    insunits = doc.header.get('$INSUNITS')
    if insunits != 4:
        fail(report, 'units', '切割图单位不是毫米', stage=stage, expected=4, actual=insunits)
    paths = []
    cutters = []
    operations = defaultdict(list)
    layers = Counter()
    cut_entities = []
    circular_features = []
    for entity in doc.modelspace():
        layer, kind, handle = entity.dxf.layer, entity.dxftype(), entity.dxf.handle
        layers[layer] += 1
        if kind not in ALLOWED.get(layer, ()) or layer not in doc.layers:
            fail(report, 'entity_layer', '切割图含不支持的实体或图层', stage=stage, layer=layer,
                 entity=kind, handle=handle)
            continue
        layer_def = doc.layers.get(layer)
        if layer_def.is_off() or layer_def.is_frozen() or entity.dxf.get('invisible', 0):
            fail(report, 'entity_layer', '生产工序图层或实体不可见', stage=stage, layer=layer, handle=handle)
        try:
            if layer in ('CUT', 'CUT_OPEN'):
                coords = _cut_points(entity)
                if not coords:
                    fail(report, 'zero_length', '切割实体含零长割线', stage=stage, layer=layer, handle=handle)
                    continue
                line = LineString(coords)
                if not line.is_simple:
                    fail(report, 'self_intersection', '切割线自交', stage=stage, layer=layer, handle=handle)
                cutters.append((handle, line, layer=='CUT_OPEN'))
                if layer == 'CUT':
                    cut_entities.append(entity)
                    paths.append((handle, coords))
                    if kind == 'CIRCLE':
                        circular_features.append(_process_values(entity))
                    elif kind == 'LWPOLYLINE' and entity.closed and not entity.has_arc:
                        feature = _fit_circle(coords)
                        if feature:
                            circular_features.append(feature)
                    continue
            values = _process_values(entity)
            if (not all(math.isfinite(v) for v in values) or
                    kind == 'LINE' and math.dist(values[:2], values[2:]) <= ZERO_MM or
                    kind == 'CIRCLE' and values[2] <= ZERO_MM):
                raise ValueError('工艺实体数值无效或长度为零')
            operations[layer].append((kind, values))
        except (ezdxf.DXFError, GEOSException, ValueError, TypeError, IndexError, OverflowError) as exc:
            fail(report, 'entity_geometry', '图形实体无法测量', stage=stage, layer=layer,
                 handle=handle, actual=str(exc))

    # Check overlaps before joining so a duplicated segment cannot disappear into a ring.
    geometries = [entry[1] for entry in cutters]
    tree = STRtree(geometries)
    for left, right in tree.query(geometries, predicate='dwithin', distance=JOIN_MM).T if geometries else ():
        if left >= right:
            continue
        a, b = geometries[left], geometries[right]
        handles = [cutters[left][0], cutters[right][0]]
        if cutters[left][2]:
            overlap=overlaps_straight_segment(a,b)
        elif cutters[right][2]:
            overlap=overlaps_straight_segment(b,a)
        else:
            overlap=a.intersection(b).length>JOIN_MM
        if overlap:
            fail(report, 'duplicate_cut', '切割线有重叠段', stage=stage, handles=handles)
        elif a.crosses(b):
            fail(report, 'self_intersection', '切割线相交', stage=stage, handles=handles)

    loops, duplicates = join_cut_paths(paths)
    for handle in duplicates:
        if not any(row.get('code') == 'duplicate_cut' and handle in row.get('handles', [])
                   for row in report['failures'] if row.get('stage') == stage):
            fail(report, 'duplicate_cut', '切割线重复', stage=stage, handle=handle)
    rings = [line for line in loops if line.is_ring]
    unclosed = [line for line in loops if not line.is_closed]
    if unclosed:
        fail(report, 'open_cut', 'CUT 层含未闭合割线', stage=stage,
             actual=[dict(start=list(line.coords[0]), end=list(line.coords[-1])) for line in unclosed])
    if any(line.is_closed and not line.is_ring for line in loops):
        fail(report, 'self_intersection', '闭合切割线自交', stage=stage)
    rings.sort(key=lambda ring: (-Polygon(ring).area, ring.bounds))
    outer, *inner = rings or [None]
    outlines = 0
    if outer is not None:
        plate = Polygon(outer)
        outlines = 1 + sum(not plate.contains(Polygon(ring)) for ring in inner)
        touching = inner and any(left != right for left, right in
                                 STRtree(inner).query(inner, predicate='intersects').T)
        if (not Polygon(outer, inner).is_valid or touching or
                not all(plate.contains_properly(Polygon(ring)) for ring in inner)):
            fail(report, 'invalid_topology', '外轮廓或内圈相接、相交或包围另一内圈', stage=stage)
    if outlines != 1:
        fail(report, 'outer_count', '须有一个闭合外轮廓', stage=stage, expected=1, actual=outlines)
    exact_box = bbox.extents(cut_entities)
    bounds = ([exact_box.extmin.x, exact_box.extmin.y, exact_box.extmax.x, exact_box.extmax.y]
              if exact_box.has_data else None)
    summary = dict(units=insunits, layers=dict(sorted(layers.items())), outer_loops=outlines,
                   inner_loops=len(inner), open_cut_loops=len(unclosed), bounds_mm=bounds,
                   size_mm=[bounds[2] - bounds[0], bounds[3] - bounds[1]] if bounds else None,
                   outer=_ring_dimensions(outer) if outer is not None else None,
                   inner=[_ring_dimensions(ring) for ring in inner], operations=dict(operations),
                   circle_features_mm=[dict(center_mm=[float(x), float(y)], diameter_mm=2*float(r))
                                       for x, y, r in circular_features])
    return summary, outer, inner, operations


def _ring_dimensions(ring):
    x0, y0, x1, y1 = ring.bounds
    return dict(bounds_mm=[x0, y0, x1, y1], center_mm=[(x0+x1)/2, (y0+y1)/2],
                size_mm=[x1-x0, y1-y0])


def _compare_contours(report, expected, actual, tolerance, stage):
    expected_outer, expected_inner = expected
    actual_outer, actual_inner = actual
    comparison = dict(outer_gap_mm=None, inner_matches=[])
    if expected_outer is not None and actual_outer is not None:
        gap = expected_outer.hausdorff_distance(actual_outer)
        comparison['outer_gap_mm'] = gap
        if gap > tolerance:
            fail(report, 'outer_geometry', '外轮廓与预期几何不一致', stage=stage, actual=gap, expected=tolerance)
    if len(expected_inner) != len(actual_inner):
        fail(report, 'hole_count', '切割内圈数量与预期不一致', stage=stage,
             expected=len(expected_inner), actual=len(actual_inner))
    if not expected_inner or not actual_inner:
        return comparison
    remaining = set(range(len(actual_inner)))
    tree = STRtree(actual_inner)
    for index, expected_ring in enumerate(expected_inner):
        candidates = [(int(i), expected_ring.hausdorff_distance(actual_inner[i]))
                      for i in tree.query(expected_ring, predicate='dwithin', distance=tolerance) if int(i) in remaining]
        matches = [(i, gap) for i, gap in candidates if gap <= tolerance]
        if len(matches) == 1:
            (actual_index, gap), = matches
            remaining.remove(actual_index)
            comparison['inner_matches'].append(dict(expected_index=index, measured_index=actual_index, gap_mm=gap))
        else:
            fail(report, 'hole_geometry', '切割内圈缺失或尺寸、位置有变化', stage=stage,
                 expected=_ring_dimensions(expected_ring), matching_count=len(matches))
    return comparison


def _compare_operations(report, expected, actual):
    for layer in ('MARK', 'PUNCH', 'CUT_OPEN'):
        remaining = list(actual.get(layer, ()))
        for operation in expected.get(layer, ()):
            index = next((i for i, shape in enumerate(remaining) if same_process(operation, shape)), None)
            if index is None:
                fail(report, 'process_geometry', f'{layer} 层缺少预期工艺图形', layer=layer, expected=operation)
            else:
                remaining.pop(index)
        for operation in remaining:
            fail(report, 'process_geometry', f'{layer} 层含多余、重复或位置不符的工艺图形', layer=layer, actual=operation)


def _compare_intent(report, part, measured, outer, inner, stage):
    expected_size = part.get('size')
    actual_size = measured['size_mm']
    bounds = measured['bounds_mm']
    if (expected_size is not None and (actual_size is None or
            max(abs(a-b) for a, b in zip(expected_size, actual_size, strict=True)) > SIZE_MM or
            max(abs(coord) for coord in bounds[:2]) > SIZE_MM)):
        fail(report, 'dimensions', '切割图范围与展开尺寸不一致', stage=stage,
             expected=expected_size, actual=actual_size, actual_bounds_mm=bounds)
    if type(part.get('holes')) is int and part['holes'] != len(inner):
        fail(report, 'hole_count', '切割内圈数量与展开记录不一致', stage=stage, expected=part['holes'], actual=len(inner))
    if part.get('preview'):
        recorded = [LineString(coords) for coords in part['preview']]
        _compare_contours(report, (recorded[0], recorded[1:]), (outer, inner), PREVIEW_MM, stage + '_vs_run')
    for feature in part.get('hole_features') or []:
        center = feature['x'], feature['y']
        if not any(math.dist(center, circle['center_mm']) <= READBACK_MM and
                   abs(feature['diameter'] - circle['diameter_mm']) <= READBACK_MM
                   for circle in measured['circle_features_mm']):
            fail(report, 'hole_geometry', '记录的圆孔未按孔径和孔位读回', stage=stage, expected=feature)


def source_geometry(doc, part, report):
    expected, outer, inner, operations = _measure(doc, report, 'source')
    report['expected'] = expected
    _compare_intent(report, part, expected, outer, inner, 'source')
    if outer is not None and not report['failures']:
        blank = set_precision(Polygon(outer, inner), 0.00001, mode='pointwise').normalize()
        report['stock_fingerprint'] = sha256(blank.wkb).hexdigest()
    planned = defaultdict(list)
    for process in part.get('processes') or []:
        if process['kind'] in FLAT_PROCESS_LAYERS:
            planned[FLAT_PROCESS_LAYERS[process['kind']]].append(process_geometry(process))
    for layer in ('MARK', 'PUNCH'):
        # Preserve circular annotations already present in older approved CAD files.
        planned[layer].extend(shape for shape in operations[layer] if shape[0] == 'CIRCLE' and
                              not any(same_process(shape, known) for known in planned[layer]))
    expected['operations'] = dict(planned)
    expected['source_layers'] = expected['layers']
    expected['layers'] = {'CUT': expected['source_layers'].get('CUT', 0),
                          **{layer: len(shapes) for layer, shapes in planned.items() if shapes}}
    expected['run_size_mm'] = part.get('size')
    expected['run_inner_loops'] = part.get('holes')
    expected['bend_lines_mm'] = [[bend['points'][0], bend['points'][-1]] for bend in part.get('bends', [])
                                 if len(bend.get('points') or []) >= 2]
    return outer, inner, planned


def validate_bytes(data, reference, part, report):
    report['sha256'] = sha256(data).hexdigest()
    doc = read_document(data, report, 'final')
    measured, outer, inner, operations = _measure(doc, report, 'final')
    report['measured'] = measured
    expected_outer, expected_inner, expected_operations = reference
    report['contour_comparison'] = _compare_contours(
        report, (expected_outer, expected_inner), (outer, inner), READBACK_MM, 'final')
    _compare_intent(report, part, measured, outer, inner, 'final')
    _compare_operations(report, expected_operations, operations)
    report['passed'] = not report['failures']
    if not report['passed']:
        raise FinalDxfError(report)
    return doc
