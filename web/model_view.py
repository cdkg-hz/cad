"""Tessellate original STEP solids for part or face selection."""
import json
import math
import sys
from pathlib import Path

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.GeomAbs import GeomAbs_Plane
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS
from step_units import SYSTEM_LENGTH_MM


def tessellation(solid, occurrence=None, coarse=False):
    deflection = .3 if occurrence is None else .8
    if coarse:
        deflection = 1.2
    BRepMesh_IncrementalMesh(solid,deflection,False,.85 if coarse else .22,False)
    faces = TopExp_Explorer(solid, TopAbs_FACE)
    items, planes = [], []
    i = 0
    while faces.More():
        i += 1
        face = TopoDS.Face_s(faces.Current())
        faces.Next()
        loc=TopLoc_Location()
        tri=BRep_Tool.Triangulation_s(face,loc)
        if tri is None:
            continue
        count=tri.NbTriangles()
        if not count:
            continue
        if occurrence is None and BRepAdaptor_Surface(face).GetType()==GeomAbs_Plane:
            planes.append(i)
        items.append((i if occurrence is None else occurrence,tri,loc.Transformation()))
    return items, planes


def mesh(source, n):
    reader = STEPControl_Reader()
    if reader.ReadFile(str(source))!=IFSelect_RetDone:
        raise ValueError('无法读取源文件。')
    reader.SetSystemLengthUnit(SYSTEM_LENGTH_MM)
    if not reader.TransferRoots():
        raise ValueError('无法读取源文件。')
    iterator = TopExp_Explorer(reader.OneShape(),TopAbs_SOLID)
    targets = []
    number = 1
    while iterator.More():
        if not n or number == n:
            targets.append((number, TopoDS.Solid_s(iterator.Current())))
            if n:
                break
        iterator.Next()
        number += 1
    items, planes = [], []
    coarse = not n and len(targets) >= 100
    for number,solid in targets:
        rows, planes = tessellation(solid, None if n else number, coarse)
        items.extend(rows)
    total = sum(tri.NbTriangles() for _,tri,_ in items)
    triangles, vertices, lookup = [], [], {}
    # In an assembly, omitting triangles opens up panels and lets clicks pass through.
    # Reduce curve resolution during tessellation so planar faces keep full coverage.
    stride=max(1,math.ceil(total/48000)) if n else 1
    for i,tri,transform in items:
        for ti in range(1,tri.NbTriangles()+1,stride):
            ids=[]
            for idx in tri.Triangle(ti).Get():
                p=tri.Node(idx).Transformed(transform)
                xyz=tuple(round(c,4) for c in p.Coord())
                if xyz not in lookup:
                    lookup[xyz]=len(vertices)
                    vertices.append(xyz)
                ids.append(lookup[xyz])
            if len(set(ids))==3:
                triangles.append([*ids,i])
    if not triangles:
        raise ValueError('实体没有可显示的面。')
    return dict(vertices=vertices,triangles=triangles,planes=planes,simplified=coarse or stride>1)


if __name__=='__main__':
    data=mesh(Path(sys.argv[1]),int(sys.argv[2]))
    Path(sys.argv[3]).write_text(json.dumps(data,separators=(',',':')),encoding='utf8')
