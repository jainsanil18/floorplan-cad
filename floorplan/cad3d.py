"""The 3D model as a CAD file: a DXF that AutoCAD, BricsCAD and other 3D CAD programs open as 3D.

Every part of the model (a wall, a slab, a door leaf, a pane of glass, a stair, a piece of furniture) becomes one
MESH entity, in millimetres with z up, the same coordinates as the 2D drawing, so the two line up. Parts sit on a
layer per storey and kind (3D-GROUND-FLOOR-WALL, 3D-FIRST-FLOOR-GLASS, ...) and keep their colour; glass is
see-through. MESH needs DXF R2010 or newer; this writes R2018, which every current CAD program reads.

A GLB the app did not make from a plan converts too: its meshes come back to z-up millimetres, one MESH per part.
"""

from __future__ import annotations

import io
import re
from pathlib import Path

import ezdxf
import numpy as np
from ezdxf import colors

from .model3d import Model3D

_BAD = re.compile(r'[<>/\\":;?*|=`,\s]+')


def _layer_name(*bits: str) -> str:
    """A legal DXF layer name: upper case, no characters AutoCAD refuses."""
    return "-".join(_BAD.sub("-", b).strip("-").upper() for b in bits if b) or "3D"


def _layer(doc, name: str, rgba) -> str:
    if name not in doc.layers:
        layer = doc.layers.add(name)
        layer.rgb = tuple(int(c) for c in rgba[:3])
    return name


def _add_mesh(msp, mesh, layer: str, rgba) -> bool:
    """One MESH entity for a triangle mesh; False when there is nothing to draw."""
    if mesh is None or not len(mesh.faces):
        return False
    m = msp.add_mesh(dxfattribs={"layer": layer, "true_color": colors.rgb2int(tuple(int(c) for c in rgba[:3]))})
    with m.edit_data() as data:
        data.vertices = [tuple(map(float, v)) for v in mesh.vertices]
        data.faces = [tuple(map(int, f)) for f in mesh.faces]
    if len(rgba) > 3 and rgba[3] < 255:  # glass and other see-through parts
        m.transparency = 1 - rgba[3] / 255
    return True


def _new_doc(title: str | None):
    doc = ezdxf.new("R2018", setup=True)
    doc.header["$INSUNITS"] = 4  # millimetres
    doc.header["$MEASUREMENT"] = 1  # metric
    if title:
        doc.header["$PROJECTNAME"] = title[:255]
    return doc


def _finish(doc) -> None:
    from ezdxf import zoom

    try:
        zoom.extents(doc.modelspace())
    except (ValueError, ezdxf.DXFError):  # an empty model has no extents: keep the default view
        pass


def model_doc(model: Model3D, title: str | None = None):
    """A DXF document holding `model`, one MESH per part."""
    doc = _new_doc(title)
    msp = doc.modelspace()
    names = {s["index"]: s.get("name") for s in model.storeys}
    multi = len(names) > 1
    for p in model.parts:
        layer = _layer_name("3D", names.get(p.storey) or f"S{p.storey}" if multi else "", p.kind)
        _add_mesh(msp, p.mesh, _layer(doc, layer, p.rgba), p.rgba)
    _finish(doc)
    return doc


def glb_doc(path: str | Path):
    """A DXF document from a GLB file: y-up metres back to z-up millimetres, one MESH per part."""
    import trimesh

    from .render3d import TO_GLTF

    back = np.linalg.inv(TO_GLTF)
    scene = trimesh.load(str(path), force="scene")
    doc = _new_doc(Path(path).stem)
    msp = doc.modelspace()
    for node in scene.graph.nodes_geometry:
        transform, gname = scene.graph[node]
        geom = scene.geometry[gname]
        if not isinstance(geom, trimesh.Trimesh):
            continue
        mesh = geom.copy()
        mesh.apply_transform(back @ transform)
        rgba = _glb_colour(mesh)
        # our GLBs name each part's material after its kind or material (wall, glass, oak, ...): one layer each
        kind = getattr(getattr(mesh.visual, "material", None), "name", None) or "PART"
        _add_mesh(msp, mesh, _layer(doc, _layer_name("3D", str(kind)), rgba), rgba)
    _finish(doc)
    return doc


def _glb_colour(mesh) -> tuple[int, int, int, int]:
    mat = getattr(mesh.visual, "material", None)
    c = getattr(mat, "baseColorFactor", None)
    if c is None:
        try:
            c = mesh.visual.main_color
        except AttributeError:
            return (200, 200, 200, 255)
    c = np.asarray(c, dtype=float).ravel()
    if c.max() <= 1.0:
        c = c * 255
    c = [int(round(v)) for v in c[:4]] + [255] * (4 - len(c[:4]))
    return tuple(c)


def dxf_bytes(doc) -> bytes:
    s = io.StringIO()
    doc.write(s)
    return s.getvalue().encode("utf-8")


def export_dxf3d(model: Model3D, path: str | Path, title: str | None = None) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    model_doc(model, title).saveas(p)
    return p
