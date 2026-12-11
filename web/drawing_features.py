"""Display model-space geometry and transfer explicit drawing selections into a flat pattern."""
from itertools import chain, combinations
from math import hypot, isfinite
from pathlib import Path
import shutil
import subprocess
import tempfile

import ezdxf
from ezdxf import colors, path, units
from ezdxf.math import BoundingBox2d, Vec3
from cad_runtime import DWG2DXF


# Digital fit and editing precision in millimetres.
ALIGN_MM = .02
LINE_MM = .001
PREVIEW_MM = .08
MAX_WORK_COORD_MM = 1_000_000
MARK_FIELDS = ('x', 'y', 'x2', 'y2')
CURVES = {'ARC', 'CIRCLE', 'ELLIPSE', 'SPLINE'}


def _read_dwg(source):
    if not DWG2DXF.is_file():
        raise ValueError('缺少 DWG 图纸转换工具。')
    with tempfile.TemporaryDirectory(prefix='drawing-features-') as directory:
        folder = Path(directory)
        # Use relative ASCII filenames for the portable Windows converter.
        shutil.copyfile(source, folder / 'source.dwg')
        result = subprocess.run([str(DWG2DXF), '-o', 'source.dxf', 'source.dwg'],
                                cwd=folder, capture_output=True, timeout=120)
        output = folder / 'source.dxf'
        if result.returncode or not output.is_file():
            raise ValueError('DWG 图纸转换失败，请核对文件格式和图纸版本。')
        return ezdxf.readfile(output)


def _color(entity, layer, block_color):
    if entity.rgb is not None:
        return entity.rgb.to_hex()
    aci = entity.dxf.color
    if aci == colors.BYBLOCK:
        return block_color
    if aci == colors.BYLAYER and layer is not None:
        if layer.rgb is not None:
            return layer.rgb.to_hex()
        aci = layer.color
    # ACI 7 switches white/black with the canvas background.
    return colors.aci2rgb(aci).to_hex() if 1 <= aci <= 255 and aci != 7 else None


def _drawables(entities, layers, prefix='', inherited_layer='0', block_color=None, blocks=()):
    for index, entity in enumerate(entities):
        layer = entity.dxf.layer
        if layer == '0':
            layer = inherited_layer
        layer_record = layers.get(layer.casefold())
        if (layer_record is not None and (layer_record.is_off() or layer_record.is_frozen())
                or entity.dxf.get('invisible', 0)):
            continue
        color = _color(entity, layer_record, block_color)
        feature_id = prefix + (entity.dxf.handle or f'v{index}')
        if entity.dxftype() == 'INSERT':
            name = entity.dxf.name.casefold()
            if name in blocks or entity.block() is None:
                continue
            inserts = entity.multi_insert() if entity.mcount > 1 else (entity,)
            for instance, insert in enumerate(inserts):
                yield from _drawables(insert.virtual_entities(), layers, f'{feature_id}/{instance}/',
                                      layer, color, (*blocks, name))
        else:
            style = dict(layer=layer)
            if color is not None:
                style['color'] = color
            yield entity, feature_id, style


def _xy(vertex, scale):
    x, y = float(vertex.x) * scale, float(vertex.y) * scale
    if not all(map(isfinite, (x, y, vertex.z))):
        raise ValueError('图纸中含有无效的图元坐标。')
    return [x, y]


def _preview(entity, style, scale):
    vertices = path.make_path(entity).flattening(PREVIEW_MM / scale, segments=4)
    return dict(points=[_xy(p, scale) for p in vertices], **style)


def _line(entity, feature_id, style, scale, lines, paths, add_preview=True):
    start, end = entity.dxf.start, entity.dxf.end
    a, b = _xy(start, scale), _xy(end, scale)
    if a == b:
        return
    if abs(start.z - end.z) * scale > LINE_MM:
        if add_preview:
            paths.append(dict(points=[a, b], **style))
    else:
        lines.append(dict(id=feature_id, x=a[0], y=a[1], x2=b[0], y2=b[1], **style))


