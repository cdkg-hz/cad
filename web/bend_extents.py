"""Choose drawing endpoints from the centerline and the two physical flange seams."""
import hashlib
import json

import numpy as np
from shapely.geometry import LineString, Polygon

from cad_edits import EditError


# The ordinary unfold snaps the blank to a 0.001 mm grid.
TOL = .002


def merged_intervals(spans):
    merged = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1]+TOL:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    return merged


def supported_interval(sides, origin, axis, length):
    """Keep a single common run within this already-clipped centerline segment."""
    intervals = [(0., length)]
    for side in sides:
        spans = []
        for edge in side:
            a, b = sorted((np.asarray(edge)-origin) @ axis)
            if b-a > TOL:
                spans.append((a, b))
        runs = merged_intervals(spans)
        intervals = [(max(p, a), min(q, b)) for p, q in intervals for a, b in runs
                     if min(q, b)-max(p, a) > TOL]
    if len(intervals) == 1:
        return intervals[0]


def ends_at_shoulder(shell, tip, old_tip, axis, half_allowance):
    """An exterior square shoulder crosses the tangent and ends the flange there."""
    across = np.array([-axis[1], axis[0]])
    corners = np.asarray(shell.exterior.coords)-tip
    stations = corners @ axis
    offsets = corners @ across
    edges = (abs(stations[:-1]) <= TOL) & (abs(stations[1:]) <= TOL)
    spans = merged_intervals(tuple(sorted((offsets[i], offsets[i+1]))) for i in np.flatnonzero(edges))
    for off in (-half_allowance, half_allowance):
        if any(a < off-TOL and b > off+TOL for a, b in spans):
            tail = LineString([tip+off*across, old_tip+off*across])
            if shell.intersection(tail).length <= TOL:
                return True
    return False


def extent_key(bend, choices):
    def canonical(points):
        return sorted([round(float(v), 5) or 0. for v in xy] for xy in points)
    identity = [canonical(choices['centerline']), canonical(choices['flange']),
                bend['direction'], bend['radius'], bend['angle']]
    return hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()


def apply_bend_extents(bends, outline, selections):
    if not isinstance(selections, dict):
        raise EditError('折弯线端点选择格式无效。')
    used = set()
    shell = None
    for bend in bends:
        sides = bend.pop('contact_sides', [])
        half_allowance = bend.pop('half_allowance', None)
        if half_allowance is not None:
            bend['allowance_mm']=2*float(half_allowance)
        if (abs(bend['angle']-90) > .0001 or len(sides) != 2
                or not all(sides) or half_allowance is None):
            continue
        a, b = np.array([bend['points'][0], bend['points'][-1]])
        length = np.linalg.norm(b-a)
        if length <= TOL:
            continue
        axis = (b-a)/length
        interval = supported_interval(sides, a, axis, length)
        if interval is None:
            continue
        start, end = interval
        if start <= TOL and end >= length-TOL:
            continue
        first = a+start*axis if start > TOL else a
        last = a+end*axis if end < length-TOL else b
        if shell is None:
            shell = Polygon(np.asarray(outline.exterior.coords)-outline.bounds[:2])
        # Only a terminated flange with an actual transverse shoulder defaults to
        # the short mark. Ordinary corner relief retains the centerline convention.
        square = ((start <= TOL or ends_at_shoulder(shell, first, a, axis, half_allowance))
                  and (end >= length-TOL or ends_at_shoulder(shell, last, b, axis, half_allowance)))
        choices = dict(centerline=bend['points'], flange=np.round([first, last], 5).tolist())
        key = extent_key(bend, choices)
        default = 'flange' if square else 'centerline'
        selection = selections.get(key, default)
        if selection not in ('flange', 'centerline') or (key in selections and key in used):
            raise EditError('折弯线端点选项无效或位置重复，请重新核对。')
        used.add(key)
        bend.update(points=choices[selection], extent_choices=choices, extent_default=default, extent_key=key)
    if selections.keys()-used:
        raise EditError('折弯线端点选择与当前展开不匹配，请清除旧选择并重新核对。')
