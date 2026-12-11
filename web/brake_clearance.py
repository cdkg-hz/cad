"""Bounded transverse clearance check for a prismatic sheet with parallel bends.

The provided path is piecewise linear in the machine coordinates and forming
angle. Self-clearance, part-to-obstacle clearance, and punch-to-die clearance
are tested continuously along that path using displacement bounds.
"""
from dataclasses import dataclass
from itertools import combinations
import math

from shapely import affinity
from shapely.errors import GEOSException
from shapely.geometry import Polygon, box
from shapely.ops import nearest_points


PHASES = ('load', 'form', 'retract', 'unload')
PHASE_NAMES = dict(load='送入', form='折弯下行', retract='退刀', unload='取出')
EQUIPMENT_NAMES = dict(machine='机床', punch='上模', die='下模')
GEOMETRY_TOL = .002  # Millimetres. Includes the workbench drawing grid.
NUMERIC_TOL = 1e-6
MAX_SWEEP_SUBDIVISIONS = 9
MAX_PAIR_TESTS = 40000
SCOPE = ('按录入的横截面、逐道定位与行程核验送入、折弯下行、退刀及取出。'
         '结果覆盖本截面内的板料、机床及刀模，工件掉头、轴向端部、道间换位、夹持与吨位需另核。')


class ClearanceInputError(ValueError):
    pass


@dataclass(frozen=True)
class Bend:
    id: str
    station: float
    allowance: float
    theta: float  # Signed rotation from left to right in the unfolded coordinates.
    neutral: float  # Offset of the neutral axis from the inside surface in mm.
    reversed_axis: bool  # The displayed DXF arrow points against the shared section axis.


@dataclass(frozen=True)
class Profile:
    equipment: str
    name: str
    shape: Polygon
    moving: bool
    envelope: bool


@dataclass(frozen=True)
class Pose:
    x: float
    y: float
    rotation: float  # Radians, counterclockwise in the machine coordinates.
    ram: float
    fraction: float


def _require(condition, message):
    if not condition:
        raise ClearanceInputError(message)


def _number(value, label, lower=-100000, upper=100000):
    _require(type(value) in (int, float) and lower <= value <= upper, f'请填写有效的{label}。')
    return float(value)


def _text(value, label):
    _require(isinstance(value, str) and 0 < len(value.strip()) <= 500, f'请填写{label}。')
    return value.strip()


def _point(point, label):
    _require(isinstance(point, (list, tuple)) and len(point) == 2, f'{label}需要二维毫米坐标。')
    return tuple(_number(value, label) for value in point)


def _polygon(raw, label, limit=160):
    _require(isinstance(raw, list) and 3 <= len(raw) <= limit, f'{label}需有 3 至 {limit} 个轮廓顶点。')
    poly = Polygon([_point(point, label) for point in raw])
    _require(poly.is_valid and poly.area > NUMERIC_TOL, f'{label}必须是无交叉的实心闭合轮廓。')
    return poly


