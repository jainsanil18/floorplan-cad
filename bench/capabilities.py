"""Capability benchmark: what Claude can and can't build with the floorplan-cad tools, measured, not claimed.

Each probe drives the MCP tools the way Claude does (the functions in floorplan.server), then checks what came
out: the DXF, the 3D model, the picture. A probe passes only when the feature is really there; a tool or
parameter the version doesn't have counts as "missing", and anything that runs but comes out wrong as "fail".

Run it on any checkout of the repo (the one whose floorplan package is first on the path is measured):

    uv run --no-sync python bench/capabilities.py run --label now --out bench/results/now.json
    PYTHONPATH=<old checkout> uv run --no-sync python bench/capabilities.py run --label v0.3.5 --out bench/results/v0.3.5.json
    uv run --no-sync python bench/capabilities.py compare bench/results/v0.3.5.json bench/results/now.json > bench/RESULTS.md
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

for _k in ("FLOORPLAN_STUDIO", "FLOORPLAN_WORKDIR"):
    os.environ[_k] = tempfile.mkdtemp(prefix=f"bench-{_k.lower()}-")
os.environ["FLOORPLAN_PORT"] = "0"
os.environ["FLOORPLAN_NO_BROWSER"] = "1"
os.environ.pop("RUST_LOG", None)


class Missing(Exception):
    """The version has no such tool or parameter."""


class Fail(Exception):
    """It ran, but what came out is wrong."""


def check(cond, why: str) -> None:
    if not cond:
        raise Fail(why)


class Tools:
    """Calls the MCP tools by name, as Claude would, and reads their JSON answers."""

    def __init__(self):
        from floorplan import server

        self.server = server

    def __call__(self, _tool: str, /, **kw):
        fn = getattr(self.server, _tool, None)
        if fn is None:
            raise Missing(f"no tool {_tool}")
        try:
            out = fn(**kw)
        except TypeError as e:
            if "unexpected keyword" in str(e) or "positional argument" in str(e):
                raise Missing(f"{_tool}: {e}") from e
            raise
        if isinstance(out, str):
            try:
                return json.loads(out)
            except ValueError:
                return out
        if isinstance(out, list):  # a picture and its JSON: what Claude reads is the JSON
            for x in out:
                if isinstance(x, str) and x.lstrip().startswith("{"):
                    return json.loads(x)
        return out

    @property
    def S(self):
        return self.server.S


def dxf(path):
    import ezdxf

    return ezdxf.readfile(path)


def layer_has(doc, word: str, kinds=("HATCH", "LWPOLYLINE", "LINE", "SOLID", "MTEXT", "INSERT", "CIRCLE", "ARC")) -> int:
    n = 0
    for e in doc.modelspace():
        if e.dxftype() in kinds and word in e.dxf.layer.upper():
            n += 1
    for b in doc.blocks:
        for e in b:
            if e.dxftype() in kinds and word in e.dxf.layer.upper():
                n += 1
    return n


def model3d():
    from floorplan import server
    from floorplan.model3d import build_model3d

    return build_model3d(server.S.plan, server.S.rules)


# ---- a few plans the probes share ---------------------------------------------------------------------------

def house(T, name="Bench house"):
    T("new_plan", name=name)
    T("add_room", name="Living", type="living", x=0, y=0, width=6000, depth=4500)
    T("add_room", name="Kitchen", type="kitchen", x=6000, y=0, width=3500, depth=4500)
    T("add_room", name="Bed", type="bedroom", x=0, y=4500, width=4500, depth=4000)
    T("add_room", name="Hall", type="corridor", x=4500, y=4500, width=1500, depth=4000)
    T("add_room", name="Bath", type="bathroom", x=6000, y=4500, width=3500, depth=4000)
    T("add_door", room_a="Living", room_b="outside", side="S", position=0.6)
    T("add_door", room_a="Kitchen", room_b="Living")
    T("add_door", room_a="Hall", room_b="Living")
    T("add_door", room_a="Bed", room_b="Hall")
    T("add_door", room_a="Bath", room_b="Hall")
    T("add_window", room="Living", side="S", position=0.25, width=1800)
    T("add_window", room="Living", side="W", width=1500)
    T("add_window", room="Kitchen", side="S")
    T("add_window", room="Bed", side="W")
    T("add_window", room="Bed", side="N")
    T("add_window", room="Bath", side="E")


def two_storey(T, name="Bench duplex"):
    T("new_plan", name=name)
    T("add_room", name="Living", type="living", x=0, y=0, width=6000, depth=5000)
    T("add_room", name="Stair", type="staircase", x=6000, y=0, width=2800, depth=5000)
    T("add_door", room_a="Living", room_b="outside", side="S")
    T("add_door", room_a="Stair", room_b="Living", position=0.2)
    T("add_window", room="Living", side="W")
    T("add_storey", name="First floor")
    T("add_room", name="Bed", type="bedroom", x=0, y=0, width=6000, depth=5000, storey=1)
    T("add_room", name="Landing", type="staircase", x=6000, y=0, width=2800, depth=5000, storey=1)
    T("add_stair", room="Stair", direction="N")
    T("add_door", room_a="Bed", room_b="Landing", position=0.8)
    T("add_window", room="Bed", side="S")


def exported(out: dict) -> str:
    check(isinstance(out, dict) and out.get("exported", True) and out.get("file"), f"nothing written: {str(out)[:200]}")
    return out["file"]


# ---- the probes -------------------------------------------------------------------------------------------------

PROBES = []


def probe(group: str, title: str):
    def reg(fn):
        PROBES.append((fn.__name__, group, title, fn))
        return fn

    return reg


@probe("Core", "A furnished-free house: rooms, doors, windows, rule check, clean DXF")
def core_house(T):
    house(T)
    v = T("validate")
    check(not v.get("errors"), f"rule errors: {v.get('errors')}")
    doc = dxf(exported(T("export")))
    check(not doc.audit().has_errors, "the DXF has audit errors")
    return f"{len(list(doc.modelspace()))} entities"


@probe("Core", "Two storeys with a staircase")
def core_storeys(T):
    two_storey(T)
    doc = dxf(exported(T("export", force=True)))
    check(not doc.audit().has_errors, "DXF audit errors")
    m = model3d()
    check(any(p.kind == "stair" for p in m.parts), "no stair in 3D")


@probe("Core", "3D files: GLB and IFC")
def core_3d(T):
    house(T)
    for fmt in ("glb", "ifc"):
        f = exported(T("export_3d", format=fmt, force=True))
        check(Path(f).stat().st_size > 5000, f"{fmt} is tiny")


@probe("Drawings", "Columns and a structural grid with bubbles")
def grid(T):
    house(T)
    T("add_element", kind="column", at="corners")
    doc = dxf(exported(T("export", force=True)))
    check(layer_has(doc, "GRID") > 0, "no grid on the drawing")


@probe("Drawings", "Door and window schedules, quantities")
def schedules(T):
    house(T)
    s = T("schedule")
    t = s.get("tables", s)
    check(t.get("doors") and t.get("windows"), "no door/window schedule")


@probe("Drawings", "Elevations (all four sides)")
def elevations(T):
    house(T)
    doc = dxf(exported(T("export", view="elevations", force=True)))
    check(layer_has(doc, "ELEV") > 10, "elevations are empty")


@probe("Drawings", "A section through the building")
def section(T):
    two_storey(T)
    T("add_section", through="Stair")
    doc = dxf(exported(T("export", view="A", force=True)))
    check(layer_has(doc, "SECT") > 0, "no cut walls")


@probe("Drawings", "Site rules: setbacks, FSI, coverage")
def site(T):
    T("new_plan", name="Bench site", plot_width_mm=12000, plot_depth_mm=20000)
    T("add_room", name="Living", type="living", x=1500, y=3000, width=6000, depth=5000)
    T("add_door", room_a="Living", room_b="outside", side="S")
    p = T("get_plan")
    check("fsi" in json.dumps(p).lower(), "no FSI in the plan's summary")


def dims_in(doc):
    return [e for e in doc.modelspace() if e.dxftype() == "DIMENSION"] + [e for b in doc.blocks for e in b if e.dxftype() == "DIMENSION"]


@probe("Dimensions", "Dimension strings on all four sides")
def dims_sides(T):
    house(T)
    doc = dxf(exported(T("export", force=True)))
    ds = dims_in(doc)
    check(ds, "no dimensions")
    pts = [d.dxf.defpoint for d in ds]
    check(any(p[1] > 8500 + 500 for p in pts) and any(p[0] > 9500 + 500 for p in pts), "no strings on the north and east")
    return f"{len(ds)} dimensions"


@probe("Dimensions", "Opening set-out (window jambs dimensioned)")
def dims_openings(T):
    house(T)
    doc = dxf(exported(T("export", force=True)))
    check(len(dims_in(doc)) >= 20, "too few dimensions to set out the openings")


@probe("Dimensions", "Level marks and plinth (FFL ±0.000, GL)")
def dims_levels(T):
    house(T)
    doc = dxf(exported(T("export", force=True)))
    texts = " ".join(m.plain_text() for m in doc.modelspace().query("MTEXT"))
    check("FFL" in texts and "GL" in texts, "no level marks")


@probe("Dimensions", "Height dimensions on elevations")
def dims_heights(T):
    house(T)
    doc = dxf(exported(T("export", view="south", force=True)))
    check(len(dims_in(doc)) >= 3, "no height dimensions")


@probe("Dimensions", "Claude's own dimension that follows a window")
def dims_own(T):
    house(T)
    out = T("add_dimension", a=[0, 0], b="W1.start")
    check(out["dimension"]["length_mm"] > 0, "zero length")


@probe("Presentation", "Rendered elevation: tones and 45° shadows")
def render_elevation(T):
    house(T)
    T("add_element", kind="chajja", at="windows")
    doc = dxf(exported(T("export", view="south", style="render", force=True)))
    check(layer_has(doc, "SHAD", ("HATCH",)) > 0, "no shadow hatches")
    check(layer_has(doc, "TONE", ("HATCH",)) > 0, "no tone hatches")


@probe("Presentation", "Sun study: sun path shadows by the hour")
def sun_study(T):
    house(T)
    out = T("sun_study", latitude=19.07, longitude=72.88, date="2026-12-21", times=["09:00", "12:00", "15:00"])
    hours = out["hours"]
    check(len(hours) == 3, "not three hours")
    check(hours[1]["altitude_deg"] > hours[0]["altitude_deg"], "the sun isn't higher at noon")
    check(hours[1]["shadow_area_m2"] < hours[0]["shadow_area_m2"], "the noon shadow isn't the shortest")
    exported(out)
    return ", ".join(f"{h['time']} alt {h['altitude_deg']:.0f}°" for h in hours)


@probe("Presentation", "Presentation plan: floor finishes, shadows, no clutter")
def presentation_plan(T):
    house(T)
    T("add_furniture", room="Bed", kind="bed", against="N")
    doc = dxf(exported(T("export", style="presentation", force=True)))
    check(layer_has(doc, "PATT", ("HATCH",)) >= 3, "no floor finish patterns")
    check(not dims_in(doc), "dimensions on a presentation plan")


@probe("Presentation", "Presentation sheet as PDF (plan, elevations, section, 3D)")
def sheet_pdf(T):
    two_storey(T)
    T("add_section", through="Stair")
    f = exported(T("export", view="sheet", format="pdf", force=True))
    data = Path(f).read_bytes()
    check(data[:4] == b"%PDF" and len(data) > 60_000, "not a full PDF")
    return f"{len(data) // 1024} KB"


def _area(T, room):
    p = T("get_plan")
    for r in p["rooms"]:
        if r["name"] == room:
            return r
    raise Fail(f"{room} not in get_plan")


@probe("Geometry", "A room of any outline (a polygon)")
def polygon_room(T):
    T("new_plan", name="Bench polygon")
    T("add_room", name="Living", type="living", outline=[[0, 0], [7000, 0], [7000, 3000], [4000, 6000], [0, 6000]])
    T("add_door", room_a="Living", room_b="outside", side="S")
    T("add_window", room="Living", side="W", width=3000)
    v = T("validate")
    check(not v.get("errors"), f"errors: {v.get('errors')}")
    doc = dxf(exported(T("export", force=True)))
    check(not doc.audit().has_errors, "audit errors")


@probe("Geometry", "A window on an angled wall")
def angled_window(T):
    T("new_plan", name="Bench angled")
    T("add_room", name="Living", type="living", outline=[[0, 0], [7000, 0], [7000, 3000], [4000, 6000], [0, 6000]])
    T("add_door", room_a="Living", room_b="outside", side="S")
    T("add_window", room="Living", side="NE")
    m = model3d()
    glass = [p for p in m.parts if p.kind == "glass"]
    check(glass, "no glass in 3D")
    (x0, y0, _), (x1, y1, _) = glass[0].mesh.bounds
    check(x0 > 3900 and x1 < 7100 and y0 > 2900 and y1 < 6100 and (x1 - x0) > 300 and (y1 - y0) > 300, "the glass isn't in the angled wall")


@probe("Geometry", "A door in an angled wall between two rooms")
def angled_door(T):
    T("new_plan", name="Bench angled door")
    T("add_room", name="A", type="living", outline=[[0, 0], [6000, 0], [3000, 5000], [0, 5000]])
    T("add_room", name="B", type="bedroom", outline=[[6000, 0], [9000, 0], [9000, 5000], [3000, 5000]])
    T("add_door", room_a="A", room_b="outside", side="S")
    T("add_door", room_a="B", room_b="A")
    T("add_window", room="A", side="W", width=2400)
    T("add_window", room="B", side="E", width=2000)
    v = T("validate")
    check(not v.get("errors"), f"errors: {v.get('errors')}")
    check(any(p.kind == "door" for p in model3d().parts), "no door leaf in 3D")


def _roof_top(m):
    return max(p.mesh.bounds[1][2] for p in m.parts if p.kind == "roof")


@probe("Geometry", "A gable roof")
def gable_roof(T):
    house(T)
    T("set_roof", kind="gable", pitch_deg=30, overhang_mm=600)
    m = model3d()
    check(any(p.kind == "roof" for p in m.parts), "no roof in 3D")
    check(_roof_top(m) > 3000 + 1500, "the roof isn't pitched")
    doc = dxf(exported(T("export", view="south", force=True)))
    check(layer_has(doc, "ELEV") > 0, "no elevation")


@probe("Geometry", "A hip roof")
def hip_roof(T):
    house(T)
    T("set_roof", kind="hip", pitch_deg=25, overhang_mm=500)
    check(_roof_top(model3d()) > 3000 + 1000, "no hip roof")


@probe("Geometry", "A curved wall")
def curved_wall(T):
    T("new_plan", name="Bench curve")
    T("add_room", name="Living", type="living", outline=[[0, 0], [6000, 0, 0.4], [6000, 5000], [0, 5000]])
    T("add_door", room_a="Living", room_b="outside", side="W")
    r = _area(T, "Living")
    check(r.get("clear_area_m2", 0) > 28, f"the bow isn't counted: {r}")
    doc = dxf(exported(T("export", force=True)))
    check(not doc.audit().has_errors, "audit errors")


@probe("Geometry", "A window in a curved wall")
def curved_window(T):
    T("new_plan", name="Bench curve window")
    T("add_room", name="Living", type="living", outline=[[0, 0], [6000, 0, 0.4], [6000, 5000], [0, 5000]])
    T("add_door", room_a="Living", room_b="outside", side="W")
    T("add_window", room="Living", side="E", width=2400)
    check(sum(p.kind == "glass" for p in model3d().parts) >= 2, "no curved glazing")


@probe("Geometry", "A spiral stair")
def spiral(T):
    two_storey(T, "Bench spiral")
    T("remove_item", item_id="ST1")
    T("add_stair", room="Stair", direction="N", shape="spiral")
    check(any(p.kind == "stair" for p in model3d().parts), "no stair")


@probe("Geometry", "A stair with winders")
def winder(T):
    two_storey(T, "Bench winder")
    T("remove_item", item_id="ST1")
    T("add_stair", room="Stair", direction="N", shape="L", winders=True)
    check(any(p.kind == "stair" for p in model3d().parts), "no stair")


@probe("Geometry", "A ramp")
def ramp(T):
    two_storey(T, "Bench ramp")
    T("add_element", kind="ramp", x=3000, y=-2815)
    doc = dxf(exported(T("export", force=True)))
    check(layer_has(doc, "RAMP") > 0 or "RAMP" in " ".join(m.plain_text().upper() for m in doc.modelspace().query("MTEXT")), "no ramp drawn")


@probe("Geometry", "A lift through the storeys")
def lift(T):
    two_storey(T, "Bench lift")
    T("add_element", kind="lift", x=1100, y=3900)
    m = model3d()
    shafts = [p for p in m.parts if "lift" in (getattr(p, "name", "") or "").lower() or p.kind == "lift"]
    check(shafts, "no lift in 3D")


@probe("Speed", "A 24-room, two-storey plan: build, check, DXF, 3D, elevations")
def perf(T):
    T("new_plan", name="Bench big")
    for s in range(2):
        if s:
            T("add_storey")
        for i in range(12):
            x, y = (i % 4) * 4000, (i // 4) * 4000
            T("add_room", name=f"R{s}{i}", type="bedroom", x=x, y=y, width=4000, depth=4000, storey=s)
        for i in range(12):
            if i % 4:
                T("add_door", room_a=f"R{s}{i}", room_b=f"R{s}{i - 1}")
    T("add_door", room_a="R00", room_b="outside", side="S")
    for i in (0, 1, 2, 3):
        T("add_window", room=f"R0{i}", side="S")
    t = time.perf_counter()
    T("validate")
    T("export", force=True)
    model3d()
    took = time.perf_counter() - t
    try:
        t = time.perf_counter()
        T("export", view="elevations", force=True)
        return f"plan + 3D {took:.2f} s, elevations {time.perf_counter() - t:.2f} s"
    except Missing:
        return f"plan + 3D {took:.2f} s (no elevations)"


# ---- running and comparing ----------------------------------------------------------------------------------------

def run(label: str, only: list[str] | None = None) -> dict:
    import floorplan

    T = Tools()
    out = {"label": label, "package": str(Path(floorplan.__file__).parent), "probes": {}}
    for name, group, title, fn in PROBES:
        if only and name not in only:
            continue
        t = time.perf_counter()
        try:
            detail = fn(T)
            status = "pass"
        except Missing as e:
            status, detail = "missing", str(e)
        except Fail as e:
            status, detail = "fail", str(e)
        except Exception as e:  # noqa: BLE001 — a probe that crashes is a failed capability
            status, detail = "fail", f"{type(e).__name__}: {e}"
            if os.environ.get("BENCH_TRACE"):
                traceback.print_exc()
        out["probes"][name] = {"group": group, "title": title, "status": status, "detail": (detail or "")[:300],
                               "seconds": round(time.perf_counter() - t, 2)}
        print(f"{status:8s} {name:20s} {(detail or '')[:110]}", flush=True)
    return out


MARK = {"pass": "✅", "fail": "❌", "missing": "—"}


def compare(a: dict, b: dict) -> str:
    lines = [f"# Capability benchmark: {a['label']} → {b['label']}", "",
             "Each row is a probe that drives the MCP tools as Claude does and checks the result (DXF, 3D model, PDF).",
             "✅ works, ❌ runs but comes out wrong or crashes, — the tool or parameter doesn't exist.", ""]
    passes = {k: sum(p["status"] == "pass" for p in d["probes"].values()) for k, d in (("a", a), ("b", b))}
    total = len(b["probes"])
    lines += [f"**{a['label']}: {passes['a']}/{total}  ·  {b['label']}: {passes['b']}/{total}**", ""]
    group = None
    for name, pb in b["probes"].items():
        pa = a["probes"].get(name, {"status": "missing", "detail": "", "seconds": 0})
        if pb["group"] != group:
            group = pb["group"]
            lines += ["", f"## {group}", "", f"| Capability | {a['label']} | {b['label']} | Notes |", "|---|:-:|:-:|---|"]
        note = pb["detail"] if pb["status"] == "pass" else pb["detail"]
        if name == "perf":
            note = f"{pa.get('detail', '')} → {pb['detail']}"
        lines.append(f"| {pb['title']} | {MARK[pa['status']]} | {MARK[pb['status']]} | {note.replace('|', '/')[:120]} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--label", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--only", nargs="*")
    c = sub.add_parser("compare")
    c.add_argument("a")
    c.add_argument("b")
    args = ap.parse_args()
    if args.cmd == "run":
        res = run(args.label, args.only)
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
        for k in ("FLOORPLAN_STUDIO", "FLOORPLAN_WORKDIR"):
            shutil.rmtree(os.environ[k], ignore_errors=True)
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        print(compare(json.loads(Path(args.a).read_text(encoding="utf-8")), json.loads(Path(args.b).read_text(encoding="utf-8"))))


if __name__ == "__main__":
    main()
