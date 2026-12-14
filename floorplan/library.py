"""The plans folder as a library: every file the program or Claude made, grouped by plan, with a summary and a
picture for each, so the app can show a page per file and Claude can go through the same files."""

from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import functools
import re
from collections import Counter
from pathlib import Path

from .paths import studio_dir, workdir

KINDS = {".json": "plan", ".dxf": "drawing", ".dwg": "drawing", ".png": "picture", ".jpg": "picture",
         ".jpeg": "picture", ".html": "3D viewer", ".glb": "3D model", ".ifc": "BIM model", ".pdf": "document",
         ".yaml": "rules", ".yml": "rules"}
LABEL = {"plan": "Plan", "drawing": "CAD drawing", "picture": "Picture", "3D viewer": "3D viewer (open in a browser)",
         "3D model": "3D model (glTF, for Blender, phones, web)", "BIM model": "BIM model (IFC, for Revit, ArchiCAD)",
         "document": "Document", "rules": "Rules file", "file": "File"}
SKIP_DIRS = {"Studio", ".cache", "__pycache__"}


def root() -> Path:
    return workdir()


def resolve(rel: str) -> Path:
    """A file in the plans folder, from its path relative to the folder (or an absolute path inside it)."""
    base = root().resolve()
    p = Path(rel)
    p = (p if p.is_absolute() else base / p).resolve()
    if not p.exists() and "/" not in rel and "\\" not in rel:  # just a file name: find it anywhere in the folder
        hits = [base / f["path"] for g in list_files() for f in g["files"] if f["name"].lower() == rel.lower()]
        if len(hits) == 1:
            p = hits[0].resolve()
    if base != p and base not in p.parents:
        raise ValueError("that file is not in the plans folder")
    if not p.is_file():
        raise FileNotFoundError(f"no file {rel!r} in the plans folder; list_files shows what is there")
    return p


def rel(p: Path) -> str:
    return p.resolve().relative_to(root().resolve()).as_posix()


def kind_of(p: Path) -> str:
    return KINDS.get(p.suffix.lower(), "file")


def _plan_name(p: Path) -> str | None:
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return d.get("name") if isinstance(d, dict) and isinstance(d.get("rooms"), list) else None


MAX_DEPTH, MAX_FILES = 4, 3000  # the folder may be a big one (all of Documents): look only this far


def _walk(base: Path):
    count = 0
    stack = [(base, 0)]
    while stack:
        d, depth = stack.pop()
        try:
            entries = sorted(d.iterdir())
        except OSError:
            continue
        for p in entries:
            if p.name.startswith(".") or p.is_symlink() or p.name == "project.json":  # a project's settings, not a file of it
                continue
            if p.is_dir():
                if depth + 1 < MAX_DEPTH and p.name not in SKIP_DIRS and p.name != "node_modules":
                    stack.append((p, depth + 1))
            elif p.is_file():
                yield p
                count += 1
                if count >= MAX_FILES:
                    return