def _flat_section(flat_outline, expected_bends, thickness):
    _require(isinstance(expected_bends, (list, tuple)) and 1 <= len(expected_bends) <= 12
             and all(isinstance(row, dict) for row in expected_bends), '缺当前工单的折位和工序顺序，最多核验 12 道。')
    rows = {}
    for row in expected_bends:
        bid = _text(row.get('id'), '工单折位编号')
        _require(bid not in rows, '工单有重复折位编号。')
        points = row.get('points')
        _require(isinstance(points, list) and 2 <= len(points) <= 160, f'{bid} 缺当前下料图的折位坐标。')
        rows[bid] = (row, [_point(point, bid) for point in points])

    if isinstance(flat_outline, Polygon):
        outline = flat_outline
    else:
        _require(isinstance(flat_outline, list) and len(flat_outline) == 1,
                 '需当前下料图的单一无内孔轮廓。')
        outline = _polygon(flat_outline[0], '下料轮廓', 2500)
    _require(outline.is_valid and not outline.is_empty and not outline.interiors,
             '需当前下料图的单一无内孔轮廓。')

    points = rows[min(rows)][1]
    dx, dy = (points[-1][index] - points[0][index] for index in range(2))
    length = math.hypot(dx, dy)
    _require(length > GEOMETRY_TOL, '当前折位长度不明确。')
    # Set the axial sign independently of the order and DXF endpoint orientation.
    sign = 1 if (dy if abs(dy) >= abs(dx) else dx) > 0 else -1
    zx, zy = sign * dx / length, sign * dy / length
    ux, uy = zy, -zx
    rotated = affinity.affine_transform(outline, [ux, uy, zx, zy, 0, 0])
    min_x, min_z, max_x, max_z = rotated.bounds
    width = _number(max_x - min_x, '截面展开宽', .1, 100000)
    _number(max_z - min_z, '折弯轴向长度', .1, 100000)
    rect = box(min_x, min_z, max_x, max_z)
    _require(rotated.boundary.hausdorff_distance(rect.boundary) <= GEOMETRY_TOL,
             '当前轮廓沿折弯轴的截面有变化，需要逐截面或三维核验。')

    bends = []
    for bid, (row, points) in rows.items():
        across = [x * ux + y * uy for x, y in points]
        axial = [x * zx + y * zy for x, y in points]
        _require(max(across) - min(across) <= GEOMETRY_TOL
                 and abs(min(axial) - min_z) <= GEOMETRY_TOL and abs(max(axial) - max_z) <= GEOMETRY_TOL
                 and abs(abs(axial[-1] - axial[0]) - (max_z - min_z)) <= GEOMETRY_TOL,
                 f'{bid} 不是贯穿板宽的平行直折位。')
        direction = row.get('direction')
        _require(direction in ('UP', 'DOWN'), f'{bid} 缺展开面折弯方向。')
        angle = _number(row.get('angle'), f'{bid} 折弯角', .1, 179.9)
        radius = _number(row.get('radius'), f'{bid} 内 R', GEOMETRY_TOL)
        theta = math.radians(angle)
        allowance = row.get('allowance_mm')
        if allowance is None and abs(angle - 90) <= NUMERIC_TOL and row.get('parameter_source'):
            deduction = _number(row.get('deduction_mm'), f'{bid} 的 90° 外尺寸扣除')
            allowance = 2 * (radius + thickness) - deduction
        allowance = _number(allowance, f'{bid} 展开弧长', GEOMETRY_TOL)
        neutral = allowance / theta - radius
        _require(-NUMERIC_TOL <= neutral <= thickness + NUMERIC_TOL,
                 f'{bid} 的展开弧长、板厚和内 R 无法形成一致的圆弧截面。')
        bends.append(Bend(bid, (min(across) + max(across)) / 2 - min_x, allowance,
                          theta if direction == 'UP' else -theta, neutral,axial[-1]<axial[0]))

    bends.sort(key=lambda bend: bend.station)
    end = 0
    for bend in bends:
        _require(bend.station - bend.allowance / 2 - end > GEOMETRY_TOL,
                 f'{bend.id} 的展开弯曲区重叠或无可定位直边。')
        end = bend.station + bend.allowance / 2
    _require(width - end > GEOMETRY_TOL, f'{bends[-1].id} 的展开弯曲区延伸到板端。')
    return width, max_z - min_z, bends, list(rows)


def _equipment(spec, expected_equipment):
    profiles, sources, issues = [], {}, []
    for equipment, label in EQUIPMENT_NAMES.items():
        try:
            row = spec.get(equipment)
            _require(isinstance(row, dict), f'缺{label}的装夹截面。')
            name = _text(row.get('id'), f'{label}编号或型号')
            expected = (expected_equipment or {}).get(equipment)
            _require(not expected or name == expected, f'{label}编号与本工单使用的设备不一致。')
            source = _text(row.get('source'), f'{label}图纸版次或实测来源')
            items = row.get('profiles')
            _require(isinstance(items, list) and 1 <= len(items) <= 12,
                     f'请填写 {label} 在工位的 1 至 12 个实体截面或保守包络。')
            group = []
            names = set()
            for item in items:
                _require(isinstance(item, dict), f'{label}截面格式无效。')
                title = _text(item.get('name'), f'{label}障碍名称')
                _require(title not in names, f'{label}障碍名称重复。')
                names.add(title)
                motion = {'punch': 'ram', 'die': 'fixed'}.get(equipment, item.get('motion'))
                _require(motion in ('ram', 'fixed'), f'请填写{title}随滑块或固定。')
                _require(item.get('kind') in ('solid', 'envelope'), f'请填写{title}的截面类型。')
                shape = _polygon(item.get('polygon'), title)
                group.append(Profile(equipment, title, shape, motion == 'ram', item['kind'] == 'envelope'))
            profiles.extend(group)
            sources[equipment] = dict(id=name, source=source)
        except ClearanceInputError as error:
            issues.append(dict(status='unverified', code='missing_profile', equipment=equipment, message=str(error)))
    return profiles, sources, issues