def _callout(entity, feature_id, style, scale):
    text = entity.plain_text().strip()
    if not text:
        return None
    if entity.dxftype() == 'MTEXT':
        location, height, rotation = entity.dxf.insert, entity.dxf.char_height, entity.get_rotation()
    else:
        _, start, end = entity.get_placement()
        ocs = entity.ocs()
        location = ocs.to_wcs(start)
        direction = end - start if end is not None else Vec3.from_deg_angle(entity.dxf.rotation)
        height, rotation = entity.dxf.height, ocs.to_wcs(direction).angle_deg
    x, y = _xy(location, scale)
    height *= scale
    if not (all(map(isfinite, (height, rotation))) and height > 0):
        return None
    return dict(id=feature_id, x=x, y=y, text=text, height=height, rotation=rotation, **style)


def _read_geometry(doc, scale):
    circles, lines, paths, texts = [], [], [], []
    layers = {layer.dxf.name.casefold(): layer for layer in doc.layers}
    for entity, feature_id, style in _drawables(doc.modelspace(), layers):
        kind = entity.dxftype()
        if kind == 'CIRCLE' and hypot(entity.dxf.extrusion.x, entity.dxf.extrusion.y) <= 1e-9:
            x, y = _xy(entity.ocs().to_wcs(entity.dxf.center), scale)
            diameter = float(entity.dxf.radius) * (2 * scale)
            if not isfinite(diameter) or diameter <= 0:
                raise ValueError('图纸中含有无效的圆直径。')
            circles.append(dict(id=feature_id, x=x, y=y, diameter=diameter, **style))
        elif kind == 'LINE':
            _line(entity, feature_id, style, scale, lines, paths)
        elif kind == 'LWPOLYLINE' or kind == 'POLYLINE' and (entity.is_2d_polyline or entity.is_3d_polyline):
            fitted = kind == 'POLYLINE' and entity.dxf.flags & (
                entity.CURVE_FIT_VERTICES_ADDED | entity.SPLINE_FIT_VERTICES_ADDED)
            if entity.is_closed or fitted:
                outline = _preview(entity, style, scale)
                if len(outline['points']) > 1:
                    paths.append(outline)
            if fitted:
                continue
            for index, segment in enumerate(entity.virtual_entities()):
                if segment.dxftype() == 'LINE':
                    _line(segment, f'{feature_id}:{index}', style, scale, lines, paths, not entity.is_closed)
                elif not entity.is_closed:
                    preview = _preview(segment, style, scale)
                    if len(preview['points']) > 1:
                        paths.append(preview)
        elif kind in CURVES:
            preview = _preview(entity, style, scale)
            if len(preview['points']) > 1:
                paths.append(preview)
        elif kind in {'TEXT', 'MTEXT'}:
            callout = _callout(entity, feature_id, style, scale)
            if callout is not None:
                texts.append(callout)

    circle_extents = ((c['x'] + side * c['diameter'] / 2, c['y'] + side * c['diameter'] / 2)
                      for c in circles for side in (-1, 1))
    line_ends = (xy for line in lines for xy in ((line['x'], line['y']), (line['x2'], line['y2'])))
    path_vertices = (point for preview in paths for point in preview['points'])
    bounds = BoundingBox2d(chain(circle_extents, line_ends, path_vertices))
    if not bounds.has_data:
        raise ValueError('图纸模型空间中没有可读取的二维图元。')
    bounds.extend((text['x'], text['y']) for text in texts)
    xmin, ymin = bounds.extmin
    xmax, ymax = bounds.extmax
    if not all(map(isfinite, (xmin, ymin, xmax, ymax))):
        raise ValueError('图纸范围超出可读取的坐标范围。')
    return dict(circles=circles, lines=lines, paths=paths, texts=texts, bounds=[xmin, ymin, xmax, ymax])


