"""Named STEP occurrences and orthographic wireframe projections.

Projected views are of the *formed* STEP geometry, never flat patterns.
"""
import math
import gzip
import json
import re
import hashlib
import io

from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.GeomAbs import GeomAbs_Line
from OCP.GCPnts import GCPnts_QuasiUniformDeflection
from OCP.Bnd import Bnd_Box
from OCP.BRepBndLib import BRepBndLib
from OCP.GProp import GProp_GProps
from OCP.BRepGProp import BRepGProp
from OCP.BRepTools import BRepTools
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPCAFControl import STEPCAFControl_Reader
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name, TDataStd_TreeNode
from OCP.TDF import TDF_Label, TDF_LabelSequence
from OCP.TDocStd import TDocStd_Document
from OCP.TopAbs import TopAbs_EDGE, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS
from OCP.TopLoc import TopLoc_Location
from OCP.TopTools import TopTools_FormatVersion
from OCP.XCAFDoc import XCAFDoc, XCAFDoc_DocumentTool, XCAFDoc_ShapeTool

from step_units import SYSTEM_LENGTH_MM


def _solids(shape):
    it = TopExp_Explorer(shape, TopAbs_SOLID)
    while it.More():
        yield TopoDS.Solid_s(it.Current())
        it.Next()


def _signature(shape):
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box)
    return (props.Mass(), *props.CentreOfMass().Coord(), *box.Get())


def _near(a, b):
    return all(abs(x-y) <= max(.002, abs(x)*1e-6, abs(y)*1e-6) for x,y in zip(a,b))


def _topology_digest(shape):
    """Fingerprint the placed B-rep without transient mesh or normal data."""
    stream = io.BytesIO()
    BRepTools.Write_s(shape, stream, False, False, TopTools_FormatVersion.TopTools_FormatVersion_VERSION_3)
    return hashlib.sha256(stream.getbuffer()).digest()


def _label_name(label):
    attr = TDataStd_Name()
    if label.FindAttribute(TDataStd_Name.GetID_s(), attr):
        return str(attr.Get().ToExtString()).strip()
    return ''


def _label_entry(label):
    stream = io.BytesIO()
    label.EntryDump(stream)
    return stream.getvalue().decode('ascii','replace').strip()


def _material_name(label):
    guid = XCAFDoc.MaterialRefGUID_s()
    if not label.IsAttribute(guid):
        return ''
    link = TDataStd_TreeNode()
    if label.FindAttribute(guid, link) and link.HasFather():
        return _label_name(link.Father().Label())
    return ''


def _placement(location):
    transform = location.Transformation()
    matrix = [[round(transform.Value(row, col), 12) for col in range(1, 5)] for row in range(1, 4)]
    return dict(matrix=matrix, translation_mm=[row[3] for row in matrix])


