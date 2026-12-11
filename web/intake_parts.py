"""Recognition hints. Names propose a disposition; the order confirms it."""
import re


FITTING = re.compile(r'(?<![A-Z0-9])(?:BSO(?:A|S)?|SO(?:A|S)?|CLS|CLA|S|FHS?|FH4|FHA|SP)[- _]M?\d+(?:[.-]\d+)*(?:[-_][A-Z0-9]+)*', re.I)
PURCHASE = re.compile(r'断路器|继电器|接触器|天线|电插锁|喇叭|航插|磁铁|摄像头|RJ45|开关电源|压铆螺[母柱钉]|螺母柱|螺栓|轴承', re.I)
MOUNT = re.compile(r'安装板|支[架撑]|固定[板座架]|安装[梁架座]|盖板|底板')
OUTSOURCE = re.compile(r'亚克力|有机玻璃|绝缘板|环氧板|(?:^|[^a-z])PC[板片]', re.I)


def source_unit(part):
    nodes = part.get('assembly_nodes') or []
    for node in nodes:
        name = node.get('definition_name') or node['name']
        if not MOUNT.search(name):
            fitting = FITTING.search(name)
            if fitting or PURCHASE.search(name):
                return 'buy', node, fitting[0].upper() if fitting else ''
        if OUTSOURCE.search(name):
            return 'outsource', node, ''
    return '', nodes[-1] if nodes else {}, ''


def resolve_material(config, part):
    n = str(part['n'])
    if n in config['materials']:
        return config['materials'][n]
    explicit = part.get('source_materials', [])
    if len(explicit) == 1:
        return explicit[0]
    if explicit or part.get('supply_candidate'):
        return ''
    note = config.get('drawing_stock', {}).get(part.get('occurrence_key'), {})
    return config['material'] or note.get('material', '')


def sheet_recognition(part, decision):
    """Keep the geometric assessment separate from make/buy and drawing approval."""
    gauge = part.get('thickness_evidence') or {}
    if (decision.get('supply')=='buy' and decision.get('supply_source') and part.get('fitting_model')
            and decision.get('model')==part['fitting_model'] and part.get('fitting_axis')):
        return dict(category='non_sheet_metal', label='非钣金件', basis='型号、同轴圆柱几何及本单确认的标准紧固件',
                    source=decision['supply_source'], model=part['fitting_model'])
    if gauge.get('confidence') in ('flat_solid_verified','fold_model_verified'):
        return dict(category='recognized_sheet_metal',label='已识别钣金',basis='相向板面测厚及平板或折弯模型验证')
    if gauge or part.get('kind')=='原生展开':
        return dict(category='suspected_sheet_metal',label='疑似钣金',basis='有候选板厚或展开记录，原件识别依据待补')
    return dict(category='undetermined',label='无法判断',basis='缺少能够独立判定原件类型的几何或工单依据')