def read_features(filename):
    """Read visible model-space geometry in WCS XY. Convert INSUNITS to mm.

    Curves and callouts are for display only. Handles and segment indexes
    identify selectable geometry in a given drawing. INSERT paths identify
    block instances.
    """
    source = Path(filename)
    try:
        if source.suffix.lower() == '.dwg':
            doc = _read_dwg(source)
        elif source.suffix.lower() == '.dxf':
            doc = ezdxf.readfile(source)
        else:
            raise ValueError('请选择 DWG 或 DXF 图纸。')
    except (OSError, subprocess.TimeoutExpired, ezdxf.DXFError) as exc:
        raise ValueError('无法读取图纸，请核对文件格式或重新导出。') from exc
    drawing_units = doc.units
    if not drawing_units:
        raise ValueError('图纸未声明单位，请在 CAD 中设置正确的图纸单位（例如毫米）后重新保存。')
    try:
        scale = units.conversion_factor(drawing_units, units.MM)
    except (TypeError, ValueError) as exc:
        raise ValueError('图纸单位无法转换为毫米。') from exc
    try:
        return _read_geometry(doc, scale)
    except (ArithmeticError, ezdxf.DXFError, IndexError, TypeError, RecursionError) as exc:
        raise ValueError('无法读取图元，请检查图纸中的二维几何。') from exc


def _lookup(rows, label):
    if not isinstance(rows, (list, tuple)):
        raise ValueError(f'{label}的数据格式无效。')
    by_id = {}
    for row in rows:
        key = row.get('id') if isinstance(row, dict) else None
        if not isinstance(key, str) or not key.strip() or key in by_id:
            raise ValueError(f'{label}的编号缺失或重复。')
        by_id[key] = row
    return by_id


def _selected(keys, records, label):
    if not isinstance(keys, list) or any(not isinstance(key, str) for key in keys):
        raise ValueError(f'{label}的选择格式无效。')
    if len(set(keys)) != len(keys):
        raise ValueError(f'{label}的选择有重复。')
    if any(key not in records for key in keys):
        raise ValueError(f'找不到所选的{label}，请在当前图纸或展开图上重选。')
    return [records[key] for key in keys]


def _number(row, field):
    raw = row.get(field)
    try:
        if type(raw) in (float, int) and isfinite(raw):
            return float(raw)
    except OverflowError:
        pass
    raise ValueError('图元或模型孔含有无效的坐标或孔径。')


def _point(row, suffix=''):
    return complex(_number(row, 'x' + suffix), _number(row, 'y' + suffix))


def _triangle(points, label):
    lengths = [abs(b - a) for a, b in combinations(points, 2)]
    if min(lengths) <= ALIGN_MM:
        raise ValueError(f'{label}的配准圆心位置重复或过近。')
    a, b, c = points
    altitude = abs(((b - a).conjugate() * (c - a)).imag) / max(lengths)
    if not isfinite(altitude) or altitude <= ALIGN_MM:
        raise ValueError(f'{label}的三个圆心共线或过于接近共线，请换一个参照孔。')
    return lengths


def _rigid_transform(source, target):
    lengths = _triangle(source, '图纸'), _triangle(target, '模型')
    if any(abs(a - b) > ALIGN_MM for a, b in zip(*lengths, strict=True)):
        raise ValueError('配准孔距相差超过 0.02 mm，请检查对应孔、比例和图纸单位。')
    origin, destination = sum(source) / 3, sum(target) / 3
    centered = [value - origin for value in source]
    expected = [value - destination for value in target]
    matches = []
    # Fit two orthogonal transforms by complex dot product. Reflection
    # conjugates the source coordinates and the unit rotation preserves scale.
    for mirrored in (False, True):
        base = [v.conjugate() for v in centered] if mirrored else centered
        dot = sum(v.conjugate() * w for v, w in zip(base, expected, strict=True))
        if not dot:
            continue

        def transform(value, angle=dot / abs(dot), reflect=mirrored):
            offset = value - origin
            return destination + angle * (offset.conjugate() if reflect else offset)

        error = max(abs(transform(a) - b) for a, b in zip(source, target, strict=True))
        if error <= ALIGN_MM:
            matches.append((transform, error))
    if not matches:
        raise ValueError('配准残差超过 0.02 mm，请重新核对三个对应孔。')
    if len(matches) > 1:
        raise ValueError('配准存在多个可能方向，请选择间距较大的非共线参照孔。')
    return matches[0]