def named_occurrences(source, solids, include_references=False, *, intake=False, include_inventory=False):
    """Map XCAF assembly instances to existing STEPControl solid order by geometry.

    The old enumerated numbering is retained even if the XCAF tree has a
    different traversal order. A collision in volume, centre and bounds requires
    a unique placed B-rep match. The optional inventory tracks
    leaf definitions and placements independently of those solid numbers.
    """
    reader = STEPCAFControl_Reader()
    reader.SetNameMode(True)
    if intake:
        reader.SetMatMode(True)
    if reader.ReadFile(str(source)) != IFSelect_RetDone:
        raise ValueError('无法读取 STEP 装配名称。')
    reader.ChangeReader().SetSystemLengthUnit(SYSTEM_LENGTH_MM)
    doc = TDocStd_Document(TCollection_ExtendedString('BinXCAF'))
    if not reader.Transfer(doc):
        raise ValueError('无法读取 STEP 装配结构。')
    tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    roots = TDF_LabelSequence()
    tool.GetFreeShapes(roots)
    occurrences = []
    references = {}
    definitions = {}
    leaves = {}

    def walk(label, path, parent_location, nodes=()):
        referred = TDF_Label()
        definition = referred if XCAFDoc_ShapeTool.GetReferredShape_s(label, referred) else label
        occurrence_name = _label_name(label)
        definition_name = _label_name(definition)
        generic = not occurrence_name or re.fullmatch(r'(?:NAUO|PRODUCT|SHAPE|INSTANCE)[ _-]*\d+',occurrence_name,re.I)
        name = definition_name if generic and definition_name else occurrence_name or definition_name or f'实例{len(occurrences)+1}'
        here = path + [name]
        entry = _label_entry(label)
        key = _label_entry(definition)
        parent_key = nodes[-1]['unit'] if nodes else None
        unit = parent_key + '/' + entry if parent_key else entry
        nodes = (*nodes, dict(unit=unit, definition=key, name=name, definition_name=definition_name))
        components = TDF_LabelSequence()
        location = parent_location.Multiplied(XCAFDoc_ShapeTool.GetLocation_s(label))
        if XCAFDoc_ShapeTool.GetComponents_s(definition, components):
            for k in range(1, components.Length()+1):
                walk(components.Value(k), here, location, nodes)
            return
        shape = XCAFDoc_ShapeTool.GetShape_s(label)
        if shape.IsNull():
            shape_type, leaf_solids = 'untransferred', []
        else:
            shape = shape.Moved(parent_location)
            shape_type = shape.ShapeType().name.removeprefix('TopAbs_').lower()
            leaf_solids = list(_solids(shape))
        placement = _placement(location)
        identity = dict(assembly_nodes=nodes, definition_id=key, definition_name=definition_name,
                        occurrence_key=unit, solid_count=len(leaf_solids), placement=placement)
        leaf = dict(identity, part_name=name, occurrence_name=occurrence_name,
                    assembly_path=here, shape_type=shape_type, part_numbers=[])
        leaves[unit] = leaf
        definition_row = definitions.setdefault(key, dict(definition_id=key, definition_name=definition_name,
                                                          shape_type=shape_type, solid_count=len(leaf_solids),
                                                          occurrence_keys=[]))
        definition_row['occurrence_keys'].append(unit)
        if not leaf_solids:
            stable_id = 'R'+hashlib.sha256(key.encode('utf8')).hexdigest()[:12]
            record = references.setdefault(stable_id,dict(id=stable_id,name=name,
                                                          definition_label=key,
                                                          path=here,paths=[],quantity=0,occurrence_keys=[]))
            record['quantity'] += 1
            record['paths'].append(here)
            record['occurrence_keys'].append(unit)
            definition_row['reference_id'] = leaf['reference_id'] = stable_id
        if intake and leaf_solids:
            identity['source_materials'] = list(dict.fromkeys(x for x in (
                _material_name(label), _material_name(definition)) if x))
        for j, solid in enumerate(leaf_solids, 1):
            occurrences.append(dict(part_name=name, occurrence_name=occurrence_name,
                                    assembly_path=here,
                                    instance=len(occurrences)+1, sub_solid=j,
                                    signature=_signature(solid), shape=solid, **identity))

    for k in range(1, roots.Length()+1):
        walk(roots.Value(k), [], TopLoc_Location())
    free = set(range(len(occurrences)))
    topology = {}
    mapped = []
    for n, solid in enumerate(solids, 1):
        sig = _signature(solid)
        candidates = [j for j, candidate in enumerate(occurrences) if _near(sig, candidate['signature'])]
        if len(candidates) > 1:
            digest = _topology_digest(solid)
            for j in candidates:
                if j not in topology:
                    topology[j] = _topology_digest(occurrences[j]['shape'])
            exact = [j for j in candidates if topology[j] == digest]
            if len(exact) != 1:
                raise ValueError(f'零件 {n} 对应多个候选 STEP 装配实例，无法唯一确认位置。')
            candidates = exact
        if not candidates or candidates[0] not in free:
            # A failed mapping must be visible; guessed assembly names are unsafe.
            raise ValueError(f'零件 {n} 无法对应到 STEP 装配实例。')
        index = candidates[0]
        free.remove(index)
        occurrence = occurrences[index]
        leaves[occurrence['occurrence_key']]['part_numbers'].append(n)
        mapped.append({k:v for k,v in occurrence.items() if k not in ('signature', 'shape')})
    if include_inventory:
        inventory = dict(definitions=list(definitions.values()), occurrences=list(leaves.values()),
                         identity_basis='xcaf-label-path', placement_coordinates='world-mm',
                         leaf_definition_count=len(definitions), leaf_occurrence_count=len(leaves),
                         solid_definition_count=sum(bool(row['solid_count']) for row in definitions.values()),
                         solid_occurrence_count=sum(bool(row['solid_count']) for row in leaves.values()),
                         unmapped_solid_count=len(free))
        return mapped, list(references.values()), inventory
    return (mapped,list(references.values())) if include_references else mapped


