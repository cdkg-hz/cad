"""Geometry measurement shared by the workbench and shop-reference audits."""
import math
from itertools import pairwise
import numpy as np
import shapely
from ezdxf import path
from shapely.geometry import LineString,MultiLineString
from shapely.ops import nearest_points

JOIN_MM = 0.0001
CHORD_MM = 0.002
SAMPLE_PITCH_MM = 0.25
CENTER_SEARCH_MM = 12.0
MATRICES = [
    [[1, 0], [0, 1]], [[0, -1], [1, 0]], [[-1, 0], [0, -1]], [[0, 1], [-1, 0]],
    [[-1, 0], [0, 1]], [[0, -1], [-1, 0]], [[1, 0], [0, -1]], [[0, 1], [1, 0]],
]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def overlaps_straight_segment(line, other, tolerance=JOIN_MM):
    """Detect retracing at DXF precision, including a rounded end on an oblique line."""
    if other.is_empty or line.distance(other)>tolerance:
        return False
    if line.intersection(other).length>tolerance:
        return True
    (x,y),(end_x,end_y)=line.coords
    length=line.length
    if length<=tolerance:
        return False
    ux,uy=(end_x-x)/length,(end_y-y)/length
    for path in shapely.get_parts(other):
        for a,b in pairwise(path.coords):
            ax,ay=a[0]-x,a[1]-y
            bx,by=b[0]-x,b[1]-y
            start,end=ax*ux+ay*uy,bx*ux+by*uy
            left,right=max(0,min(start,end)),min(length,max(start,end))
            if right-left<=tolerance:
                continue
            normal_a,normal_b=ay*ux-ax*uy,by*ux-bx*uy
            slope=(normal_b-normal_a)/(end-start)
            if abs(slope)>.01:
                continue
            if max(abs(normal_a+(p-start)*slope) for p in (left,right))<=tolerance:
                return True
    return False


def points_of(entity, chord_mm=CHORD_MM):
    vertices = list(path.make_path(entity).flattening(chord_mm, segments=8))
    require(len(vertices) >= 2, f"DXF entity {entity.dxf.handle} is degenerate")
    require(all(math.isfinite(value) for vertex in vertices for value in vertex),
            f"DXF entity {entity.dxf.handle} has non-finite coordinates")
    require(max(abs(v.z) for v in vertices) < 1e-5, f"DXF entity {entity.dxf.handle} is off-plane")
    return [(v.x, v.y) for v in vertices]


def join_cut_paths(paths):
    """Join only existing ends, within DXF writer precision."""
    endpoints = []
    polylines = []
    loops = []
    paths_seen = set()
    duplicates = []

    def snap(point):
        known = next((p for p in endpoints if math.dist(point, p) <= JOIN_MM), None)
        if known is not None:
            return known
        endpoints.append(point)
        return point

    for handle, points in paths:
        coords = list(points)
        coords[0], coords[-1] = snap(coords[0]), snap(coords[-1])
        key = tuple(tuple(round(x, 6) for x in pt) for pt in coords)
        key = min(key, key[::-1])
        if key in paths_seen:
            duplicates.append(handle)
        paths_seen.add(key)
        line = LineString(coords)
        if line.is_ring:
            loops.append(line)
        else:
            polylines.append(line)
    if polylines:
        merged = shapely.line_merge(MultiLineString(polylines))
        loops.extend(shapely.get_parts(merged))
    return loops, duplicates


def read_cut_loops(entities):
    return join_cut_paths((entity.dxf.handle, points_of(entity)) for entity in entities)


def sampled_distance(source, target):
    xy = shapely.get_coordinates(shapely.segmentize(source, SAMPLE_PITCH_MM))
    distances = shapely.distance(shapely.points(xy), target)
    index = int(np.argmax(distances))
    point = shapely.Point(xy[index])
    nearest = nearest_points(point, target)[1]
    return {"distance_mm": float(distances[index]), "sample_xy_mm": xy[index].tolist(),
            "nearest_xy_mm": [nearest.x, nearest.y]}


def compare_boundaries(program, manual):
    forward = sampled_distance(program, manual)
    reverse = sampled_distance(manual, program)
    return {"program_to_manual": forward, "manual_to_program": reverse,
            "maximum_mm": max(forward["distance_mm"], reverse["distance_mm"])}


def mutual_pairs(reference_centers, candidate_centers):
    distances = np.linalg.norm(reference_centers[:, None, :] - candidate_centers[None, :, :], axis=2)
    hits = distances.argmin(axis=1)
    reverse = distances.argmin(axis=0)
    return [(j, int(i), float(distances[j, i])) for j, i in enumerate(hits)
            if reverse[i] == j and distances[j, i] <= CENTER_SEARCH_MM]


def align(manual, program):
    reference_centers = np.array([row["center_mm"] for row in manual["inner"]])
    candidate_centers = np.array([row["center_mm"] for row in program["inner"]])
    ref_box_center = np.array(manual["envelope_mm"]) / 2
    auto_box_center = np.array(program["envelope_mm"]) / 2
    results = []
    for elements in MATRICES:
        matrix = np.array(elements)
        transformed = candidate_centers @ matrix.T
        shift = ref_box_center - matrix @ auto_box_center
        starts = mutual_pairs(reference_centers, transformed + shift)
        if starts:
            shift = np.median([reference_centers[j] - transformed[i] for j, i, _ in starts], axis=0)
        matches = mutual_pairs(reference_centers, transformed + shift)
        rms = math.sqrt(sum(distance ** 2 for _, _, distance in matches) / len(matches)) if matches else None
        results.append({"matrix": elements, "translation_mm": shift.tolist(), "matches": matches, "rms_mm": rms})
    best = min(results, key=lambda r: (-len(r["matches"]), round(r["rms_mm"] or 0, 7)))
    equivalent = [r["matrix"] for r in results if len(r["matches"]) == len(best["matches"])
                  and abs((r["rms_mm"] or 0) - (best["rms_mm"] or 0)) < 1e-7]
    return best, equivalent


def mapped(points, registration):
    return np.asarray(points) @ np.asarray(registration["matrix"]).T + np.asarray(registration["translation_mm"])


