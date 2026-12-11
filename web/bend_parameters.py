"""Shared geometry and rule matching for planar cylindrical bends."""
import math


RIGHT_ANGLE = 90
ANGLE_TOLERANCE = .01
LEGACY_ANGLE_TOLERANCE = .00057
DIMENSION_TOLERANCE = .001
MEASUREMENT_DIGITS = 4


def ordinary_angle(angle):
    return ANGLE_TOLERANCE < angle < 180 - ANGLE_TOLERANCE


def deduction_upper_limit(radius, thickness, angle):
    if not (ordinary_angle(angle) and radius >= 0 and thickness > 0):
        return None
    setback = (radius+thickness) * (1 if angle == RIGHT_ANGLE else math.tan(math.radians(angle/2)))
    return 2 * setback


def deduction_allowance(radius, thickness, angle, deduction):
    limit = deduction_upper_limit(radius, thickness, angle)
    return limit - deduction if limit is not None and 0 < deduction < limit else None


def ansi_k_deduction(radius, thickness, angle, k):
    limit = deduction_upper_limit(radius, thickness, angle)
    if limit is None:
        return None
    allowance = math.radians(angle) * (radius + k * thickness)
    return limit - allowance


def deduction_range_error(radius, thickness, angle, deduction):
    condition = f'{angle:g}° · 板厚 {thickness:g} mm · 内 R{radius:g}'
    limit = deduction_upper_limit(radius, thickness, angle)
    if limit is None:
        return f'{condition}。请核对折弯角度、板厚和内半径。'
    return f'{condition}。每道扣除须大于 0 且小于 {limit:.8g} mm，当前填了 {deduction} mm。'


def bend_condition(radius, thickness, angle):
    """Use the precision at which both workers report measured conditions."""
    return tuple(round(value, MEASUREMENT_DIGITS) for value in (radius, thickness, angle))


def matching_bend_rule(rules, radius, thickness, angle, *, dimension_tolerance=DIMENSION_TOLERANCE,
                       legacy_angle_tolerance=LEGACY_ANGLE_TOLERANCE):
    """Prefer the measured condition, using the caller's priority for identical rows."""
    measured = bend_condition(radius, thickness, angle)
    nearby = {}
    for rule in rules:
        r, t, a = rule['radius'], rule.get('thickness', thickness), rule.get('angle', RIGHT_ANGLE)
        angle_tolerance = ANGLE_TOLERANCE if 'angle' in rule else legacy_angle_tolerance
        if not (r is not None and abs(r-radius) < dimension_tolerance and abs(t-thickness) < dimension_tolerance
                and abs(a-angle) <= angle_tolerance):
            continue
        condition = bend_condition(r, t, a)
        if condition == measured:
            return rule
        nearby.setdefault(condition, rule)
    return next(iter(nearby.values())) if len(nearby) == 1 else None