def _step_poses(row, bend, expected):
    source = _text(row.get('source'), f'{bend.id} 的装夹和行程依据')
    side, flip = row.get('moving_side'), row.get('flip')
    _require(side in ('left', 'right') and type(flip) is bool, f'{bend.id} 缺翻面和活动侧。')
    _require(('moving_side' not in expected or side == expected['moving_side'])
             and ('flip' not in expected or flip is expected['flip']), f'{bend.id} 翻面或活动侧与已排工序不符。')
    _require(flip == (bend.theta < 0), f'{bend.id} 的翻面使成形方向与上模下行相反。')
    raw = row.get('poses')
    _require(isinstance(raw, list) and len(raw) == 5, f'{bend.id} 缺送入、开折、下死点、退刀和取出五个位置。')
    poses = []
    for index, (stage, fraction) in enumerate(zip(('送入前', '开折', '下死点', '退刀后', '取出后'), (0, 0, 1, 1, 1))):
        record = raw[index]
        _require(isinstance(record, dict), f'{bend.id} 缺{stage}定位。')
        poses.append(Pose(_number(record.get('x_mm'), f'{bend.id} {stage}板料 X'),
                          _number(record.get('y_mm'), f'{bend.id} {stage}板料 Y'),
                          math.radians(_number(record.get('rotation_deg'), f'{bend.id} {stage}基准侧角度', -180, 180)),
                          _number(record.get('ram_y_mm'), f'{bend.id} {stage}滑块 Y'), fraction))
    _require(poses[0].ram >= poses[1].ram > poses[2].ram < poses[3].ram <= poses[4].ram,
             f'{bend.id} 的滑块需先下行成形再上行退刀。')
    _require(all(abs(pose.rotation) < math.pi / 2 for pose in poses[1:3]),
             f'{bend.id} 的成形定位无法保持所选活动侧。')
    return poses, source


def _mix(a, b, fraction):
    return (1 - fraction) * a + fraction * b


def _between(a, b, fraction):
    return Pose(_mix(a.x, b.x, fraction), _mix(a.y, b.y, fraction),
                _mix(a.rotation, b.rotation, fraction), _mix(a.ram, b.ram, fraction),
                _mix(a.fraction, b.fraction, fraction))


def _section(width, bends, thickness, bend_id, completed, side, flip, pose):
    """Return flange and bend-band solids in the machine coordinates."""
    blocks = []
    datum = None
    x = y = heading = flat_at = 0.
    error = 0.
    half = thickness / 2
    for bend in bends:
        start = bend.station - bend.allowance / 2
        straight = start - flat_at
        block = [(x, y, heading)]
        x += straight * math.cos(heading)
        y += straight * math.sin(heading)
        block.append((x, y, heading))
        blocks.append(block)
        if bend.id == bend_id and side == 'right':
            datum = (x, y, heading)
        fraction = 1 if bend.id in completed else pose.fraction if bend.id == bend_id else 0
        turn = bend.theta * fraction
        length = bend.allowance + (half - bend.neutral) * abs(turn)
        count = max(1, math.ceil(abs(turn) / math.radians(4)))
        arc = [(x, y, heading)]
        for point in range(1, count + 1):
            share = point / count
            angle = turn * share
            # Integrate a uniform curvature arc. This remains stable near zero angle.
            chord = length * share * (math.sin(angle / 2) / (angle / 2) if angle else 1)
            arc.append((x + chord * math.cos(heading + angle / 2),
                        y + chord * math.sin(heading + angle / 2), heading + angle))
        blocks.append(arc)
        if turn:
            sagitta = (length / abs(turn) + half) * 2 * math.sin(turn / (4 * count)) ** 2
            error = max(error, sagitta)
        x, y, heading = arc[-1]
        if bend.id == bend_id and side == 'left':
            datum = arc[-1]
        flat_at = bend.station + bend.allowance / 2
    remaining = width - flat_at
    blocks.append([(x, y, heading), (x + remaining * math.cos(heading), y + remaining * math.sin(heading), heading)])

    tx, ty, axis = datum
    sign = -1 if flip else 1

    def place(point, offset):
        x, y, tangent = point
        dx = x - math.sin(tangent) * offset - tx
        dy = y + math.cos(tangent) * offset - ty
        px = dx * math.cos(axis) + dy * math.sin(axis)
        py = sign * (-dx * math.sin(axis) + dy * math.cos(axis))
        return (pose.x + px * math.cos(pose.rotation) - py * math.sin(pose.rotation),
                pose.y + px * math.sin(pose.rotation) + py * math.cos(pose.rotation))

    shapes = [Polygon([place(point, half) for point in block] + [place(point, -half) for point in reversed(block)])
              for block in blocks]
    return shapes, error


