"""Units, coordinate precision and machining or engineering layer names."""
from collections import Counter
from decimal import Decimal
import math

from ezdxf.lldxf.validator import is_valid_layer_name
from shapely.geometry import LineString
from shapely.strtree import STRtree

from profile_measure import points_of


LAYERS = ('CUT', 'MARK', 'PUNCH', 'CUT_OPEN')
OPTIONAL_LAYERS = ('INNER', 'BEND')
ENGINEERING_RESERVED = {'cut', 'mark', 'punch', 'cut_open', 'dim', 'text', 'view'}
UNITS = {'mm': (4, 1.0), 'inch': (1, 25.4)}
PRECISION_LIMIT = 12
DIMENSIONAL_FIELDS = {
    'LINE': (('start', 'end'), ()),
    'POINT': (('location',), ()),
    'ARC': (('center',), ('radius',)),
    'CIRCLE': (('center',), ('radius',)),
    'ELLIPSE': (('center', 'major_axis'), ()),
    'LWPOLYLINE': ((), ('elevation', 'const_width')),
    'POLYLINE': (('elevation',), ('default_start_width', 'default_end_width')),
}


class OutputProfileError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def clean_output_profile(value):
    """Return the complete machine profile to snapshot in the job configuration."""
    if value is None:
        value = {}
    if not isinstance(value, dict) or value.keys() - {'units', 'decimal_places', 'layers'}:
        raise ValueError('切割 DXF 配置只支持单位、坐标小数位和工序图层。')
    units = value.get('units', 'mm')
    if not isinstance(units, str) or units not in UNITS:
        raise ValueError('切割 DXF 单位须为 mm 或 inch。')
    places = value.get('decimal_places')
    if places is not None and (type(places) is not int or not 0 <= places <= PRECISION_LIMIT):
        raise ValueError(f'切割 DXF 坐标小数位须为 0–{PRECISION_LIMIT} 的整数。')
    configured = value.get('layers', {})
    if not isinstance(configured, dict) or configured.keys() - set(LAYERS+OPTIONAL_LAYERS):
        raise ValueError('只可设置 CUT、INNER、MARK、PUNCH、CUT_OPEN 和 BEND 图层。')
    layers = {}
    for layer in (*LAYERS, *(key for key in OPTIONAL_LAYERS if key in configured)):
        name = configured.get(layer, layer)
        if (not isinstance(name, str) or not name or name != name.strip() or
                any(ord(c) < 32 or ord(c) == 127 for c in name) or
                name.casefold() in {'0', 'defpoints'} or not is_valid_layer_name(name)):
            raise ValueError(f'{layer} 的目标 DXF 图层名称无效。')
        try:
            name.encode('gbk')
        except UnicodeEncodeError as exc:
            raise ValueError(f'{layer} 的目标图层名称超出 R2000 ANSI_936 编码。') from exc
        if len(name) > 255:
            raise ValueError(f'{layer} 的目标图层名称超过 R2000 长度限制。')
        layers[layer] = name
    machine = machine_layers(layers)
    if len({name.casefold() for name in machine.values()}) != len(machine):
        raise ValueError('不同工序图层须使用互不相同的名称。')
    if 'BEND' in layers and layers['BEND'].casefold() in ENGINEERING_RESERVED:
        raise ValueError('折位层名称与工艺图已有工序、标注或投影图层冲突。')
    return dict(units=units, decimal_places=places, layers=layers)


def is_default_profile(profile):
    return (profile['units'] == 'mm' and profile['decimal_places'] is None and
            'INNER' not in profile['layers'] and
            all(canonical == profile['layers'][canonical] for canonical in LAYERS))


def machine_layers(layers):
    return {role: name for role, name in layers.items() if role != 'BEND'}


def _contour_layers(doc, reference, tolerance):
    outer, inner = reference
    contours = [outer, *inner]
    tree = STRtree(contours)
    buffers = {}
    for entity in doc.modelspace():
        if entity.dxf.layer not in ('CUT', 'INNER'):
            continue
        edge = LineString(points_of(entity))
        candidates = []
        for index in tree.query(edge, predicate='dwithin', distance=tolerance):
            if index not in buffers:
                buffers[index] = contours[index].buffer(tolerance)
            if buffers[index].covers(edge):
                candidates.append(index)
        if len(candidates) != 1:
            raise OutputProfileError('output_inner_layer', '无法将切割实体唯一配对到外轮廓或闭合内圈。')
        yield entity, 'INNER' if candidates[0] else 'CUT'


def separate_inner_contours(doc, reference, tolerance):
    """Move complete, already verified inner contours to their canonical role."""
    for entity, role in _contour_layers(doc, reference, tolerance):
        if role == 'INNER':
            if role not in doc.layers:
                doc.layers.new(role, dxfattribs={'color': 7})
            entity.dxf.layer = role


def _rename_layers(doc, names):
    # Temporary names make swaps and case-only spelling changes reversible.
    pending = []
    for index, (original, destination) in enumerate(names.items()):
        if original == destination or original not in doc.layers:
            continue
        temporary = f'__cut_profile_{index}'
        while temporary in doc.layers or temporary.casefold() in {name.casefold() for name in names.values()}:
            temporary += '_'
        doc.layers.get(original).rename(temporary)
        pending.append((temporary, destination))
    for temporary, destination in pending:
        if destination in doc.layers:
            raise OutputProfileError('output_layer', f'工序目标图层 {destination} 与现有图层冲突。')
        doc.layers.get(temporary).rename(destination)


