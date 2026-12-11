"""Deterministic production package from reviewed flat patterns and supplied views.

All coordinates are millimetres.  Projected views must be explicitly supplied;
the exporter never reconstructs or invents assembly geometry from flat patterns.
"""
from __future__ import annotations

import io
import gzip
from hashlib import sha256
from itertools import pairwise
import json
import math
import os
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from uuid import NAMESPACE_OID, uuid5

import ezdxf
from ezdxf.addons import Importer
from ezdxf.lldxf.encoding import decode_dxf_unicode
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from shapely.errors import GEOSException
from cad_edits import ARC_FIELDS, FLAT_PROCESS_LAYERS, arc_geometry
from cad_runtime import DWG2DXF as ROUNDTRIP
from dxf_validation import (FinalDxfError, READBACK_MM, fail, matches_process, new_report,
                            process_geometry, read_document, same_process, source_geometry, validate_bytes)
from output_profile import (OutputProfileError, apply_output_profile, clean_output_profile, describe_output,
                            is_default_profile, layer_inventory, normalize_profile_output, separate_inner_contours)


HERE = Path(__file__).resolve().parent
BRIDGE = Path(os.environ.get('FOLD_DESK_DWG_BRIDGE', HERE / 'dwg_bridge' / 'DrawingBridge.exe'))
CHINESE_FONT = Path(os.environ.get('FOLD_DESK_PDF_FONT', 'C:/Windows/Fonts/simhei.ttf'))
VIEW_NAMES = {'top', 'front', 'right'}
VIEW_AXES = {'top': (0, 1), 'front': (0, 2), 'right': (1, 2)}


def _safe_cell(value):
    if isinstance(value, str) and value.startswith(('=', '+', '-', '@', '\t', '\r')):
        return "'" + value
    return value


def _quantity(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f'{name}必须是正整数')
    return value


def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f'{name}必须是有限数值')
    return float(value)


def _line_points(item, name):
    if not isinstance(item, dict):
        raise ValueError(f'{name}格式无效')
    return tuple(_number(item[key], key) for key in ('x', 'y', 'x2', 'y2'))


def _validated_views(views):
    result = {}
    for view in views or []:
        if (not isinstance(view, dict) or view.get('name') not in VIEW_NAMES or
                view.get('projection') not in ('wireframe', 'wireframe-preview')):
            raise ValueError('投影视图名称或来源无效')
        if view.get('incomplete') is True and '_sidecar' not in view:
            raise ValueError('实际投影视图未包含全部边，不可用于正式生产图')
        name = view['name']
        if name in result:
            raise ValueError('投影视图重复')
        size, origin = view.get('size'), view.get('origin')
        if not isinstance(size, (list, tuple)) or len(size) != 2 or not isinstance(origin, (list, tuple)) or len(origin) != 2:
            raise ValueError('投影视图缺少尺寸或原点')
        for value in [*size, *origin]:
            _number(value, '投影视图坐标')
        if '_sidecar' not in view:
            segments = view.get('segments')
            if not isinstance(segments, list) or not segments:
                raise ValueError('投影视图缺少实际几何')
            for segment in segments:
                if (not isinstance(segment, (list, tuple)) or len(segment) != 2 or
                        any(not isinstance(point, (list, tuple)) or len(point) != 2 for point in segment)):
                    raise ValueError('投影视图线段格式无效')
                for point in segment:
                    _number(point[0], '视图 X')
                    _number(point[1], '视图 Y')
        result[name] = view
    return result


def _resolve_views(job, parts, drawing_dir):
    """Bind actual world-space STEP edges to views without loading them in RAM."""
    path = drawing_dir / 'assembly-edges.jsonl.gz'
    has_views = bool(job.get('assembly_views')) or any(p.get('views') for p in parts)
    if not has_views or not path.is_file():
        return job, parts
    try:
        with gzip.open(path, 'rt', encoding='utf8') as stream:
            header = json.loads(next(stream))
            if (header.get('type') != 'header' or header.get('units') != 'mm' or
                    header.get('coordinates') != 'world-step' or
                    not 0 < _number(header.get('tolerance_mm'), '弦高公差') <= .05):
                raise ValueError('完整投影边文件头无效')
            present = set()
            for line in stream:
                edge = json.loads(line)
                n = _quantity(edge.get('n'), '投影零件号')
                points = edge.get('points')
                if not isinstance(points, list) or len(points) < 2:
                    raise ValueError('完整投影边缺少坐标')
                for point in points:
                    if not isinstance(point, list) or len(point) != 3:
                        raise ValueError('完整投影边坐标无效')
                    for coordinate in point:
                        _number(coordinate, '完整投影边坐标')
                present.add(n)
    except (OSError, EOFError, json.JSONDecodeError, StopIteration) as exc:
        raise ValueError('完整投影边文件损坏') from exc
    if not present:
        raise ValueError('完整投影边文件为空')
    def bind(view, selected):
        bound = dict(view)
        bound.pop('segments', None)
        bound['_sidecar'] = path
        bound['_selected'] = selected
        bound['incomplete'] = False
        bound['projection'] = 'wireframe'
        return bound
    resolved_job = dict(job)
    resolved_job['assembly_views'] = [bind(v, frozenset(present)) for v in job.get('assembly_views') or []]
    resolved_parts = []
    for part in parts:
        row = dict(part)
        if part.get('views'):
            source_n = part.get('source_n', part['n'])
            if source_n not in present:
                raise ValueError(f'零件{part["n"]}缺少完整投影边')
            row['views'] = [bind(v, frozenset((source_n,))) for v in part['views']]
        resolved_parts.append(row)
    return resolved_job, resolved_parts


def _view_segments(view):
    if '_sidecar' not in view:
        yield from view['segments']
        return
    axes = VIEW_AXES[view['name']]
    with gzip.open(view['_sidecar'], 'rt', encoding='utf8') as stream:
        next(stream)
        for line in stream:
            edge = json.loads(line)
            if edge['n'] not in view['_selected']:
                continue
            points = edge['points']
            for a, b in zip(points, points[1:]):
                p, q = [a[k] for k in axes], [b[k] for k in axes]
                if math.dist(p, q) > .0001:
                    yield [p, q]