_AXES = {'top':(0,1), 'front':(0,2), 'right':(1,2)}


def projected_views(shapes):
    """Return bounded previews of actual orthographic STEP edge projections."""
    shapes = list(shapes)
    edges = []
    ordinal, stride, simplified = 0, 1, False
    bounds = Bnd_Box()
    for shape in shapes:
        BRepBndLib.Add_s(shape,bounds)
        it = TopExp_Explorer(shape, TopAbs_EDGE)
        while it.More():
            ordinal += 1
            if ordinal % stride:
                it.Next()
                continue
            edge = TopoDS.Edge_s(it.Current())
            curve = BRepAdaptor_Curve(edge)
            a, b = curve.FirstParameter(), curve.LastParameter()
            if math.isfinite(a) and math.isfinite(b):
                # At most ~0.25 mm chord spacing along typical sheet edges.
                count = 1 if curve.GetType() == GeomAbs_Line else min(32,max(12,math.ceil(abs(b-a)*8)))
                points = [curve.Value(a+(b-a)*i/count).Coord() for i in range(count+1)]
                edges.append((ordinal,points))
                if len(edges)>1200:
                    stride *= 2
                    edges = [(i,p) for i,p in edges if i % stride == 0]
                    simplified = True
            it.Next()
    xmin,ymin,zmin,xmax,ymax,zmax = bounds.Get()
    limits = [(xmin,xmax),(ymin,ymax),(zmin,zmax)]
    views = []
    for name, (u,v) in _AXES.items():
        segments = []
        for _,edge in edges:
            for a,b in zip(edge, edge[1:]):
                p, q = (a[u],a[v]), (b[u],b[v])
                if math.dist(p,q) > .0001:
                    segments.append([[round(c,3) for c in p], [round(c,3) for c in q]])
        if len(segments)>6000:
            stride2 = math.ceil(len(segments)/6000)
            segments = segments[::stride2]
            simplified = True
        origin = [round(limits[u][0],3),round(limits[v][0],3)]
        size = [round(limits[u][1]-limits[u][0],3),round(limits[v][1]-limits[v][0],3)]
        views.append(dict(name=name, projection='wireframe-preview',
                          simplified=simplified, incomplete=simplified,
                          origin=origin,size=size,segments=segments))
    return views


def write_projection_edges(path, shapes, tolerance=.02):
    """Stream all world-space STEP edges for complete projected drawing export.

    This sidecar is deliberately separate from bounded interactive previews.
    Every nonlinear edge is tessellated to the stated chordal deflection.
    """
    count = 0
    with gzip.open(path,'wt',encoding='utf8',compresslevel=5) as stream:
        stream.write(json.dumps(dict(type='header',units='mm',coordinates='world-step',
                                     tolerance_mm=tolerance),separators=(',',':'))+'\n')
        for n,shape in enumerate(shapes,1):
            it = TopExp_Explorer(shape,TopAbs_EDGE)
            while it.More():
                curve = BRepAdaptor_Curve(TopoDS.Edge_s(it.Current()))
                a,b = curve.FirstParameter(),curve.LastParameter()
                if math.isfinite(a) and math.isfinite(b):
                    if curve.GetType()==GeomAbs_Line:
                        params = [a,b]
                    else:
                        sampler = GCPnts_QuasiUniformDeflection(curve,tolerance)
                        if not sampler.IsDone() or sampler.NbPoints()<2:
                            raise ValueError(f'零件 {n} 投影视图曲线采样失败。')
                        params = [sampler.Parameter(k) for k in range(1,sampler.NbPoints()+1)]
                    points = [[round(c,5) for c in curve.Value(t).Coord()] for t in params]
                    stream.write(json.dumps(dict(n=n,points=points),separators=(',',':'))+'\n')
                    count += 1
                it.Next()
    return count