def _overlap(first, second):
    a, b = first
    length = abs(b - a)
    axis = (b - a).conjugate() / length
    u, v = [(p - a) * axis for p in second]
    if max(abs(u.imag), abs(v.imag)) > LINE_MM:
        return False
    overlap = min(length, max(u.real, v.real)) - max(0, min(u.real, v.real))
    return overlap > min(LINE_MM, length / 2, abs(v - u) / 2)


def resolve_selection(drawing, holes, selection):
    """Resolve paired reference holes, explicit diameter sources, and straight marks."""
    if not isinstance(drawing, dict) or not isinstance(selection, dict):
        raise ValueError('图纸或选择数据格式无效。')
    circles = _lookup(drawing.get('circles'), '图纸圆孔')
    lines = _lookup(drawing.get('lines'), '图纸直线')
    model = _lookup(holes, '模型圆孔')
    pos = {key: _point(row) for key, row in model.items()}
    if any(_number(row, 'diameter') <= 0 for row in model.values()):
        raise ValueError('模型含有无效的圆孔直径。')

    anchors = selection.get('anchors')
    if not isinstance(anchors, list) or len(anchors) != 3 or any(not isinstance(a, dict) for a in anchors):
        raise ValueError('配准需要三对不同的图纸圆心和模型孔。')
    src = _selected([a.get('drawing') for a in anchors], circles, '配准图纸圆孔')
    dst = _selected([a.get('model') for a in anchors], model, '配准模型孔')
    transform, error = _rigid_transform([_point(row) for row in src], [pos[row['id']] for row in dst])

    selected_circles = _selected(selection.get('circles', []), circles, '改径图纸圆孔')
    selected_lines = _selected(selection.get('lines', []), lines, '打标直线')
    if not (selected_circles or selected_lines):
        raise ValueError('至少选择一个改径圆孔或一条打标直线。')
    if len(selected_circles) > 3000 or len(selected_lines) > 1000:
        raise ValueError('所选改径圆孔或打标直线数量超过单件工单上限。')
    face = selection.get('face', '')
    if not isinstance(face, str) or selected_lines and not 1 <= len(face.strip()) <= 100:
        raise ValueError('请填写有效的打标面（最多 100 字）。')

    def unique_hole(point):
        hits = [key for key, p in pos.items() if abs(p - point) <= ALIGN_MM]
        if not hits:
            raise ValueError('找不到所选图纸圆孔对应的模型孔，请检查配准和孔位。')
        if len(hits) != 1:
            raise ValueError('所选图纸圆孔位置对应多个模型孔，请核对孔位。')
        return hits[0]

    for source, target in zip(src, dst, strict=True):
        if unique_hole(transform(_point(source))) != target['id']:
            raise ValueError('配准圆孔未唯一对应所选模型孔，请重选参照孔。')
    diameters = {}
    for circle in selected_circles:
        key = unique_hole(transform(_point(circle)))
        if key in diameters:
            raise ValueError('多个所选图纸圆孔对应同一个模型孔，请只选生效的底孔。')
        diameter = _number(circle, 'diameter')
        if not .2 <= diameter <= 10_000:
            raise ValueError('所选改径圆孔的直径超出工单加工范围。')
        diameters[key] = diameter

    marks, spans = [], []
    for line in selected_lines:
        a, b = transform(_point(line)), transform(_point(line, '2'))
        coords = a.real, a.imag, b.real, b.imag
        if not all(isfinite(v) and abs(v) <= MAX_WORK_COORD_MM for v in coords) or abs(b - a) < LINE_MM:
            raise ValueError('配准后的打标直线长度或坐标超出工单范围。')
        span = a, b
        if any(_overlap(prior, span) or _overlap(span, prior) for prior in spans):
            raise ValueError('所选打标直线有重叠或重复，请核对后重选。')
        spans.append(span)
        marks.append(dict(kind='mark', view='flat', label='图纸打标', face=face.strip(),
                          **dict(zip(MARK_FIELDS, coords, strict=True))))
    return dict(hole_diameters=diameters, processes=marks, align_error=error)
