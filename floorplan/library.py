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
SKIP_DIRS = {"attachments", "Studio", ".cache", "__pycache__"}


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
                      "modified": _time(st), "_t": st.st_mtime})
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
        _add_labels(g, base)
        g.pop("_t", None)
    return out


# ---- what a file is, in plain words: the app shows this instead of the file's name -------------------------
SIDES = {"south": "South elevation", "north": "North elevation", "east": "East elevation", "west": "West elevation",
         "elevations": "Elevations", "sections": "Sections", "roof": "Roof plan"}


@functools.lru_cache(maxsize=512)
def _has_meshes(path: str, mtime_ns: int) -> bool:
    """Is a DXF a 3D model? Looks for 3D parts in the text of the file: reading it properly takes seconds."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return False
    return re.search(rb"\n\s*0\r?\n(?:MESH|3DFACE)\r?\n", data[max(data.find(b"\nENTITIES"), 0):]) is not None


def _label(p: Path, bases: list[str]) -> str:
    """"2D DXF", "3D picture", "2D DXF · South elevation": the kind of file, and what else its name says once the
    plan's own name (bases) is taken off."""
    kind, ext = kind_of(p), p.suffix.lower()
    stem = p.stem
    rest = next((stem[len(b):] for b in sorted(bases, key=len, reverse=True) if stem.lower().startswith(b.lower())), stem)
    rest = rest.strip("-_ ")
    three_d = re.match(r"3d(?![a-z0-9])[-_ ]*", rest, re.I)
    if three_d:
        rest = rest[three_d.end():]
    colour = re.search(r"(?:^|[-_ ])render$", rest, re.I)
    if colour:
        rest = rest[:colour.start()]
    if kind == "plan":
        what = "2D and 3D plan"
    elif ext == ".dxf":
        what = "3D DXF" if _has_meshes(str(p), p.stat().st_mtime_ns) else "2D DXF"
    elif ext == ".dwg":
        what = "DWG"
    elif kind == "picture":
        what = "3D picture" if three_d else "2D picture"
        if three_d and rest.lower().startswith("dollhouse"):
            rest = ""  # the usual view: nothing to add
    else:
        what = {"3D viewer": "3D web page", "3D model": "3D model (GLB)", "BIM model": "BIM model (IFC)", "document": "PDF",
                "rules": "Rules file"}.get(kind) or ("Table (CSV)" if ext == ".csv" else f"{ext[1:].upper()} file" if ext else "File")
    low = rest.lower()
    if low == "drawing" and kind == "picture":
        rest = "Imported drawing"
    elif low.startswith("sun-"):
        rest = "Sun study"
    elif low in SIDES:
        rest = f"{low.title()} side" if three_d else SIDES[low]
    elif len(rest) == 1 and rest.isalpha():
        rest = f"Section {rest.upper()}"
    else:
        rest = re.sub(r"[-_]+", " ", rest)
        rest = rest[:1].upper() + rest[1:]
    return " · ".join(x for x in (what, rest, "in colour" if colour else "") if x)


def _add_labels(group: dict, base: Path) -> None:
    bases = [group["group"].rpartition("/")[2]] + ([_slug(group["plan"])] if group["plan"] else [])
    seen: Counter = Counter()
    for f in group["files"]:
        label = _label(base / f["path"], [b for b in bases if b])
        seen[label] += 1
        f["label"] = label if seen[label] == 1 else f"{label} ({seen[label]})"


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _by_name(stem: str, plans: dict[str, str]) -> str | None:
    """The plan whose name a file is named after; with several, the one named like the file's folder."""
    folder, _, base = stem.rpartition("/")
    hits = [k for k, name in plans.items() if _slug(name) == base]
    if not hits:  # my-house-south.dxf, my-house-a.dxf: an elevation or section of the plan beside it
        near = [k for k, name in plans.items() if k.rpartition("/")[0] == folder and _slug(name) and base.startswith(_slug(name) + "-")]
        return max(near, key=lambda k: len(_slug(plans[k])), default=None)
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