def _validate(job, parts):
    _quantity(job['order_sets'], '套数')
    if not parts:
        raise ValueError('没有可导出的零件')
    seen = set()
    make = []
    for part in parts:
        number = _quantity(part['n'], '零件号')
        if number in seen:
            raise ValueError('零件号重复')
        seen.add(number)
        _quantity(part['per_set'], '每套数量')
        if part['classification'] not in ('make', 'buy'):
            raise ValueError('零件分类无效')
        if part['classification'] == 'make':
            if part.get('status') != 'ready':
                raise ValueError(f'零件{number}未放行')
            size = part.get('size')
            if not isinstance(size, (list, tuple)) or len(size) != 2 or any(_number(v, '展开尺寸') <= 0 for v in size):
                raise ValueError(f'零件{number}展开尺寸无效')
            make.append(part)
            for bend in part.get('bends') or []:
                angle = bend.get('angle')
                if angle is None or not 0 < _number(angle, '折弯角度') <= 180:
                    raise ValueError(f'零件{number}缺少有效折弯角度')
                if bend.get('direction') not in ('UP', 'DOWN'):
                    raise ValueError(f'零件{number}折弯方向无效')
                if bend.get('radius') is None or _number(bend['radius'], '折弯半径') < 0:
                    raise ValueError(f'零件{number}折弯半径无效')
        views = _validated_views(part.get('views'))
        assembly_views = _validated_views(job.get('assembly_views'))
        for process in part.get('processes') or []:
            kind = process.get('kind')
            if kind not in {*FLAT_PROCESS_LAYERS, 'press', 'weld', 'assembly', 'bend', 'hem', 'note'}:
                raise ValueError('工序类型无效')
            for key in ('x', 'y', 'x2', 'y2'):
                if process.get(key) is not None:
                    _number(process[key], key)
            view = process.get('view', 'flat' if kind in FLAT_PROCESS_LAYERS else None)
            selected = views if kind == 'press' else assembly_views
            if kind in ('press', 'weld', 'assembly') and view not in selected:
                raise ValueError(f'{kind}工序缺少对应实际投影视图')
            if kind in ('press', 'weld', 'assembly') and (process.get('x') is None or process.get('y') is None):
                raise ValueError(f'{kind}工序缺少投影坐标')
            if kind in ('bend', 'hem', 'note') and view in VIEW_NAMES and view not in views:
                raise ValueError(f'{kind}工序缺少对应零件投影视图')
            if view not in (None, 'flat', *VIEW_NAMES):
                raise ValueError('工序视图无效')
            if kind in FLAT_PROCESS_LAYERS and (process.get('x') is None or process.get('y') is None or view != 'flat'):
                raise ValueError(f'{kind}工序须有展开图坐标')
            if kind=='cut_open' and (process.get('x2') is None or process.get('y2') is None or
                    (process['x'],process['y'])==(process['x2'],process['y2'])):
                raise ValueError('独立激光割线须有两个不同的端点')
            if process.get('geometry') in ('arc', 'circle'):
                if kind not in ('mark','punch') or any(process.get(k) is not None for k in ('x2','y2')):
                    raise ValueError('展开工序圆弧参数无效')
                if process['geometry'] == 'arc':
                    arc_geometry(process.get(k) for k in ARC_FIELDS)
                elif _number(process.get('radius'), '圆形工艺图形半径') <= 0:
                    raise ValueError('圆形工艺图形半径须为正')
    assembly = _validated_views(job.get('assembly_views'))
    if len(parts) > 1 and not job.get('demo') and not assembly:
        raise ValueError('多零件正式生产包缺少实际装配投影视图')
    for reference in job.get('references') or []:
        if (not isinstance(reference, dict) or not str(reference.get('id', '')).strip() or
                not str(reference.get('name', '')).strip() or
                reference.get('disposition') not in ('buy', 'reference') or
                not str(reference.get('evidence', '')).strip()):
            raise ValueError('附属项缺少编号、名称、处理方式或来源证据')
        _quantity(reference.get('quantity'), '附属项每套数量')
    return make, assembly


def _cutting(source, part):
    doc = ezdxf.new('R2000', units=4)
    doc.encoding = 'gbk'
    doc.header['$INSUNITS'] = 4
    doc.header['$DWGCODEPAGE'] = 'ANSI_936'
    for name, color in [('CUT',7),('MARK',5),('PUNCH',1)]:
        doc.layers.new(name, dxfattribs={'color': color})
    importer = Importer(source, doc)
    importer.import_modelspace()
    importer.finalize()
    ms = doc.modelspace()
    existing = [e for e in source.modelspace() if e.dxf.layer in FLAT_PROCESS_LAYERS.values()]
    flat_processes = [p for p in part.get('processes') or [] if p['kind'] in FLAT_PROCESS_LAYERS]
    for entity in existing:
        if entity.dxftype() == 'CIRCLE' and entity.dxf.layer in ('MARK', 'PUNCH'):
            continue
        if not any(entity.dxf.layer == FLAT_PROCESS_LAYERS[p['kind']] and matches_process(entity, p)
                   for p in flat_processes):
            raise ValueError('源切割图 MARK/PUNCH/CUT_OPEN 与工序坐标不一致')
    for process in flat_processes:
        layer = FLAT_PROCESS_LAYERS[process['kind']]
        if any(e.dxf.layer == layer and matches_process(e, process) for e in existing):
            continue
        if layer not in doc.layers:
            doc.layers.new(layer,dxfattribs={'color':7})
        kind, values = process_geometry(process)
        if kind == 'ARC':
            ms.add_arc(values[:2], *values[2:], dxfattribs={'layer': layer})
        elif kind == 'CIRCLE':
            ms.add_circle(values[:2], values[2], dxfattribs={'layer': layer})
        elif kind == 'LINE':
            ms.add_line(values[:2], values[2:], dxfattribs={'layer': layer})
        else:
            ms.add_point(values, dxfattribs={'layer': layer})
    return doc


_DXF_TIMES = {b'$TDCREATE', b'$TDUCREATE', b'$TDUPDATE', b'$TDUUPDATE'}
_DXF_GUIDS = {b'$FINGERPRINTGUID', b'$VERSIONGUID'}
_EZDXF_MARKER = re.compile(rb'([^ @]+) @ \d{4}-\d{2}-\d{2}T[^\r\n]+')


def _stable_dxf_metadata(data, source_sha=None):
    """Replace volatile CAD metadata without decoding or reserializing geometry."""
    if data.startswith(b'AutoCAD Binary DXF'):
        return data
    lines = data.splitlines(keepends=True)
    if len(lines) % 2:
        return data

    def tag(index):
        return lines[index].strip(), lines[index+1].rstrip(b'\r\n')

    def set_value(index, value):
        original = lines[index+1]
        lines[index+1] = value + original[len(original.rstrip(b'\r\n')):]

    section = kind = handle = root_dictionary = None
    dictionaries = {}
    dictionary_values = {}
    guids = []
    classes = []
    for index in range(0, len(lines), 2):
        code, value = tag(index)
        following = tag(index+2) if index+2 < len(lines) else (None, None)
        if (code, value) == (b'0', b'SECTION') and following[0] == b'2':
            section = following[1]
        elif (code, value) == (b'0', b'ENDSEC'):
            if section == b'CLASSES' and classes:
                # ezdxf can register the same declared classes in set iteration order.
                records = [lines[start:end] for start, end in pairwise([*classes, index])]
                lines[classes[0]:index] = [line for record in sorted(records) for line in record]
                classes.clear()
            section = None
        elif section == b'CLASSES' and (code, value) == (b'0', b'CLASS'):
            classes.append(index)
        elif section == b'HEADER' and code == b'9':
            if value in _DXF_TIMES and following[0] == b'40':
                set_value(index+2, b'2451544.5')
            if value in _DXF_GUIDS and following[0] == b'2':
                guids.append((index+2, value))
                set_value(index+2, b'')
        elif section == b'OBJECTS':
            if code == b'0':
                kind, handle = value, None
            elif code == b'5':
                handle = value
            elif kind == b'DICTIONARY' and code == b'330' and value == b'0':
                root_dictionary = handle
            elif kind == b'DICTIONARY' and code == b'3' and following[0] in (b'350', b'360'):
                dictionaries[handle, value] = following[1]
            elif kind == b'DICTIONARYVAR' and code == b'1':
                dictionary_values[handle] = index

    metadata = dictionaries.get((root_dictionary, b'EZDXF_META'))
    for marker in (b'CREATED_BY_EZDXF', b'WRITTEN_BY_EZDXF'):
        index = dictionary_values.get(dictionaries.get((metadata, marker)))
        if index is not None and (match := _EZDXF_MARKER.fullmatch(tag(index)[1])):
            set_value(index, match[1])
    version = sha256(b''.join(lines)).hexdigest()
    for index, key in guids:
        digest = (source_sha or version) if key == b'$FINGERPRINTGUID' else version
        set_value(index, ('{' + str(uuid5(NAMESPACE_OID, key.decode('ascii')+digest)).upper() + '}').encode('ascii'))
    return b''.join(lines)


