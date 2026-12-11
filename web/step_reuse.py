"""Prove a proper rigid fit before reusing an ordinary fold development."""
import math
from dataclasses import dataclass

import numpy as np
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line


# Numeric comparisons absorb STEP round-trip error, rather than shop tolerances.
POINT_EPS_MM = 1e-7
AXIS_EPS = 1e-9


@dataclass
class RigidFit:
    rotation: np.ndarray
    translation: np.ndarray
    basis: str

    def point(self, point):
        return self.rotation @ point + self.translation


def face_layout(faces):
    """A cheap candidate index. A shared key is only a reason to compare."""
    return tuple(('n' in face, 'axis' in face, tuple(len(wire) for wire in face['wires']))
                 for face in faces)


def _near_point(a, b):
    return np.linalg.norm(a - b) <= POINT_EPS_MM


def _supporting_edge(left, right):
    for old, new in zip(left, right, strict=True):
        if 'n' not in old or 'n' not in new:
            continue
        for a, b in zip(old['wires'][0], new['wires'][0], strict=True):
            if a.GetType() != GeomAbs_Line or b.GetType() != GeomAbs_Line:
                continue
            start, end = _curve_points(a, (0, 1))
            next_start, next_end = _curve_points(b, (0, 1))
            span, next_span = end - start, next_end - next_start
            length, next_length = np.linalg.norm(span), np.linalg.norm(next_span)
            if length > 1 and abs(length - next_length) <= POINT_EPS_MM:
                return old['n'], new['n'], start, next_start, next_end, span / length, next_span / next_length
    return None


def _curve_points(curve, fractions):
    start, end = curve.FirstParameter(), curve.LastParameter()
    return [np.array(curve.Value(start + fraction * (end - start)).Coord()) for fraction in fractions]


def _curve_matches(a, b, fit):
    kind = a.GetType()
    if b.GetType() != kind:
        return False
    if kind == GeomAbs_Line:
        positions = (0, 1)
    elif kind == GeomAbs_Circle:
        ac, bc = a.Circle(), b.Circle()
        if (abs(ac.Radius() - bc.Radius()) > POINT_EPS_MM or
                not _near_point(fit.point(ac.Location().Coord()), np.array(bc.Location().Coord()))):
            return False
        arc_span = abs(a.LastParameter() - a.FirstParameter())
        other_span = abs(b.LastParameter() - b.FirstParameter())
        if abs(arc_span - other_span) > AXIS_EPS:
            return False
        # Quarter points distinguish the supporting circle and signed arc span,
        # even when a complete circle has coincident start and end vertices.
        positions = (0, .25, .5, .75, 1)
    else:
        return False
    source = [fit.point(point) for point in _curve_points(a, positions)]
    target = _curve_points(b, positions)
    return any(all(_near_point(x, y) for x, y in zip(source, order)) for order in (target, target[::-1]))


def _face_matches(old, new, fit):
    if not _near_point(fit.point(old['center']), new['center']):
        return False
    offset = fit.point(old['origin']) - new['origin']
    if 'n' in old:
        if (np.linalg.norm(fit.rotation @ old['n'] - new['n']) > AXIS_EPS or
                abs(offset @ new['n']) > POINT_EPS_MM):
            return False
    elif (np.linalg.norm(np.cross(fit.rotation @ old['axis'], new['axis'])) > AXIS_EPS or
          np.linalg.norm(np.cross(offset, new['axis'])) > POINT_EPS_MM or
          abs(old['r'] - new['r']) > POINT_EPS_MM or abs(old['angle'] - new['angle']) > AXIS_EPS):
        return False
    return all(_curve_matches(a, b, fit) for old_wire, new_wire in zip(old['wires'], new['wires'], strict=True)
               for a, b in zip(old_wire, new_wire, strict=True))


def proper_fit(source_shape, target_shape, source_faces, target_faces):
    """Return a transform for shared topology or fully matched analytic faces."""
    if source_shape.Orientation() != target_shape.Orientation():
        return None
    if source_shape.IsPartner(target_shape):
        transform = (target_shape.Location().Transformation()
                     .Multiplied(source_shape.Location().Transformation().Inverted()))
        if not transform.IsNegative() and math.isclose(transform.ScaleFactor(), 1, abs_tol=AXIS_EPS):
            rotation = np.array([[transform.Value(row, col) for col in range(1, 4)] for row in range(1, 4)])
            return RigidFit(rotation, np.array(transform.TranslationPart().Coord()), 'shared-topology')
        return None

    if (face_layout(source_faces) != face_layout(target_faces) or
            any('n' not in face and 'axis' not in face for face in source_faces)):
        return None
    edge = _supporting_edge(source_faces, target_faces)
    if edge is None:
        return None
    n, m, start, a, b, forward, direction = edge
    old_frame = np.column_stack((forward, np.cross(n, forward), n))
    for next_start, tangent in ((a, direction), (b, -direction)):
        new_frame = np.column_stack((tangent, np.cross(m, tangent), m))
        rotation = new_frame @ old_frame.T
        if not np.allclose(rotation.T @ rotation, np.eye(3), rtol=0, atol=AXIS_EPS):
            continue
        if np.linalg.det(rotation) <= 0:
            continue
        fit = RigidFit(rotation, next_start - rotation @ start, 'analytic-boundaries')
        if all(_face_matches(old, new, fit) for old, new in zip(source_faces, target_faces, strict=True)):
            return fit
    return None
