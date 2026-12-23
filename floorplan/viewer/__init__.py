"""Self-contained HTML 3D viewer: one file, opens offline in any browser.

The bundled three.js (MIT, see THREE-LICENSE.txt) is inlined by default. With inline_engine=False
the page loads the same three.js version from jsDelivr instead, which keeps the file small.
"""

from __future__ import annotations

import base64
import html
import json
from pathlib import Path

import numpy as np
import trimesh
from shapely.ops import unary_union

from .. import materials as MAT
from ..geometry2d import polys
from ..model import Plan, clear_area_m2
from ..model import elevation
from ..model3d import SLOT, build_model3d
from ..model import room_type_rules
from ..site import setback_by_side
from ..stairs import stair_geoms

HERE = Path(__file__).parent


def _to_three(tri_mm: np.ndarray) -> str:
    """(n, 3, 3) z-up millimetre triangles -> base64 float32 xyz in three.js's y-up metres."""
    p = tri_mm.reshape(-1, 3)
    out = np.column_stack([p[:, 0], p[:, 2], -p[:, 1]]) / 1000.0
    return base64.b64encode(out.astype("<f4").tobytes()).decode()


def _flat(geom) -> np.ndarray:
    tris = []
    for poly in polys(geom):
        v, f = trimesh.creation.triangulate_polygon(poly)
        t = v[f]
        tris.append(np.concatenate([t, np.zeros((*t.shape[:2], 1))], axis=2))
    return np.concatenate(tris) if tris else np.zeros((0, 3, 3))


def look_json(rules: dict, ids=None, texture_url=None) -> dict:
    """Materials (with their texture as a data: URL, or texture_url(id)) and finishes, for the viewer."""
    lib = MAT.library(rules)
    mats = {}
    for mid in (ids if ids is not None else lib):
        if mid not in lib:
            continue
        m = lib[mid]
        has_map = MAT.image_bytes(rules, mid) is not None
        mats[mid] = {"name": m.get("name", mid), "color": list(MAT.base_color(rules, mid)),
                     "map": (texture_url(mid) if texture_url else MAT.data_url(rules, mid)) if has_map else None,
                     "tint": list(MAT.to_rgb(m["tint"])) if m.get("tint") else None,
                     "size": float(m.get("size_mm", 1000)) / 1000, "roughness": float(m.get("roughness", 0.8)),
                     "metalness": float(m.get("metalness", 0.0)), "opacity": float(m.get("opacity", 1.0))}
    return {"materials": mats, "finishes": rules.get("finishes") or {}, "slots": {k: v for k, v in SLOT.items()}}


def _fallback(rules: dict, plan: Plan, p) -> list:
    """The plain colour a part has when its finish is null."""
    if p.item and p.plain:  # an element or a piece of furniture: its kind's own colour
        return list(p.plain)
    col = rules["model3d"]["colors"]
    if p.kind == "floor":
        c = room_type_rules(rules, plan.room(p.room).type).get("fill", [230, 230, 230])
    else:
        c = col.get({"guard": "rail", "frame": "rail"}.get(p.kind, p.kind), [200, 200, 200])
    c = [int(v) for v in c]
    return c + [255] if len(c) == 3 else c


def model_json(plan: Plan, rules: dict, rules_name: str = "defaults", texture_url=None, all_materials: bool = False) -> dict:
    m = build_model3d(plan, rules)
    lo, hi = m.bounds
    plot, top = None, m.top
    if plan.plot_w and plan.plot_h:  # its edge, and the part inside the setbacks, are drawn on the ground
        W, D, sb = float(plan.plot_w), float(plan.plot_h), setback_by_side(rules)
        inner = [sb["W"], sb["S"], W - sb["E"], D - sb["N"]]
        plot = {"w": W / 1000, "d": D / 1000,
                "inner": [v / 1000 for v in inner] if any(sb.values()) and inner[0] < inner[2] and inner[1] < inner[3] else None}
    if not np.any(hi - lo):  # nothing built yet: the view is of the plot
        lo, hi, top = np.zeros(3), np.array([plan.plot_w or 10000.0, plan.plot_h or 10000.0, 3000.0]), max(top, 3000.0)
    none = _to_three(np.zeros((0, 3, 3)))
    ext = rules["walls"]["exterior_mm"]
    built = sum(unary_union([r.poly() for r in plan.rooms if r.storey == st["index"]])
                .buffer(ext / 2, join_style="mitre").area for st in m.storeys)
    return {
        "name": plan.name,
        "rules": rules_name,
        "units": rules.get("units", "m"),
        "height": top / 1000, "plot": plot,
        "door_height": rules["model3d"]["door_height_mm"] / 1000,
        "bounds": [[lo[0] / 1000, lo[2] / 1000, -hi[1] / 1000], [hi[0] / 1000, hi[2] / 1000, -lo[1] / 1000]],
        "carpet_m2": round(sum(clear_area_m2(plan, r, rules) for r in plan.rooms), 2),
        "built_m2": round(built / 1e6, 2),
        "storeys": [{"index": st["index"], "name": st["name"], "elevation": st["elevation"] / 1000,
                     "wall_height": st["wall_height"] / 1000,
                     "caps": {"cut": _to_three(_flat(st["cut"])), "solid": _to_three(_flat(st["solid"]))}} for st in m.storeys]
        # the page needs a floor to stand on, also before the first room
        or [{"index": 0, "name": "Ground floor", "elevation": 0, "wall_height": 3, "caps": {"cut": none, "solid": none}}],
        "stairs": len(plan.stairs),
        **look_json(rules, None if all_materials else sorted({p.material for p in m.parts if p.material}
                                                              | {MAT.finish(rules, "stairs")} - {None}), texture_url),
        # stairs are sent as height fields and rebuilt in the page at the cut height, so a cut through
        # a flight shows solid steps with flat tops instead of a hollow slice
        "stair_grids": [{"name": g.stair.id, "y0": elevation(plan, rules, g.storey) / 1000,
                         "xs": [x / 1000 for x in xs], "zs": [-y / 1000 for y in ys], "h": (h / 1000).round(4).tolist(),
                         "rgba": list(rules["model3d"]["colors"].get("stair", [214, 208, 196]))[:3] + [255],
                         "storey": g.storey}
                        for g in stair_geoms(plan, rules) for xs, ys, h in [g.height_grid()]],
        "parts": [{"name": p.name, "kind": p.kind, "slot": p.slot, "mat": p.material if p.own else None, "item": p.item, "rgba": list(p.rgba), "fallback": _fallback(rules, plan, p), "room": p.room,
                   "rtype": plan.room(p.room).type if p.room else None, "storey": p.storey,
                   "pos": _to_three(p.mesh.triangles)} for p in m.parts if p.kind != "stair"],
        "cap_rgba": list(rules["model3d"]["colors"]["wall_cut"])[:3] + [255],
        # where the site is (set by a sun study): the viewer's sun then follows the real sun by date and time
        "site": plan.location,
        "roof": any(p.kind == "roof" for p in m.parts),
        "rooms": [{**r, "x": r["x"] / 1000, "y": r["z"] / 1000, "z": -r["y"] / 1000,
                   "size": max(plan.room(r["name"]).w, plan.room(r["name"]).h) / 1000} for r in m.rooms],
    }