def stabilize_source_dxf(path):
    """Stabilize a newly generated source while preserving prior hard-linked runs."""
    path = Path(path)
    original = path.read_bytes()
    content = _stable_dxf_metadata(original)
    if original != content:
        with tempfile.TemporaryDirectory(prefix='source-dxf-',dir=path.parent) as folder:
            temporary = Path(folder)/path.name
            temporary.write_bytes(content)
            temporary.replace(path)


def _serialize_cutting_dxf(doc, source_sha):
    stream = io.StringIO()
    doc.write(stream)
    return _stable_dxf_metadata(stream.getvalue().encode(doc.output_encoding, errors='dxfreplace'),source_sha)


def _drawing_facts(doc, measured, known_holes):
    from drawing_checks import facts

    _, marks, cuts, punches = facts(doc, [])
    circles = measured['circle_features_mm']
    unused = set(range(len(circles)))
    holes = {}
    for feature in known_holes:
        expected = feature['x'], feature['y']
        matches = [i for i in unused if math.dist(expected, circles[i]['center_mm']) <= READBACK_MM and
                   abs(feature['diameter'] - circles[i]['diameter_mm']) <= READBACK_MM]
        if len(matches) != 1 or feature['id'] in holes:
            raise ValueError(f"无法为 {feature['id']} 唯一配对最终切割 DXF 的孔位和孔径。")
        hole, = matches
        unused.remove(hole)
        holes[feature['id']] = circles[hole]['diameter_mm']
    return holes, marks, cuts, punches


def _prepare_cutting_dxf(path, part, job):
    path = Path(path)
    report = new_report(path, part, job)
    try:
        source_bytes = path.read_bytes()
    except OSError as exc:
        fail(report, 'source_file', '无法读取源切割图', stage='source', actual=str(exc))
        raise FinalDxfError(report) from exc
    report['source_dxf_sha256'] = sha256(source_bytes).hexdigest()
    source = read_document(source_bytes, report, 'source')
    try:
        try:
            profile = clean_output_profile((job or {}).get('output_profile'))
        except ValueError as exc:
            raise OutputProfileError('output_profile', str(exc)) from exc
        reference = source_geometry(source, part, report)
        output = _serialize_cutting_dxf(_cutting(source, part), report['source_dxf_sha256'])
        final_doc = validate_bytes(output, reference, part, report)
        report['canonical_mm_sha256'] = report['sha256']
        if is_default_profile(profile):
            report['output_profile'] = describe_output(final_doc, profile, READBACK_MM)
        else:
            canonical_report = new_report(path, part, job)
            canonical_reference = source_geometry(final_doc, part, canonical_report)
            if 'INNER' in profile['layers']:
                separate_inner_contours(final_doc, canonical_reference[:2], READBACK_MM)
            expected_inventory = layer_inventory(final_doc, profile['layers'])
            apply_output_profile(final_doc, profile)
            output = _serialize_cutting_dxf(final_doc, report['source_dxf_sha256'])
            actual_sha = sha256(output).hexdigest()
            report['sha256'] = actual_sha
            reread = read_document(output, report, 'output_profile')
            report['output_profile'] = describe_output(reread, profile, READBACK_MM)
            normalized = normalize_profile_output(reread, profile, expected_inventory,
                                                  reference=canonical_reference[:2], tolerance=READBACK_MM)
            try:
                final_doc = validate_bytes(_serialize_cutting_dxf(normalized, report['source_dxf_sha256']),
                                           canonical_reference, part, report)
            finally:
                # The verified bytes served to production have the configured units and layer names.
                report['sha256'] = actual_sha
    except FinalDxfError:
        raise
    except OutputProfileError as exc:
        fail(report, exc.code, str(exc), stage='output_profile')
        raise FinalDxfError(report) from exc
    except (ValueError, KeyError, TypeError, IndexError, OverflowError, ezdxf.DXFError, GEOSException) as exc:
        fail(report, 'cutting_geometry', '无法复核切割图工艺或几何', actual=str(exc))
        raise FinalDxfError(report) from exc
    try:
        report['drawing_facts'] = _drawing_facts(final_doc, report['measured'], part.get('hole_features', []))
    except ValueError as exc:
        report['drawing_facts'] = None
        fail(report, 'drawing_requirements', '无法读取最终切割 DXF 的工艺实测', actual=str(exc))
    if part.get('checks'):
        import drawing_checks
        rows = [check['requirement'] for check in part['checks']]
        report['drawing_checks'] = drawing_checks.evaluate(rows, report['drawing_facts'])
        if any(check['state'] == 'blocked' for check in report['drawing_checks']):
            fail(report, 'drawing_requirements', '最终切割 DXF 与工单要求不一致')
    if report['failures']:
        raise FinalDxfError(report)
    return output, report, source, final_doc


def prepare_cutting_dxf(path, part, job=None):
    """Return the verified bytes a release should serve and their structured report."""
    data, report, _, _ = _prepare_cutting_dxf(path, part, job)
    return data, report


def _process_label(process):
    label=str(process.get('label',''))
    details=[str(process[key]) for key in ('model','face','tool','direction') if process.get(key) and str(process[key]) not in label]
    return ' · '.join(text for text in [label,*dict.fromkeys(details)] if text)


def _diameter_symbols(doc):
    # R2000 TEXT uses %%c for the diameter glyph, which GBK cannot encode.
    for entity in doc.modelspace().query('TEXT'):
        if 'Ø' in entity.dxf.text:
            entity.dxf.text=entity.dxf.text.replace('Ø','%%c')