def _visit_lengths(entity, visit, *, replace=False):
    """Visit only dimensional coordinates. Arc angles, bulges and ratios stay unchanged."""
    kind = entity.dxftype()
    if kind not in DIMENSIONAL_FIELDS:
        raise OutputProfileError('output_entity', f'{kind} 暂不支持切割 DXF 单位或坐标精度转换。')

    def attributes(attrs, vectors, scalars):
        for key in vectors:
            if attrs.hasattr(key):
                value = tuple(visit(coord) for coord in attrs.get(key))
                if replace:
                    attrs.set(key, value)
        for key in scalars:
            if attrs.hasattr(key):
                value = visit(attrs.get(key))
                if replace:
                    attrs.set(key, value)

    vectors, scalars = DIMENSIONAL_FIELDS[kind]
    attributes(entity.dxf, vectors, (*scalars, 'thickness'))
    if kind == 'LWPOLYLINE':
        points = [(*map(visit, (x, y, a, b)), bulge) for x, y, a, b, bulge in entity.get_points('xyseb')]
        if replace:
            entity.set_points(points, 'xyseb')
    if kind == 'POLYLINE':
        for vertex in entity.vertices:
            attributes(vertex.dxf, ('location',), ('start_width', 'end_width'))


def _transform_lengths(doc, factor, places=None):
    if factor == 1 and places is None:
        return

    def physical_length(value):
        scaled = float(value) * factor
        return scaled if places is None else round(scaled, places) or 0.0

    # Positive uniform scaling commutes with the OCS basis. Scaling stored
    # lengths directly also preserves circular angles and other unitless data.
    for entity in doc.modelspace():
        _visit_lengths(entity, physical_length, replace=True)


def layer_inventory(doc, names=None):
    """Count actual serialized entity types on each machining layer."""
    return Counter(((names.get(entity.dxf.layer, entity.dxf.layer) if names else entity.dxf.layer),
                    entity.dxftype()) for entity in doc.modelspace())


def apply_output_profile(doc, profile):
    insunits, mm_per_unit = UNITS[profile['units']]
    _transform_lengths(doc, 1 / mm_per_unit, profile['decimal_places'])
    _rename_layers(doc, machine_layers(profile['layers']))
    # R2000 writes the header code page from the document encoder.
    doc.encoding = 'gbk'
    doc.units = insunits
    doc.header['$MEASUREMENT'] = int(profile['units'] == 'mm')
    if profile['decimal_places'] is not None:
        doc.header['$LUPREC'] = min(8, profile['decimal_places'])


def describe_output(doc, profile, tolerance):
    _, mm_per_unit = UNITS[profile['units']]
    layers = profile['layers']
    return dict(units=profile['units'], insunits=doc.units, mm_per_unit=mm_per_unit,
                code_page=doc.header['$DWGCODEPAGE'],
                decimal_places=profile['decimal_places'], display_decimal_places=doc.header['$LUPREC'],
                layers=layers, layer_entity_counts=dict(Counter(e.dxf.layer for e in doc.modelspace())),
                outer_cut_layer=layers['CUT'], inner_cut_layer=layers.get('INNER', layers['CUT']),
                engineering_bend_layer=layers.get('BEND', 'BEND'),
                tolerance_mm=tolerance, scope='machine-cutting-dxf')


def normalize_profile_output(doc, profile, expected_inventory, *, reference=None, tolerance=None):
    """Verify output metadata and convert an independently re-read drawing to millimetres."""
    insunits, mm_per_unit = UNITS[profile['units']]
    if doc.units != insunits:
        raise OutputProfileError('output_units', '最终切割 DXF 的单位标记与输出配置不一致。')
    if layer_inventory(doc) != expected_inventory:
        raise OutputProfileError('output_layer', '最终切割 DXF 的工序图层或实体类型与配置不一致。')
    places = profile['decimal_places']
    if places is not None:
        if doc.header['$LUPREC'] != min(8, places):
            raise OutputProfileError('output_precision', '最终切割 DXF 的精度标记与输出配置不一致。')
        def verify(value):
            if not math.isfinite(value) or Decimal(str(float(value))).normalize().as_tuple().exponent < -places:
                raise OutputProfileError('output_precision', '最终切割 DXF 含超出配置精度的坐标。')
            return value

        for entity in doc.modelspace():
            _visit_lengths(entity, verify)
    _rename_layers(doc, {actual: canonical for canonical, actual in machine_layers(profile['layers']).items()})
    _transform_lengths(doc, mm_per_unit)
    if 'INNER' in profile['layers']:
        if reference is None or tolerance is None:
            raise OutputProfileError('output_inner_layer', '缺少闭合内圈分层的预期轮廓。')
        for entity, expected_role in _contour_layers(doc, reference, tolerance):
            if entity.dxf.layer != expected_role:
                raise OutputProfileError('output_inner_layer', '最终切割 DXF 的闭合内圈和外轮廓图层不符。')
            entity.dxf.layer = 'CUT'
    doc.units = 4
    doc.header['$MEASUREMENT'] = 1
    return doc