def list_files() -> list[dict]:
    """Files grouped by the plan they belong to (by file name: house.json, house.dxf, house-3d.html ...),
    newest group first. Settings (the Studio folder) are left out."""
    base = root()
    if not base.exists():
        return []
    files = []
    for p in _walk(base):
        st = p.stat()
        files.append({"path": rel(p), "name": p.name, "kind": kind_of(p), "size": st.st_size,
                      "modified": dt.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"), "_t": st.st_mtime})
    plans = {f["path"][:-5]: _plan_name(base / f["path"]) for f in files if f["kind"] == "plan"}
    plans = {k: v for k, v in plans.items() if v}
    groups: dict[str, dict] = {}
    for f in files:
        stem = f["path"].rsplit(".", 1)[0]
        key = max((k for k in plans if stem == k or stem.startswith(k + "-") or stem.startswith(k + "_")), key=len, default=None)
        if key is None:
            f2 = f["kind"] == "plan" and _plan_name(base / f["path"])
            key = stem if f2 else re.sub(r"[-_](3d|drawing|dollhouse|top|front|back|left|right|plan).*$", "", stem)
            if not f2:  # exports are named after the plan's name: furn/my-house.glb from furn.json
                key = _by_name(key, plans) or key
                if key not in plans and key.rpartition("/")[0] in plans:  # furn/plan-2d.png goes with furn.json
                    key = key.rpartition("/")[0]
        g = groups.setdefault(key, {"group": key, "plan": plans.get(key), "files": [], "_t": 0})
        g["files"].append(f)
        g["_t"] = max(g["_t"], f["_t"])
    out = sorted(groups.values(), key=lambda g: -g["_t"])
    order = list(KINDS.values())
    for g in out:
        g["files"].sort(key=lambda f: (order.index(f["kind"]) if f["kind"] in order else 99, f["name"]))
        for f in g["files"]:
            f.pop("_t", None)
        g.pop("_t", None)
    return out


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _by_name(stem: str, plans: dict[str, str]) -> str | None:
    """The plan whose name a file is named after; with several, the one named like the file's folder."""
    folder, _, base = stem.rpartition("/")
    hits = [k for k, name in plans.items() if _slug(name) == base]
    if not hits:
        return None
    return next((k for k in hits if k == folder), None) or next((k for k in hits if k.rpartition("/")[0] == folder), None) or hits[0]


def sibling_plan(p: Path) -> Path | None:
    """The plan file a drawing, picture or 3D file was made from."""
    if kind_of(p) == "plan":
        return p if _plan_name(p) else None
    stem = rel(p).rsplit(".", 1)[0]
    for g in list_files():
        if any(f["path"] == rel(p) for f in g["files"]) and g["plan"]:
            return root() / (g["group"] + ".json")
    cand = root() / (re.sub(r"[-_](3d|drawing).*$", "", stem) + ".json")
    return cand if cand.exists() and _plan_name(cand) else None


# ---- what each file holds --------------------------------------------------------------------------

def describe(p: Path) -> dict:
    k = kind_of(p)
    out = {"file": rel(p), "kind": k, "what": LABEL.get(k, "File"), "size_kb": round(p.stat().st_size / 1024, 1)}
    try:
        out.update(_DESCRIBE.get(k, lambda _p: {})(p))
    except Exception as e:  # noqa: BLE001  (a page for a broken file still shows what it can)
        out["problem"] = f"could not read it: {e}"
    plan = sibling_plan(p) if k != "plan" else None
    if plan is not None:
        out["made_from_plan"] = rel(plan)
    return out


def _plan(p: Path) -> dict:
    from .model import Plan, clear_area_m2, storey_count, storey_name
    from .rules import load_rules
    from .validate import summarize, validate

    plan, rules = Plan.load(p), load_rules()
    s = summarize(validate(plan, rules))
    return {
        "name": plan.name,
        "storeys": [storey_name(plan, i) for i in range(storey_count(plan))],
        "rooms": [{"name": r.name, "type": r.type, "storey": r.storey, "clear_area_m2": round(clear_area_m2(plan, r, rules), 1)}
                  for r in plan.rooms],
        "carpet_area_m2": round(sum(clear_area_m2(plan, r, rules) for r in plan.rooms), 1),
        "doors": len([d for d in plan.doors if d.kind == "door"]), "openings": len([d for d in plan.doors if d.kind != "door"]),
        "windows": len(plan.windows), "stairs": len(plan.stairs),
        "furniture": dict(Counter(f.kind for f in plan.furniture)),
        "errors": [f"[{e['rule']}] {e['where']}: {e['message']}" for e in s["errors"]],
        "warnings": [f"[{w['rule']}] {w['where']}: {w['message']}" for w in s["warnings"]],
    }


def _drawing(p: Path) -> dict:
    if p.suffix.lower() == ".dwg":
        return {"note": "DWG files can't be read directly; save it as DXF to see it here"}
    import ezdxf
    from ezdxf import bbox

    doc = ezdxf.readfile(str(p))
    msp = doc.modelspace()
    layers: Counter = Counter()

    def count(entities, depth=0):  # what is inside blocks counts too (our own drawings keep a storey per block)
        for e in entities:
            if e.dxftype() == "INSERT" and depth < 4 and e.dxf.name in doc.blocks:
                count(doc.blocks[e.dxf.name], depth + 1)
            else:
                layers[e.dxf.get("layer", "0")] += 1

    count(msp)
    ext = bbox.extents(msp, fast=True)
    units = {0: "not set", 1: "inches", 2: "feet", 4: "mm", 5: "cm", 6: "m"}.get(doc.header.get("$INSUNITS", 0), "other")
    solids = sum(1 for e in msp.query(" ".join(SOLID_TYPES)) if e.dxftype() != "POLYLINE" or e.is_poly_face_mesh)
    return {"units": units, "entities": sum(layers.values()), "layers": dict(layers.most_common(25)),
            "extents": [round(ext.size.x, 1), round(ext.size.y, 1)] if ext.has_data else None,
            "three_d": solids > 0, "solids": solids}


# ---- 3D DXF files (a MESH per part, as export_3d and "Download 3D as CAD" write them) ----------------------
SOLID_TYPES = ("MESH", "3DFACE", "POLYLINE")  # POLYLINE only counts when it is a polyface mesh


@functools.lru_cache(maxsize=256)
def _is_3d_dxf(path: str, mtime_ns: int) -> bool:  # mtime in the key: a file saved again is looked at again
    return bool(_drawing(Path(path)).get("three_d"))


def dxf_model(p: Path):
    """The 3D parts of a DXF as a Model3D, so it can be pictured in 3D. Drawn flat from above, a mesh is only a
    tangle of triangle edges, which is why a 3D DXF looked broken in the app."""
    import ezdxf
    import numpy as np
    import trimesh
    from ezdxf import colors

    from .model3d import Model3D, Part

    doc = ezdxf.readfile(str(p))
    scale = {1: 25.4, 2: 304.8, 5: 10.0, 6: 1000.0}.get(doc.header.get("$INSUNITS", 4), 1.0)  # to mm

    def rgba(e) -> tuple[int, int, int, int]:
        if e.dxf.hasattr("true_color"):
            c = colors.int2rgb(e.dxf.true_color)
        else:
            layer = doc.layers.get(e.dxf.layer) if e.dxf.layer in doc.layers else None
            c = layer.rgb if layer is not None and layer.rgb else colors.aci2rgb(max(1, min(255, layer.color if layer else 7)))
            if c == (255, 255, 255):
                c = (200, 200, 200)
        a = 255
        try:
            if e.transparency:
                a = int(round(255 * (1 - e.transparency)))
        except AttributeError:
            pass
        return (int(c[0]), int(c[1]), int(c[2]), a)

    def tris(faces):
        for f in faces:
            for i in range(1, len(f) - 1):  # a fan: quads and n-gons become triangles
                yield (f[0], f[i], f[i + 1])

    parts = []
    for e in doc.modelspace():
        kind = e.dxftype()
        if kind == "MESH":
            v, f = np.array(e.vertices, float), list(tris(e.faces))
        elif kind == "3DFACE":
            pts = [tuple(e.dxf.get(f"vtx{i}")) for i in range(4)]
            if pts[3] == pts[2]:
                pts = pts[:3]
            v, f = np.array(pts, float), list(tris([list(range(len(pts)))]))
        elif kind == "POLYLINE" and e.is_poly_face_mesh:
            from ezdxf.render import MeshBuilder

            mb = MeshBuilder.from_polyface(e)
            v, f = np.array(mb.vertices, float), list(tris(mb.faces))
        else:
            continue
        if not len(v) or not f:
            continue
        mesh = trimesh.Trimesh(v * scale, np.array(f), process=False)
        parts.append(Part(name=e.dxf.layer, kind=e.dxf.layer.lower(), mesh=mesh, rgba=rgba(e)))
    if not parts:
        return None
    top = float(max(pp.mesh.bounds[1][2] for pp in parts))
    return Model3D(parts=parts, top=top)


def _ifc(p: Path) -> dict:
    import ifcopenshell

    f = ifcopenshell.open(str(p))
    classes = ["IfcBuildingStorey", "IfcSpace", "IfcWall", "IfcDoor", "IfcWindow", "IfcSlab", "IfcStair", "IfcRailing",
               "IfcFurniture", "IfcSanitaryTerminal", "IfcElectricAppliance"]
    return {"schema": f.schema, "objects": {c: len(f.by_type(c)) for c in classes if f.by_type(c)},
            "storeys": [s.Name for s in f.by_type("IfcBuildingStorey")], "spaces": [s.Name for s in f.by_type("IfcSpace")][:40]}


def _glb(p: Path) -> dict:
    import trimesh

    scene = trimesh.load(str(p), force="scene")
    size = scene.extents if scene.geometry else None
    kinds = Counter(name.split(":")[-1].strip().split(" ")[0] for name in scene.geometry)
    return {"parts": len(scene.geometry), "triangles": int(sum(len(g.faces) for g in scene.geometry.values())),
            "size": [round(float(v), 2) for v in size] if size is not None else None, "part_names": dict(kinds.most_common(12))}


def _picture(p: Path) -> dict:
    from PIL import Image

    with Image.open(p) as im:
        return {"pixels": list(im.size)}


def _viewer(p: Path) -> dict:
    head = p.read_text(encoding="utf-8", errors="replace")[:4000]
    m = re.search(r"<title>(.*?)</title>", head, re.S)
    return {"title": html.unescape(m.group(1).strip()) if m else p.stem}


def _rules(p: Path) -> dict:
    import yaml

    d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return {"sections": list(d) if isinstance(d, dict) else []}


_DESCRIBE = {"plan": _plan, "drawing": _drawing, "BIM model": _ifc, "3D model": _glb, "picture": _picture,
             "3D viewer": _viewer, "rules": _rules}


# ---- a picture of each file ----------------------------------------------------------------------

def _cache(p: Path, tag: str, ext: str = ".png") -> Path:
    st = p.stat()
    h = hashlib.sha1(f"{p}|{st.st_mtime_ns}|{st.st_size}|{tag}".encode()).hexdigest()[:16]
    d = studio_dir() / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{h}{ext}"


def picture(p: Path, view: str = "dollhouse", three_d: bool = False, vector: bool = False) -> Path | None:
    """A PNG that shows the file: the plan drawn (or in 3D), a CAD drawing rendered, a 3D file's plan in 3D,
    a picture itself. vector=True draws a 2D drawing or plan as SVG instead, sharp at any size (the app's pages;
    Claude's view_file needs a PNG)."""
    k = kind_of(p)
    if k == "picture":
        return p
    if k == "drawing" and p.suffix.lower() == ".dxf":
        from .render3d import VIEWS

        if view in VIEWS and _is_3d_dxf(str(p), p.stat().st_mtime_ns):  # a 3D DXF: drawn in 3D, like the plan's own 3D pictures
            out = _cache(p, f"dxf3d-{view}")
            if not out.exists():
                from .render3d import render_png as render3d

                model = dxf_model(p)
                if model is None:
                    return None
                render3d(model, out, view=view, title=p.stem, labels=False)
            return out
        style = "bw" if view == "bw" else "color"  # the file's own colours, or black lines on white
        out = _cache(p, f"dxf2-{style}", ".svg" if vector else ".png")  # dxf2: cropped tight
        if not out.exists():
            from .importer import drawing_picture

            drawing_picture(p, out, style=style)
        return out
    plan_file = p if k == "plan" else sibling_plan(p) if k in ("3D viewer", "3D model", "BIM model") else None
    if plan_file is None or not _plan_name(plan_file):
        return None
    from .model import Plan
    from .rules import load_rules

    plan, rules = Plan.load(plan_file), load_rules()
    if k == "plan" and not three_d:
        out = _cache(plan_file, f"2d-{rules.get('units', 'm')}", ".svg" if vector else ".png")  # labels follow the units
        if not out.exists():
            from .export import render_png

            render_png(plan, rules, out)
        return out
    out = _cache(plan_file, f"3d-{view}")
    if not out.exists():
        from .model3d import build_model3d
        from .render3d import render_png as render3d

        m = build_model3d(plan, rules, cut_height=1400 if view == "dollhouse" else None)
        render3d(m, out, view=view, title=plan.name)
    return out