def _drawing(source, part, job, *, bend_layer='BEND'):
    doc = _cutting(source, part)
    for name, color in [(bend_layer, 4), ('DIM', 3), ('TEXT', 2), ('VIEW', 8)]:
        doc.layers.new(name, dxfattribs={'color': color})
    ms = doc.modelspace()
    for bend in part.get('bends') or []:
        points = bend.get('points')
        if not isinstance(points, list) or len(points) < 2:
            raise ValueError('折弯线坐标无效')
        start, end = points[0], points[-1]
        ms.add_line(start, end, dxfattribs={'layer': bend_layer})
        mid = ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)
        if part.get('forming_plan') and bend.get('id'):
            ms.add_text(forming_label(bend),dxfattribs={'layer':'TEXT','height':2,'insert':(mid[0],mid[1]+3)})
        ms.add_text(f"折弯 {bend['angle']:g}° {'向上' if bend['direction'] == 'UP' else '向下'} R{bend['radius']:g} mm",
                    dxfattribs={'layer': 'TEXT', 'height': 2, 'insert': mid})
    width, height = map(float, part['size'])
    # Explicit dimension entities remain editable in DWG.
    ms.add_linear_dim(base=(width / 2, -8), p1=(0, 0), p2=(width, 0),
                      dimstyle='Standard', override={'dimtxt': 2.5, 'dimasz': 2},
                      dxfattribs={'layer': 'DIM'})
    ms.add_linear_dim(base=(-8, height / 2), p1=(0, 0), p2=(0, height),
                      angle=90, dimstyle='Standard', override={'dimtxt': 2.5, 'dimasz': 2},
                      dxfattribs={'layer': 'DIM'})
    # Visible dimension artwork accompanies editable DIMENSION entities.  The
    # converter preserves DIMENSION but does not render its anonymous block.
    for a, b in [((0, -8), (width, -8)), ((0, 0), (0, -10)),
                 ((width, 0), (width, -10)), ((-8, 0), (-8, height)),
                 ((0, 0), (-10, 0)), ((0, height), (-10, height))]:
        ms.add_line(a, b, dxfattribs={'layer': 'DIM'})
    ms.add_text(f'{width:g} mm', dxfattribs={'layer': 'TEXT', 'height': 2.5,
                                            'insert': (width/2, -12)})
    ms.add_text(f'{height:g} mm', dxfattribs={'layer': 'TEXT', 'height': 2.5,
                                             'insert': (-15, height/2)})
    titles = [
        f"{'演示草稿 ' if job.get('demo') else ''}生产单 {job.get('production_id', '')} · 版本 {job['revision']} · 零件 {part['n']} {part.get('part_name', '')}",
        f"材料 {part['material']} · 厚 {part['thickness']} mm",
        f"每套 {part['per_set']} 件 · 总数 {part['per_set'] * job['order_sets']} 件 · 1:1 mm · 源 {job['filename']}",
    ]
    for index, title in enumerate(titles):
        ms.add_text(title, dxfattribs={'layer': 'TEXT', 'height': 2.5,
                                       'insert': (0, height + 8 + index*5)})
    if part.get('forming_plan'):
        fp=part['forming_plan']
        ms.add_text(f"{fp['number']} {fp['revision']} / 成形依据 {fp['source']}",dxfattribs={'layer':'TEXT','height':2,'insert':(0,-19)})
        if part.get('forming_count',1)>1 or fp['added_bends'] or fp['hems']:
            ms.add_text(f"源件 {part['forming_parent']} / 板坯 {part['forming_index']}/{part['forming_count']} / 三视图为原件参考",
                        dxfattribs={'layer':'TEXT','height':2,'insert':(0,-24)})
    legend=dict.fromkeys((p['kind'].upper(), *(p.get(k,'') for k in ('face','tool','direction')))
                         for p in part.get('processes',[]) if p['kind'] in ('punch','mark') and
                         any(p.get(k) for k in ('face','tool','direction')))
    for offset,fields in enumerate(legend):
        ms.add_text(' · '.join(filter(None,fields)),dxfattribs={'layer':'TEXT','height':2.5,
                    'insert':(0,height+8+(len(titles)+offset)*5)})
    for index, process in enumerate(part.get('processes') or [], 1):
        if process['kind'] in ('note', 'hem', 'bend'):
            if process.get('view') in (None, 'flat') and process.get('x') is not None and process.get('y') is not None:
                position = (process['x'], process['y'])
            else:
                position = (0, height + 8 + (len(titles)+len(legend)+index)*5)
            ms.add_text(f"{process['kind'].upper()}: {_process_label(process)}",
                        dxfattribs={'layer': 'TEXT', 'height': 2,
                                    'insert': position})
    _add_views(ms, part.get('views'),
               [p for p in part.get('processes') or [] if p['kind'] in ('press', 'note', 'hem', 'bend')], width + 35)
    if part.get('shop_plan'):
        from shop_plan_export import annotate
        annotate(doc,part,_validated_views(part.get('views')))
    _diameter_symbols(doc)
    return doc


def forming_label(bend):
    seq=bend.get('sequence') or '待定'
    side={'left':'左','right':'右'}.get(bend.get('moving_side'),'待核')
    orientation={True:'翻面',False:'保持朝向'}.get(bend.get('flip'),'翻面待核')
    label=f"第{seq}道 {bend['id']} · 活动侧{side} · {orientation}"
    hem=bend.get('hem')
    if hem:
        label+=f" · 压死边 · 回边 {hem.get('flat_mm')} mm · 预折 {hem.get('pre_angle_deg')}° · 终隙 {hem.get('closed_gap_mm')} mm"
    return label.replace('None','待核')


def _add_views(ms, views, processes, start_x):
    offset_x = float(start_x)
    for view in _validated_views(views).values():
        origin = view['origin']
        ox, oy = offset_x - origin[0], -origin[1]
        for a, b in _view_segments(view):
            ms.add_line((ox+a[0], oy+a[1]), (ox+b[0], oy+b[1]), dxfattribs={'layer': 'VIEW'})
        ms.add_text(f"{view['name'].upper()} ACTUAL WIRE REV",
                    dxfattribs={'layer': 'TEXT', 'height': 2.5,
                                'insert': (offset_x, float(view['size'][1])+8)})
        for index, process in enumerate(processes or [], 1):
            if process.get('view') == view['name'] and process.get('x') is not None and process.get('y') is not None:
                x, y = ox + process['x'], oy + process['y']
                ms.add_point((x, y), dxfattribs={'layer': 'VIEW'})
                ms.add_text(f"{process['kind'].upper()} {index}: {_process_label(process)}",
                            dxfattribs={'layer': 'TEXT', 'height': 2,
                                        'insert': (x+2, y+2)})
        offset_x += float(view['size'][0]) + 35


def _assembly_drawing(job, parts, assembly):
    doc = ezdxf.new('R2000', units=4)
    doc.encoding = 'gbk'
    doc.header['$INSUNITS'] = 4
    doc.header['$DWGCODEPAGE'] = 'ANSI_936'
    doc.layers.new('VIEW', dxfattribs={'color': 7})
    doc.layers.new('TEXT', dxfattribs={'color': 2})
    processes = [process for part in parts for process in part.get('processes') or []
                 if process['kind'] in ('weld', 'assembly')]
    _add_views(doc.modelspace(), assembly.values(), processes, 0)
    doc.modelspace().add_text(f"装配 · 生产单 {job.get('production_id', '')} · 版本 {job['revision']} · {job['order_sets']} 套 · 1:1 mm",
                              dxfattribs={'layer': 'TEXT', 'height': 3, 'insert': (0, -10)})
    if job.get('assembly_note'):
        doc.modelspace().add_text(f"装配备注：{job['assembly_note']}",
                                  dxfattribs={'layer': 'TEXT', 'height': 2,
                                              'insert': (0, -15)})
    _diameter_symbols(doc)
    return doc