def _witness(left, right, left_error, right_error):
    inside_left = left.buffer(-left_error)
    inside_right = right.buffer(-right_error)
    intersection = inside_left.intersection(inside_right)
    if intersection.area > NUMERIC_TOL ** 2:
        return intersection.representative_point()
    return None


def _phase(width, bends, thickness, completed, bend, profiles, side, flip, a, b, phase, error, budget):
    count = 2 * len(bends) + 1
    sheet = list(range(count))
    tools = list(range(count, count + len(profiles)))
    # Neighbouring sheet pieces share one tangent seam. Their adjacent geometry
    # cannot overlap for positive inner radius and a deflection below 180°.
    pairs = [(i, j) for i, j in combinations(sheet, 2) if j - i > 1]
    pairs += [(i, j) for i in sheet for j in tools]
    pairs += [(i, j) for i, j in combinations(tools, 2)
              if {profiles[i-count].equipment, profiles[j-count].equipment} == {'punch', 'die'}]
    overrides = {}
    samples = 0
    radius_bound = width + sum(abs(thickness / 2 - row.neutral) * abs(row.theta) for row in bends) + thickness
    d_angle = abs(bend.theta * (b.fraction - a.fraction))
    deformation = d_angle * (radius_bound + abs(thickness / 2 - bend.neutral))
    part_rate = math.hypot(b.x - a.x, b.y - a.y) + radius_bound * abs(b.rotation - a.rotation) + deformation
    rates = [part_rate] * count + [abs(b.ram - a.ram) if p.moving else 0 for p in profiles]
    envelopes = [False] * count + [p.envelope for p in profiles]
    sag_bound = max((row.allowance + thickness * abs(row.theta)) * math.radians(4) / 8 for row in bends)

    def compare(interval, low, high, depth):
        nonlocal samples
        if len(interval)>budget[0]:
            raise ClearanceInputError('本截面轨迹仍有未证实的间隙，已达细分计算上限。')
        budget[0]-=len(interval)
        midpoint = (low + high) / 2
        pose = _between(a, b, midpoint)
        parts, sagitta = _section(width, bends, thickness, bend.id, completed, side, flip, pose)
        shapes = parts + [affinity.translate(p.shape, yoff=pose.ram) if p.moving else p.shape for p in profiles]
        errors = [error + GEOMETRY_TOL + sagitta] * count + [error + NUMERIC_TOL] * len(profiles)
        interval_errors = [error + GEOMETRY_TOL + sag_bound] * count + errors[count:]
        samples += 1
        remaining = []
        for i, j in interval:
            if overrides.get((i, j), (None,))[0] == 'collision':
                continue
            motion = (rates[i] + rates[j]) * (high - low) / 2
            gap = shapes[i].distance(shapes[j])
            if gap > motion + interval_errors[i] + interval_errors[j]:
                continue
            envelope = envelopes[i] or envelopes[j]
            point = None if gap > 0 or envelope else _witness(shapes[i], shapes[j], errors[i], errors[j])
            if point is not None:
                overrides[(i, j)] = ('collision', point, pose, midpoint, gap, low, high)
            elif depth == MAX_SWEEP_SUBDIVISIONS or motion <= NUMERIC_TOL or (envelope and gap == 0):
                point = nearest_points(shapes[i], shapes[j])[0]
                prior = overrides.get((i, j))
                if prior is None or gap < prior[4]:
                    overrides[(i, j)] = ('unverified', point, pose, midpoint, gap, low, high)
            else:
                remaining.append((i, j))
        if remaining:
            compare(remaining, low, midpoint, depth + 1)
            compare(remaining, midpoint, high, depth + 1)

    if pairs:
        compare(pairs, 0, 1, 0)
    issues = {}
    for (i, j), (status, point, pose, midpoint, gap, low, high) in overrides.items():
        member = lambda index: f'工件截面段 {index + 1}' if index < count else profiles[index-count].name
        equipment = profiles[j-count].equipment if j >= count else 'workpiece'
        obstacle = member(j)
        key = (equipment, obstacle, member(i) if i >= count else '')
        previous = issues.get(key)
        if previous and (previous['status'] == 'collision' or status != 'collision' and gap >= previous['gap_mm']):
            continue
        if status == 'collision':
            message = f'{PHASE_NAMES[phase]}时，{member(i)}与{obstacle}发生实体相交。'
        elif envelopes[i] or envelopes[j]:
            message = f'{PHASE_NAMES[phase]}时，{member(i)}与{obstacle}的包络存在交叠可能，需查实形。'
        else:
            message = f'{PHASE_NAMES[phase]}时，{member(i)}与{obstacle}接触或间隙不足以覆盖轨迹和轮廓误差。'
        issues[key] = dict(status=status, code='intersection' if status == 'collision' else 'clearance_unresolved',
                           bend_id=bend.id, phase=phase, equipment=equipment, obstacle=obstacle, message=message,
                           xy_mm=[round(point.x, 3), round(point.y, 3)], gap_mm=round(gap, 4),
                           phase_progress=round(midpoint, 5), phase_interval=[round(low, 5), round(high, 5)],
                           angle_deg=round(math.degrees(abs(bend.theta) * pose.fraction), 3), ram_y_mm=round(pose.ram, 3))
    return list(issues.values()), samples


