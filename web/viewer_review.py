"""Read-only geometry witnesses and archived work-order previews."""
from datetime import datetime
import json
import re

import numpy as np
from OCP.GCPnts import GCPnts_QuasiUniformDeflection
from OCP.GeomAbs import GeomAbs_Line


def features(part, faces, frames, bend_faces, *, local_edges=False):
    """Use the exact development placement used by the cut drawing."""
    lower = np.array(part['drawing_origin'])
    panels, edges = [], []
    for index, (matrix, offset) in ({} if local_edges else frames).items():
        face = faces[index]
        rings = [((ring @ matrix.T + offset - lower).round(4)).tolist() for ring in face['rings']]
        panels.append(dict(face=index + 1, flat=rings))
        # The outer wire is positioned by the same rigid frame as its panel.
        for number, curve in enumerate(face['wires'][0], 1):
            if curve.GetType() == GeomAbs_Line:
                params = (curve.FirstParameter(), curve.LastParameter())
            else:
                points = GCPnts_QuasiUniformDeflection(curve, .025)
                if not points.IsDone():
                    continue
                params = [points.Parameter(i) for i in range(1, points.NbPoints()+1)]
            world = np.array([curve.Value(t).Coord() for t in params])
            if len(world) < 2:
                continue
            flat = world @ matrix.T + offset - lower
            if np.linalg.norm(np.diff(flat, axis=0), axis=1).sum() > .0001:
                edges.append(dict(id=f'F{index + 1}E{number}', world=world.round(4).tolist(),
                                  flat=flat.round(4).tolist()))
    bends = []
    for i, source in enumerate(bend_faces):
        face = faces[source]
        axis = face['axis']
        points = np.concatenate(face['rings']) - face['origin']
        stations = points @ axis
        radial = (points - np.outer(stations, axis)).mean(axis=0)
        row = dict(line=i, face=source + 1)
        radial_length = np.linalg.norm(radial)
        if radial_length > 1e-6:
            center = face['origin'] + face['r']*radial / radial_length
            world = [center + axis*limit for limit in (stations.min(), stations.max())]
            row['world'] = np.array(world).round(4).tolist()
        bends.append(row)
    return dict(faces=panels, edges=edges, bends=bends)


def snapshots(order, current, part_number):
    """Only complete snapshots belonging to this order can appear in the review."""
    rows = []
    for run in order.iterdir():
        if not re.fullmatch(r'[0-9a-f]{32}', run.name) or not run.is_dir() or run.resolve().parent != order:
            continue
        summary = run / 'summary.json'
        settings = run / 'input.json'
        if not summary.is_file():
            summary = run / 'result.json'
        if not summary.is_file() or not settings.is_file():
            continue
        try:
            report = json.loads(summary.read_text(encoding='utf8'))
            if report.get('error'):
                continue
            part = next((row for row in report['parts'] if row['n'] == part_number), None)
            if part is None:
                continue
            recorded = settings.stat().st_mtime
            config = json.loads(settings.read_text(encoding='utf8'))
        except (OSError, ValueError, KeyError):
            continue
        rows.append((recorded, dict(run=run.name, current=run.name == current, size=part.get('size'),
                                   timestamp=datetime.fromtimestamp(recorded).isoformat(timespec='seconds'),
                                   material=part.get('material'), thickness=part.get('thickness'),
                                   bend_count=part.get('bend_count', len(part.get('bends') or [])), state=part.get('state'),
                                   revision=config.get('revision'), reason=part.get('reason'))))
    return [row for _, row in sorted(rows, key=lambda item: (item[1]['current'], item[0]), reverse=True)]


def drawing(order, snapshot, part_number):
    run = order / snapshot['run']
    detail = run / f'{part_number}-detail.json'
    if detail.is_file():
        part = json.loads(detail.read_text(encoding='utf8'))
    else:
        result = json.loads((run / 'result.json').read_text(encoding='utf8'))
        part = next(row for row in result['parts'] if row['n'] == part_number)
    return {**snapshot, 'preview': part.get('preview', []), 'bends': part.get('bends', []),
            'hole_features': part.get('hole_features', [])}