def _roundtrip_dwg(dxf, dwg, temp):
    if not BRIDGE.is_file() or not ROUNDTRIP.is_file():
        raise ValueError('缺少 DWG 生成或独立回读工具')
    try:
        result = subprocess.run([str(BRIDGE), str(dxf), str(dwg)],
                                capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError('DWG 2000 生成工具不可用') from exc
    if result.returncode or not dwg.is_file() or dwg.read_bytes()[:6] != b'AC1015':
        raise ValueError(f'DWG 2000 转换失败：{result.stderr.strip()[:300]}')
    check = temp / 'roundtrip.dxf'
    try:
        result = subprocess.run([str(ROUNDTRIP), '-y', '-o', str(check), str(dwg)],
                                capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError('DWG 独立回读工具不可用') from exc
    if result.returncode or not check.is_file():
        raise ValueError(f'DWG 回读失败：{result.stderr.strip()[:300]}')
    original_units, original = _raw_geometry(dxf)
    returned_units, returned = _raw_geometry(check)
    if original_units != 4 or returned_units != 4:
        raise ValueError('DWG 回读单位不是毫米')
    _assert_same_semantics(original, returned)


def _assert_same_semantics(original, returned):
    """Entity order may change; type, layer, geometry and text may not."""
    def grouped(entities):
        result = {}
        for entity in entities:
            key = entity[0], entity[1]
            result.setdefault(key, []).append(tuple(_semantic_tags(entity)))
        return result
    before, after = grouped(original), grouped(returned)
    counts_before = Counter({key: len(rows) for key, rows in before.items()})
    counts_after = Counter({key: len(rows) for key, rows in after.items()})
    if counts_before != counts_after:
        raise ValueError(f'DWG 回读实体几何或文字改变：缺少 {sum((counts_before-counts_after).values())}，多出 {sum((counts_after-counts_before).values())}')
    for key in before:
        for wanted, found in zip(sorted(before[key]), sorted(after[key])):
            if len(wanted) != len(found):
                raise ValueError(f'DWG 回读实体属性改变：{key}')
            for a, b in zip(wanted, found):
                if (a[0] != b[0] or
                        (isinstance(a[1], float) and (not isinstance(b[1], float) or abs(a[1]-b[1]) > .0005)) or
                        (not isinstance(a[1], float) and a[1] != b[1])):
                    raise ValueError(f'DWG 回读实体尺寸或文字改变：{key}')


def _semantic_tags(entity):
    kind = entity[0]
    common = {'10', '20'}
    keep = {
        'LINE': common | {'11', '21'},
        'LWPOLYLINE': common | {'42', '70'},
        'POLYLINE': common | {'70'},
        'CIRCLE': common | {'40'},
        'ARC': common | {'40', '50', '51'},
        'POINT': common,
        'TEXT': common | {'40', '1'},
        'DIMENSION': common | {'13', '23', '14', '24', '1'},
        'ELLIPSE': common | {'11', '21', '40', '41', '42'},
        'SPLINE': common | {'11', '21', '40', '41', '42', '70'},
        'VERTEX': common | {'42', '70'},
    }.get(kind, common)
    return [(code, value) for code, value in entity[2] if code in keep]


def _raw_geometry(path):
    """Read converter DXF tags directly: LibreDWG emits invalid OBJECT handles.

    Entity tags remain valid, so compare their geometry without discarding a
    sound DWG merely because its ancillary OBJECTS table is malformed.
    """
    raw = path.read_bytes()
    try:
        # The independent LibreDWG reader has been observed labelling an
        # ANSI_936 drawing as ANSI_1252 while retaining its GBK text bytes.
        # The bridge input is always GBK, so decode that byte stream first.
        lines = raw.decode('gbk').splitlines()
    except UnicodeError as exc:
        raise ValueError('DWG 回读 DXF 文字编码无效') from exc
    if len(lines) % 2:
        raise ValueError('DWG 回读 DXF 标签不完整')
    tags = [(lines[i].strip(), lines[i+1].strip()) for i in range(0, len(lines), 2)]
    units = None
    entities = []
    section = None
    current = None
    for i, (code, value) in enumerate(tags):
        if (code, value) == ('0', 'SECTION') and i+1 < len(tags):
            section = tags[i+1][1]
            current = None
        elif (code, value) == ('0', 'ENDSEC'):
            section = None
            current = None
        elif section == 'HEADER' and (code, value) == ('9', '$INSUNITS') and i+1 < len(tags):
            units = int(tags[i+1][1])
        elif section == 'ENTITIES':
            if code == '0':
                current = [value, None, []]
                entities.append(current)
            elif current is not None:
                if code == '8':
                    current[1] = decode_dxf_unicode(value)
                elif code in {'10', '20', '11', '21', '12', '22', '13', '23', '14', '24', '40', '41', '42', '50', '51', '70'}:
                    try:
                        current[2].append((code, float(value)))
                    except ValueError as exc:
                        raise ValueError('DWG 回读图形数值无效') from exc
                elif code == '1':
                    current[2].append((code, decode_dxf_unicode(value)))
    return units, entities


def _font():
    if not CHINESE_FONT.is_file():
        raise ValueError(f'缺少生产 PDF 的中文字体：{CHINESE_FONT}')
    if 'ProductionChinese' not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont('ProductionChinese', str(CHINESE_FONT)))
    return 'ProductionChinese'


def _sheet_scale(width, height):
    for denominator in (1, 2, 5, 10, 20, 50, 100, 200, 500):
        if width / denominator <= 350 and height / denominator <= 190:
            return denominator
    raise ValueError('图形超过 A3 比例范围')


def _draw_fitted(pdf, value, x, y, max_width, font, size=9):
    value = str(value)
    while size > 6 and pdfmetrics.stringWidth(value, font, size) > max_width:
        size -= .5
    if pdfmetrics.stringWidth(value, font, size) > max_width:
        raise ValueError('图纸标题或备注过长，无法完整排版')
    pdf.setFont(font, size)
    pdf.drawString(x, y, value)


def _sheet_frame(pdf):
    pdf.setStrokeColor(colors.darkgrey)
    pdf.setLineWidth(.35)
    pdf.rect(10*mm, 10*mm, 400*mm, 277*mm, stroke=1, fill=0)
    pdf.line(10*mm, 40*mm, 410*mm, 40*mm)
    pdf.line(10*mm, 268*mm, 410*mm, 268*mm)


def _pdf(job, parts, sources, assembly):
    output = io.BytesIO()
    cut_unit = (job.get('output_profile') or {}).get('units','mm')
    font = _font()
    pdf = canvas.Canvas(output, pagesize=(595, 842), pageCompression=1)
    pdf.setTitle(f"{job['filename']} 生产图 V{job['revision']}")
    for part in parts:
        if part['classification'] != 'make':
            continue
        width, height = map(float, part['size'])
        denominator = _sheet_scale(width, height)
        unit = mm / denominator
        pdf.setPageSize((420*mm, 297*mm))
        _sheet_frame(pdf)
        _draw_fitted(pdf, f"{'演示草稿 · ' if job.get('demo') else ''}零件 {part['n']} {part.get('part_name', '')} · 版本 {job['revision']} · {job['filename']}",
                     15*mm, 283*mm, 390*mm, font, 12)
        _draw_fitted(pdf, f"A3 比例 1:{denominator} · 单位 mm · 每套 {part['per_set']} 件 · 共 {part['per_set'] * job['order_sets']} 件",
                     15*mm, 274*mm, 390*mm, font, 9)
        _draw_fitted(pdf, f"生产单 {job.get('production_id', '')} · 材料 {part['material']} · 厚 {part['thickness']} mm",
                     15*mm, 269*mm, 390*mm, font, 8)
        ox = (30 + (350-width/denominator)/2) * mm
        oy = (52 + (190-height/denominator)/2) * mm
        ms = sources[part['n']].modelspace()
        pdf.setLineWidth(.5)
        for entity in ms:
            if entity.dxf.layer not in ('CUT',*FLAT_PROCESS_LAYERS.values()):
                continue
            pdf.setStrokeColor({'CUT': colors.black, 'CUT_OPEN':colors.black, 'MARK': colors.blue,
                                'PUNCH': colors.red}[entity.dxf.layer])
            typ = entity.dxftype()
            if typ == 'LINE':
                a, b = entity.dxf.start, entity.dxf.end
                pdf.line(ox + a.x * unit, oy + a.y * unit, ox + b.x * unit, oy + b.y * unit)
            elif typ == 'CIRCLE':
                c = entity.dxf.center
                pdf.circle(ox + c.x * unit, oy + c.y * unit, entity.dxf.radius * unit, stroke=1, fill=0)
            elif typ == 'ARC':
                c = entity.dxf.center
                r = entity.dxf.radius
                pdf.arc(ox + (c.x-r)*unit, oy + (c.y-r)*unit, ox + (c.x+r)*unit, oy + (c.y+r)*unit,
                        startAng=entity.dxf.start_angle, extent=(entity.dxf.end_angle-entity.dxf.start_angle)%360)
            elif typ == 'POINT':
                p = entity.dxf.location
                x, y = ox+p.x*unit, oy+p.y*unit
                pdf.line(x-1.5*mm, y, x+1.5*mm, y)
                pdf.line(x, y-1.5*mm, x, y+1.5*mm)
            else:
                # Tessellate source curves only for PDF; DXF/DWG keep editable semantics.
                from ezdxf.path import make_path
                points = list(make_path(entity).flattening(distance=.05, segments=8))
                for a, b in zip(points, points[1:]):
                    pdf.line(ox+a.x*unit, oy+a.y*unit, ox+b.x*unit, oy+b.y*unit)
        pdf.setStrokeColor(colors.blue)
        for index, bend in enumerate(part.get('bends') or [], 1):
            a, b = bend['points'][0], bend['points'][-1]
            pdf.line(ox+a[0]*unit, oy+a[1]*unit, ox+b[0]*unit, oy+b[1]*unit)
            cx, cy = (a[0]+b[0])/2, (a[1]+b[1])/2
            pdf.setFont(font, 7)
            pdf.drawString(ox+cx*unit+2*mm, oy+cy*unit+2*mm,
                           f"B{index} {bend['angle']:g}° {'上' if bend.get('direction') == 'UP' else '下'} R{bend['radius']:g}")
        pdf.setFillColor(colors.black)
        pdf.setStrokeColor(colors.green)
        pdf.line(ox, oy-8*mm, ox+width*unit, oy-8*mm)
        pdf.line(ox-8*mm, oy, ox-8*mm, oy+height*unit)
        pdf.setFont(font, 8)
        pdf.drawCentredString(ox+width*unit/2, oy-12*mm, f'{width:g} mm')
        pdf.drawString(ox-18*mm, oy+height*unit/2, f'{height:g} mm')
        _draw_fitted(pdf, f"展开 {width:g} × {height:g} mm · 黑线切割 / 蓝线折弯与标记 / 红色冲孔定位 · 切割 DXF 1:1 {cut_unit} · 工艺 DWG 1:1 mm",
                     15*mm, 26*mm, 390*mm, font, 8)
        _draw_fitted(pdf, f"工艺备注：{part.get('note') or '无'}", 15*mm, 18*mm, 390*mm, font, 8)
        for index, process in enumerate(part.get('processes') or [], 1):
            if process['kind'] in FLAT_PROCESS_LAYERS:
                pdf.setFont(font, 7)
                pdf.drawString(ox+process['x']*unit+2*mm,
                               oy+process['y']*unit+2*mm, f'P{index}')
        if part.get('shop_plan'):
            from shop_plan_export import pdf_marks
            pdf_marks(pdf,font,part,'flat',ox,oy,unit)
        pdf.showPage()
        detail_lines = [f"折弯 {i}：{bend['angle']:g}° · {'向上' if bend.get('direction') == 'UP' else '向下'} · 内半径 {bend['radius']:g} mm · 端点 {bend.get('points')}"
                        for i, bend in enumerate(part.get('bends') or [], 1)]
        detail_lines += [f"工序 {i} · {process['kind']} · {_process_label(process)} · 视图 {process.get('view', 'flat')} · 坐标 {process.get('x', '')}, {process.get('y', '')}"
                         for i, process in enumerate(part.get('processes') or [], 1)]
        if part.get('shop_plan'):
            from shop_plan_export import describe, location
            detail_lines.extend(f"P{i:02d} · {describe(op)} · {op.get('view','flat')} · {location(op)}"
                                for i,op in enumerate(part['shop_plan']['operations'],1))
        if part.get('forming_plan'):
            detail_lines.extend(forming_label(b) for b in part.get('bends',[]) if b.get('id'))
            detail_lines.append('成形依据 '+part['forming_plan']['source'])
        if detail_lines:
            _pdf_details(pdf, font, job, part, detail_lines)
        for view in _validated_views(part.get('views')).values():
            view_title='原 STEP 成形参考' if part.get('forming_plan') else '实际投影'
            _pdf_view(pdf, font, view, f"零件 {part['n']} {part.get('part_name', '')} {view_title}", job,
                      [p for p in part.get('processes') or []
                       if p['kind'] in ('press', 'note', 'hem', 'bend')], part)
    for view in assembly.values():
        all_processes = [p for part in parts for p in part.get('processes') or []
                         if p['kind'] in ('weld', 'assembly')]
        _pdf_view(pdf, font, view, '装配实际投影', job, all_processes)
    pdf.save()
    return output.getvalue()


def _pdf_details(pdf, font, job, part, lines):
    for start in range(0, len(lines), 32):
        pdf.setPageSize((420*mm, 297*mm))
        _sheet_frame(pdf)
        _draw_fitted(pdf, f"零件 {part['n']} 工艺注记 · {job['filename']} · 版本 {job['revision']}",
                     15*mm, 283*mm, 390*mm, font, 11)
        for index, line in enumerate(lines[start:start+32]):
            _draw_fitted(pdf, line, 20*mm, (265-index*7)*mm, 380*mm, font, 8)
        pdf.showPage()


def _pdf_view(pdf, font, view, title, job, processes, part=None):
    width, height = map(float, view['size'])
    denominator = _sheet_scale(width, height)
    unit = mm / denominator
    pdf.setPageSize((420*mm, 297*mm))
    _sheet_frame(pdf)
    _draw_fitted(pdf, f"{title} {view['name']} · 版本 {job['revision']} · A3 比例 1:{denominator} · 单位 mm",
                 15*mm, 283*mm, 390*mm, font, 11)
    if part:
        context = (f"生产单 {job.get('production_id', '')} · 材料 {part['material']} · 厚 {part['thickness']} mm · "
                   f"每套 {part['per_set']} 件 · 总数 {part['per_set'] * job['order_sets']} 件")
    else:
        context = f"生产单 {job.get('production_id', '')} · {job['order_sets']} 套 · 装配备注 {job.get('assembly_note') or '无'}"
    _draw_fitted(pdf, context, 15*mm, 274*mm, 390*mm, font, 8)
    _draw_fitted(pdf, f"源文件 {job['filename']}",
                 15*mm, 269*mm, 390*mm, font, 8)
    ox = (30 + (350-width/denominator)/2) * mm
    oy = (52 + (190-height/denominator)/2) * mm
    x0, y0 = view['origin']
    pdf.setStrokeColor(colors.black)
    for a, b in _view_segments(view):
        pdf.line(ox+(a[0]-x0)*unit, oy+(a[1]-y0)*unit,
                 ox+(b[0]-x0)*unit, oy+(b[1]-y0)*unit)
    pdf.setFont(font, 8)
    for process in processes or []:
        if process.get('view') == view['name'] and process.get('x') is not None and process.get('y') is not None:
            x, y = ox+(process['x']-x0)*unit, oy+(process['y']-y0)*unit
            pdf.setStrokeColor(colors.red)
            pdf.circle(x, y, 1.5*mm, fill=0)
            _draw_fitted(pdf, f"{process['kind']}：{_process_label(process)}",
                         min(x+3*mm, 320*mm), y+2*mm, 85*mm, font, 8)
    if part and part.get('shop_plan'):
        from shop_plan_export import pdf_marks
        pdf_marks(pdf,font,part,view['name'],ox-x0*unit,oy-y0*unit,unit)
    pdf.setStrokeColor(colors.green)
    pdf.line(ox, oy-8*mm, ox+width*unit, oy-8*mm)
    pdf.line(ox-8*mm, oy, ox-8*mm, oy+height*unit)
    pdf.setFont(font, 8)
    pdf.drawCentredString(ox+width*unit/2, oy-12*mm, f'{width:g} mm')
    pdf.drawString(ox-18*mm, oy+height*unit/2, f'{height:g} mm')
    pdf.showPage()


def _workbook(job, parts):
    book = Workbook()
    summary = book.active
    summary.title = '整单'
    for row in [('源文件', job['filename']), ('生产单号', job.get('production_id', '')),
                ('订单套数', job['order_sets']), ('版本', job['revision']),
                ('演示草稿', '是' if job.get('demo') else '否'),
                ('装配说明', job.get('assembly_note', '')),
                ('装配来源', job.get('assembly_path', ''))]:
        summary.append([_safe_cell(x) for x in row])
    sheet = book.create_sheet('零件清单')
    sheet.append(['零件号', '零件名称', '分类', '材料', '厚度 mm', '展开尺寸 mm', '每套数量',
                  '订单总数量', '状态', '版本', '备注', '来源证据', '装配路径', '展开基准'])
    for part in parts:
        size = part.get('size') or ['', '']
        counted_as_purchase=bool(job.get('intake') and part['classification']=='buy')
        qty=part['per_set']
        note=part.get('note','')
        if counted_as_purchase:
            note='该行是装配实体位置，采购用量见「采购清单」。'+note
        sheet.append([part['n'], _safe_cell(part.get('part_name', '')), part['classification'],
                      _safe_cell(part.get('material', '')), part.get('thickness', ''),
                      f'{size[0]} × {size[1]}' if len(size) == 2 else '', None if counted_as_purchase else qty,
                      None if counted_as_purchase else qty * job['order_sets'], part.get('status', ''), job['revision'],
                      _safe_cell(note), _safe_cell(str(part.get('evidence', ''))),
                      _safe_cell(' / '.join(map(str, part.get('assembly_path') or []))),
                      _safe_cell(json.dumps(part.get('draw_basis', part.get('basis', '')),
                                            ensure_ascii=False))])
    process_sheet = book.create_sheet('工序')
    cards = book.create_sheet('工艺卡')
    cards.append(['零件号','名称','折位','方向','角度 °','内半径 mm','每道扣除 mm','K 因子',
                  '适用工艺依据','参数来源','加工注意事项','模板及版本','设备','模具'])
    template = job.get('process_template') or {}
    for part in parts:
        if part['classification']!='make':
            continue
        spec = part.get('acceptance') or {}
        native = (part.get('edit') or {}).get('native_unfold') or {}
        for index,bend in enumerate(part.get('bends') or [{}],1):
            values = [part['n'],part.get('part_name'),index if bend else None,bend.get('direction'),
                      bend.get('angle'),bend.get('radius'),bend.get('deduction_mm'),native.get('k'),
                      spec.get('process_source'),bend.get('parameter_source') or part.get('evidence'),
                      part.get('note'),f"{template['id']} V{template['revision']}" if template else None,
                      spec.get('machine'),spec.get('tooling')]
            cards.append([_safe_cell(value) for value in values])
    process_sheet.append(['零件号', '工序类型', '工序说明', '视图', 'X mm', 'Y mm', 'X2 mm', 'Y2 mm', '版本',
                          '轮廓类型', '圆弧半径 mm', '起角 °', '终角 °','五金型号','加工面','模具','凸向'])
    for part in parts:
        for process in part.get('processes') or []:
            process_sheet.append([part['n'], process['kind'], _safe_cell(process.get('label', '')),
                                  process.get('view', 'flat'), process.get('x'), process.get('y'),
                                  process.get('x2'), process.get('y2'), job['revision'],
                                  '圆弧' if process.get('geometry')=='arc' else '',
                                  process.get('radius'),process.get('start_angle'),process.get('end_angle'),
                                  *[_safe_cell(process.get(k,'')) for k in ('model','face','tool','direction')]])
    if job.get('intake',{}).get('purchases'):
        sheet=book.create_sheet('采购清单')
        sheet.append(['供货方式','型号或图号','每套数量','订单总数','交付图纸及版次','对应位置','依据','压铆安装需求/套'])
        for p in job['intake']['purchases']:
            sheet.append(['按图外购' if p['supply']=='outsource' else '标准件采购',
                          _safe_cell(p['model']),p['per_set'],p['quantity'],_safe_cell(p['drawing_reference']),
                          ', '.join(map(str,[*p['parts'],*p.get('references',[])])),_safe_cell(p['source']),p.get('installed_per_set')])
    if any(p.get('checks') for p in parts):
        sheet=book.create_sheet('工艺核对')
        sheet.append(['零件号','核对项','工单或图纸依据','实测结果','核准状态'])
        for part in parts:
            for check in part.get('checks',[]):
                row=check['requirement']
                sheet.append([part['n'],_safe_cell(row['label']),_safe_cell(row['source']),
                              _safe_cell('师傅按依据核对' if row['kind']=='manual' else check['message']),
                              '已逐项核准' if part.get('signed') else '待核准'])
    if job.get('references'):
        refs = book.create_sheet('附属项')
        refs.append(['编号', '名称', '每套数量', '订单总数量', '处理方式', '采购型号', '来源证据', '版本'])
        for ref in job['references']:
            refs.append([_safe_cell(ref['id']), _safe_cell(ref['name']), ref['quantity'],
                         ref['quantity'] * job['order_sets'], ref['disposition'],
                         _safe_cell(ref.get('reference_name', '')),
                         _safe_cell(ref['evidence']), job['revision']])
    if any(p.get('shop_plan') for p in parts):
        from shop_plan_export import sheets
        sheets(book,parts,cards)
    if any(p.get('forming_plan') for p in parts):
        steps=book.create_sheet('板坯与折序')
        steps.append(['源件','板坯','道次','折位','翻面及活动侧','角度 °','内 R mm','工艺依据','工位核查'])
        for p in parts:
            if not p.get('forming_plan'):
                continue
            for b in p.get('bends') or [{}]:
                steps.append([_safe_cell(v) for v in [p['forming_parent'],p['forming_index'],b.get('sequence'),b.get('id'),
                    forming_label(b) if b.get('id') else '无折位',b.get('angle'),b.get('radius'),p['forming_plan']['source'],
                    p.get('forming_problem') or '按本版成形方案已核']])
    for ws in book:
        ws.freeze_panes = 'A2'
        ws.auto_filter.ref = ws.dimensions
        for cell in ws[1]:
            cell.font = Font(bold=True, color='FFFFFF')
            cell.fill = PatternFill('solid', fgColor='1C4158')
        for column in ws.columns:
            letter = column[0].column_letter
            ws.column_dimensions[letter].width = min(52, max(13, max(len(str(c.value or '')) for c in column) + 2))
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def write_production_zip(archive, job, parts, drawing_dir):
    """Append complete production deliverables to an open ZipFile.

    Raises ValueError before writing when geometry, views, or mandatory DWG
    conversion cannot be verified.  Callers should discard the ZIP on error.
    """
    drawing_dir = Path(drawing_dir)
    job, parts = _resolve_views(job, parts, drawing_dir)
    make, assembly = _validate(job, parts)
    staged = []
    pdf_sources = {}
    with tempfile.TemporaryDirectory(prefix='production-export-') as root:
        temp = Path(root)
        for part in make:
            number = part['n']
            if part.get('forming_plan'):
                record={k:part.get(k) for k in ('forming_parent','forming_index','forming_count','forming_edition','forming_offset_mm',
                                                'forming_plan','forming_report','forming_problem')}
                staged.append((f'零件{number:03d}/拆缝与折弯.json',json.dumps(record,ensure_ascii=False,indent=2)))
            if part.get('shop_plan'):
                from shop_plan_export import workbook
                staged.append((f'零件{number:03d}/工艺卡与检验表.xlsx',workbook(part)))
                proof={k:part.get(k) for k in ('shop_edition','shop_plan','shop_inspection','shop_article','shop_physical')}
                staged.append((f'零件{number:03d}/后工序与首件.json',json.dumps(proof,ensure_ascii=False,indent=2)))
            if part.get('drawing_process'):
                archive.writestr(f'图纸工艺/零件{number:03d}.json',
                                 json.dumps(part['drawing_process'], ensure_ascii=False, indent=2))
            cutting_bytes, report, source, final_doc = _prepare_cutting_dxf(
                drawing_dir / f'{number}-cut.dxf', part, job)
            prior = part.get('dxf_validation') or {}
            if prior and prior.get('passed') is False:
                fail(report, 'previous_validation', '当前工单记录的最终切割 DXF 校验未通过')
                raise FinalDxfError(report)
            for key in ('source_dxf_sha256', 'sha256'):
                if prior.get(key) and prior[key] != report[key]:
                    fail(report, 'hash_changed', '切割图与已校验版本摘要不一致', field=key,
                         expected=prior[key], actual=report[key])
                    raise FinalDxfError(report)
            bend_layer = report['output_profile']['engineering_bend_layer']
            target = _drawing(source, part, job, bend_layer=bend_layer)
            target.encoding = 'gbk'
            dxf = temp / f'{number}.dxf'
            dwg = temp / f'{number}.dwg'
            target.saveas(dxf, encoding='gbk')
            observed = []
            for bend in ezdxf.readfile(dxf).modelspace().query('LINE'):
                if bend.dxf.layer == bend_layer:
                    start, end = bend.dxf.start, bend.dxf.end
                    observed.append([[start.x, start.y], [end.x, end.y]])
            report['engineering_drawing'] = dict(dxf_sha256=sha256(dxf.read_bytes()).hexdigest(),
                                                 bend_layer=bend_layer, measured_bend_lines_mm=observed)
            remaining = list(observed)
            for start, end in report['expected']['bend_lines_mm']:
                shape = 'LINE', (*start, *end)
                hit = next((i for i, (a, b) in enumerate(remaining)
                            if same_process(shape, ('LINE', (*a, *b)), READBACK_MM)), None)
                if hit is None:
                    fail(report, 'bend_geometry', '生产图折位与展开折线不一致', expected=[start, end])
                else:
                    remaining.pop(hit)
            if remaining:
                fail(report, 'bend_geometry', '生产图有多余折位', actual=remaining)
            if report['failures']:
                raise FinalDxfError(report)
            _roundtrip_dwg(dxf, dwg, temp)
            prefix = f"零件{number:03d}/"
            if 'drawing_checks' in report:
                part['checks'] = report['drawing_checks']
            if prior:
                report.update(source_step_sha256=prior.get('step_sha256') or prior.get('source_step_sha256'), algorithm_version=prior.get('algorithm_version'),
                              calculation_run=prior.get('calculation_run'), production_run=job.get('run'),
                              process_revision=prior.get('process_revision'), quality_level=part.get('quality_level'),
                              review_records=part.get('review_records',[]),
                              acceptance=part.get('acceptance'), acceptance_result=part.get('acceptance_result'))
            pdf_sources[number] = final_doc
            dwg_bytes = dwg.read_bytes()
            report['engineering_drawing']['dwg_sha256'] = sha256(dwg_bytes).hexdigest()
            staged.extend([(prefix+'切割与工艺.dxf', cutting_bytes),
                           (prefix+'生产图_R2000.dwg', dwg_bytes),
                           (prefix+'DXF校验.json', json.dumps(report, ensure_ascii=False, allow_nan=False).encode())])
        if assembly:
            dxf = temp / 'assembly.dxf'
            dwg = temp / 'assembly.dwg'
            _assembly_drawing(job, parts, assembly).saveas(dxf, encoding='gbk')
            _roundtrip_dwg(dxf, dwg, temp)
            staged.append(('装配实际投影_R2000.dwg', dwg.read_bytes()))
        staged.append(('生产图.pdf', _pdf(job, parts, pdf_sources, assembly)))
        staged.append(('生产清单.xlsx', _workbook(job, parts)))
    for name, data in staged:
        archive.writestr(name, data)