def viewer_page(plan: Plan, rules: dict, inline_engine: bool = True, rules_name: str = "defaults", extra: dict | None = None, **kw) -> str:
    data = json.dumps({**model_json(plan, rules, rules_name, **kw), **(extra or {})}, separators=(",", ":")).replace("</", "<\\/")
    engine = base64.b64encode((HERE / "three.module.min.js").read_bytes()).decode() if inline_engine else ""
    page = (HERE / "viewer.html").read_text(encoding="utf-8")
    return page.replace("__TITLE__", html.escape(plan.name)).replace("__MODEL_JSON__", data).replace("__THREE_B64__", engine)


def dxf_model_json(path: str | Path, units: str = "m") -> dict | None:
    """A 3D DXF (MESH parts, as export_3d and "Download 3D as CAD" write them) for the viewer: the file's own parts,
    layers and colours, nothing taken from a plan. None when the DXF holds no 3D parts."""
    from .. import library as LIB

    p = Path(path)
    m = LIB.dxf_model(p)
    if m is None:
        return None
    lo, hi = m.bounds
    empty = _to_three(np.zeros((0, 3, 3)))

    def kind(layer: str) -> str:  # 3D-WALL, 3D-FIRST-FLOOR-GLASS -> wall, glass (decides clipping and shadows)
        return layer.rsplit("-", 1)[-1].lower() or "part"

    return {
        "name": p.stem, "from_file": p.name, "rules": "", "units": units,
        "height": float(hi[2]) / 1000, "door_height": 1e9,
        "bounds": [[lo[0] / 1000, lo[2] / 1000, -hi[1] / 1000], [hi[0] / 1000, hi[2] / 1000, -lo[1] / 1000]],
        "carpet_m2": 0, "built_m2": 0, "stairs": 0, "stair_grids": [], "rooms": [],
        "storeys": [{"index": 0, "name": "", "elevation": float(lo[2]) / 1000, "wall_height": float(hi[2] - lo[2]) / 1000,
                     "caps": {"cut": empty, "solid": empty}}],
        "materials": {}, "finishes": {}, "slots": {},  # no finishes: every part keeps the file's own colour
        "parts": [{"name": pt.name, "kind": kind(pt.name), "layer": pt.name, "rgba": list(pt.rgba), "fallback": list(pt.rgba),
                   "room": None, "rtype": None, "storey": 0, "pos": _to_three(pt.mesh.triangles)} for pt in m.parts],
        "cap_rgba": [90, 90, 90, 255],
    }


def dxf_viewer_page(path: str | Path, units: str = "m", inline_engine: bool = True, embed: bool = False) -> str | None:
    """The orbitable viewer for a 3D DXF itself, like the HTML viewer export."""
    model = dxf_model_json(path, units)
    if model is None:
        return None
    if embed:  # inside the app: the model fills the view
        model["embed"] = True
    data = json.dumps(model, separators=(",", ":")).replace("</", "<\\/")
    engine = base64.b64encode((HERE / "three.module.min.js").read_bytes()).decode() if inline_engine else ""
    page = (HERE / "viewer.html").read_text(encoding="utf-8")
    return page.replace("__TITLE__", html.escape(Path(path).name)).replace("__MODEL_JSON__", data).replace("__THREE_B64__", engine)


def export_html(plan: Plan, rules: dict, path: str | Path, inline_engine: bool = True, rules_name: str = "defaults") -> Path:
    page = viewer_page(plan, rules, inline_engine, rules_name)
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    return out