def _status(issues):
    if any(issue['status'] == 'collision' for issue in issues):
        return 'collision'
    return 'unverified' if issues else 'clear'


def _result(issues, steps, **evidence):
    status = _status(issues)
    summary = dict(clear='所核横截面和行程内有可证间隙。', collision='所核轨迹内发现实体相交。',
                   unverified='当前资料或间隙不足以确认本次折弯路径。')
    return dict(status=status, summary=summary[status], scope=SCOPE, issues=issues, steps=steps, **evidence)


def evaluate_clearance(spec, *, expected_bends=None, thickness_mm=None, flat_outline=None, expected_equipment=None):
    """Check a setup against server-sourced bend order, thickness and cut geometry.

    `position_error_mm` is the supplied bound for each occupied geometry,
    including profile dimensions, fixture positioning and path/model deviation.
    `poses` are entry, pre-forming, bottom, retracted and exit. Rotations refer
    to the fixed-side tangent, times to the linear interpolation of each phase.
    """
    steps, issues = [], []
    try:
        _require(isinstance(spec, dict), '缺折弯机、刀模截面和装夹行程资料。')
        thickness = _number(thickness_mm, '工单板厚', .1, 25)
        width, axial_length, bends, order = _flat_section(flat_outline, expected_bends, thickness)
        source = _text(spec.get('source'), '工位截面覆盖和轨迹误差的依据')
        error = _number(spec.get('position_error_mm'), '截面和轨迹的最大位置误差', 0, 100)
        raw_steps = spec.get('steps')
        _require(isinstance(raw_steps, list) and all(isinstance(row, dict) for row in raw_steps)
                 and [row.get('id') for row in raw_steps] == order, '截面检查的折位和道次必须与当前折弯顺序一致。')
        profiles, sources, issues = _equipment(spec, expected_equipment)
    except (ClearanceInputError, GEOSException) as exc:
        return _result([dict(status='unverified', code='missing_or_unsupported_input', message=str(exc))], steps)

    completed = set()
    budget=[MAX_PAIR_TESTS]
    by_id = {bend.id: bend for bend in bends}
    for index, (row, expected) in enumerate(zip(raw_steps, expected_bends), 1):
        bend = by_id[row['id']]
        step_issues, phases, samples, step_source = [], [], 0, ''
        try:
            poses, step_source = _step_poses(row, bend, expected)
            side=row['moving_side']
            if bend.reversed_axis:
                side='right' if side=='left' else 'left'
            for phase, a, b in zip(PHASES, poses, poses[1:]):
                found, evaluated = _phase(width, bends, thickness, completed, bend, profiles,
                                           side,row['flip'], a, b, phase, error, budget)
                step_issues.extend(found)
                phases.append(phase)
                samples += evaluated
        except (ClearanceInputError, GEOSException) as exc:
            step_issues.append(dict(status='unverified', code='missing_or_unsupported_pose', bend_id=bend.id, message=str(exc)))
        if len(sources) < len(EQUIPMENT_NAMES) and _status(step_issues) == 'clear':
            step_issues.append(dict(status='unverified', code='incomplete_equipment', bend_id=bend.id,
                                    message='此道次的机床与刀模截面资料未齐。'))
        for issue in step_issues:
            issue['step'] = index
        steps.append(dict(bend_id=bend.id, step=index, status=_status(step_issues), source=step_source,
                          moving_side=row.get('moving_side'), flip=row.get('flip'), phases=phases,
                          samples=samples, issues=step_issues))
        issues.extend(step_issues)
        completed.add(bend.id)
    return _result(issues, steps, sources=sources, source=source, position_error_mm=error,
                   section=dict(width_mm=round(width, 4), axial_length_mm=round(axial_length, 4), thickness_mm=thickness,
                                bends=[dict(id=bend.id, station_mm=round(bend.station, 4),
                                            allowance_mm=round(bend.allowance, 4)) for bend in bends]))