def describe(p: Path, rules: dict | None = None) -> dict:
    k = kind_of(p)
    out = {"file": rel(p), "kind": k, "what": LABEL.get(k, "File"), "size_kb": round(p.stat().st_size / 1024, 1)}
    try:
        out.update(_plan(p, rules) if k == "plan" else _DESCRIBE.get(k, lambda _p: {})(p))
    except Exception as e:  # noqa: BLE001  (a page for a broken file still shows what it can)
        out["problem"] = f"could not read it: {e}"
    plan = sibling_plan(p) if k != "plan" else None
    if plan is not None:
        out["made_from_plan"] = rel(plan)
    return out


def _plan(p: Path, rules: dict | None = None) -> dict:
    from .model import Plan, clear_area_m2, storey_count, storey_name
    from .rules import load_rules
    from .validate import summarize, validate

    plan, rules = Plan.load(p), rules or load_rules()
    s = summarize(validate(plan, rules))
    return {
        "name": plan.name, "plot": [plan.plot_w, plan.plot_h] if plan.plot_w and plan.plot_h else None,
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
    st = p.stat()
    return _read_drawing(str(p), st.st_mtime_ns, st.st_size)


@functools.lru_cache(maxsize=256)
def _read_drawing(path: str, mtime_ns: int, size: int) -> dict:  # time and size in the key: a file saved again is read again
    p = Path(path)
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

def _time(st) -> str:
    return dt.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="milliseconds")


def save_mark(p: Path) -> str:
    """Which save of a file this is, as the app's pages name it: its time and size, both as in the file list."""
    st = p.stat()
    return f"{_time(st)}{st.st_size}"


def _cache(p: Path, tag: str, ext: str = ".png") -> Path:
    st = p.stat()
    h = hashlib.sha1(f"{p}|{st.st_mtime_ns}|{st.st_size}|{tag}".encode()).hexdigest()[:16]
    d = studio_dir() / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{h}{ext}"


def picture(p: Path, view: str = "dollhouse", three_d: bool = False, vector: bool = False,
            rules: dict | None = None) -> Path | None:
    """A PNG that shows the file: the plan drawn (or in 3D), a CAD drawing rendered, a 3D file's plan in 3D,
    a picture itself. vector=True draws a 2D drawing or plan as SVG instead, sharp at any size (the app's pages;
    Claude's view_file needs a PNG). rules: already loaded ones, so drawing needs nothing the app may change meanwhile."""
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
        out = _cache(p, f"dxf3-{style}" if vector else f"dxf2-{style}", ".svg" if vector else ".png")
        if not out.exists():
            from .importer import _read_doc, drawing_picture

            if vector:  # ezdxf's own writer: a second or less, where matplotlib takes six to thirty
                from .export import svg_of

                svg_of(_read_doc(p)[1], out, black=style == "bw")
            else:
                drawing_picture(p, out, style=style)
        return out
    plan_file = p if k == "plan" else sibling_plan(p) if k in ("3D viewer", "3D model", "BIM model") else None
    if plan_file is None or not _plan_name(plan_file):
        return None
    from .model import Plan
    from .rules import load_rules

    rules = rules or load_rules()
    if k == "plan" and not three_d:
        # labels follow the units and walls the rules. Named before the plan is read: a save in between then only means
        # drawing it again, never an old drawing kept under the new save's name
        look = {k: v for k, v in rules.items() if k not in ("materials", "finishes")}
        tag = hashlib.sha1(json.dumps(look, sort_keys=True, default=str).encode()).hexdigest()[:10]
        out = _cache(plan_file, f"2d3-{tag}", ".svg" if vector else ".png")
        if not out.exists():
            from .export import render_png, render_svg

            (render_svg if vector else render_png)(Plan.load(plan_file), rules, out)
        return out
    mats = hashlib.sha1(json.dumps({k: rules.get(k) for k in ("materials", "finishes", "element_kinds", "furniture_kinds", "model3d")},
                                   sort_keys=True, default=str).encode()).hexdigest()[:10]
    out = _cache(plan_file, f"3d2-{view}-{mats}")
    plan = Plan.load(plan_file)
    if not out.exists():
        from .model3d import build_model3d
        from .render3d import render_png as render3d

        m = build_model3d(plan, rules, cut_height=1400 if view == "dollhouse" else None)
        render3d(m, out, view=view, title=plan.name, rules=rules)
    return out
