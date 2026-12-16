import asyncio
import os
import sys
from pathlib import Path

import ezdxf

from floorplan.export import export_dxf
from floorplan.model import Door, Plan, Room, Window, wall_segments
from floorplan.rules import load_rules
from floorplan.session import PlanSession
from floorplan.validate import validate

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "two-bed-flat.json"
CUSTOM = ROOT / "examples" / "custom-rules.yaml"
R = load_rules()


def rules_hit(plan, rules=R):
    return {(i.rule, i.where) for i in validate(plan, rules) if i.severity == "error"}


def two_rooms():
    p = Plan(name="t")
    p.rooms = [Room("A", "living", 0, 0, 4000, 4000), Room("B", "kitchen", 4000, 0, 3000, 3000)]
    p.doors = [Door("D1", "A", "outside", 1000, side="S"), Door("D2", "A", "B", 900)]
    p.windows = [Window("W1", "A", "W", 2000), Window("W2", "B", "E", 1000)]
    return p


def test_shared_edge_is_interior_and_the_rest_exterior():
    segs = wall_segments(two_rooms())
    shared = [s for s in segs if s.orient == "V" and s.coord == 4000]
    assert [(s.start, s.end, s.rooms) for s in shared] == [(0, 3000, ("A", "B")), (3000, 4000, ("A",))]
    assert all(s.exterior for s in segs if s.coord in (0, 7000))


def test_clean_plan_has_no_errors():
    assert rules_hit(two_rooms()) == set()


def test_overlap_min_area_and_unreachable():
    p = two_rooms()
    p.rooms.append(Room("C", "bedroom", 3500, 3500, 2000, 2000))
    hits = rules_hit(p)
    assert ("overlap", "A / C") in hits
    assert ("min-area", "C") in hits
    assert ("reachable", "C") in hits


def test_window_on_interior_wall_and_forbidden_door():
    p = two_rooms()
    p.rooms.append(Room("Bath", "bathroom", 4000, 3000, 3000, 2000))
    p.doors.append(Door("D3", "Bath", "B", 750))
    p.windows.append(Window("W3", "B", "N", 600))
    hits = rules_hit(p)
    assert ("adjacency", "D3") in hits
    assert ("window-exterior", "W3") in hits


def test_door_needs_room_for_jambs():
    p = two_rooms()
    p.doors[1].position = 0.05
    assert ("jamb", "D2") in rules_hit(p)


def test_example_validates_and_exports_clean_dxf(tmp_path):
    plan = Plan.load(EXAMPLE)
    assert rules_hit(plan) == set()
    out = export_dxf(plan, R, tmp_path / "plan.dxf")
    doc = ezdxf.readfile(out)
    audit = doc.audit()
    assert not audit.errors and not audit.fixes
    layers = {e.dxf.layer for e in doc.modelspace()}
    assert {"A-WALL", "A-DOOR", "A-GLAZ", "A-ANNO-TEXT", "A-ANNO-DIMS", "A-AREA-BEDROOM"} <= layers


def test_custom_rules_change_layers_colours_and_limits(tmp_path):
    rules = load_rules(CUSTOM)
    plan = Plan.load(EXAMPLE)
    hits = rules_hit(plan, rules)
    assert ("min-area", "Bed 2") in hits        # 11.9 m² < the custom 12.0
    assert any(r == "adjacency" for r, _ in hits)  # Dress -> Master Bed now forbidden
    doc = ezdxf.readfile(export_dxf(plan, rules, tmp_path / "c.dxf"))
    assert doc.layers.get("STUDIO-WALLS").rgb == (20, 40, 90)
    assert doc.layers.get("A-AREA-BEDROOM").rgb == (255, 200, 220)
    assert "sq ft" in next(e for e in doc.modelspace().query("MTEXT[layer=='STUDIO-ROOM-TAGS']")).text


def test_session_refuses_export_with_errors(tmp_path):
    s = PlanSession(workdir=tmp_path)
    s.new_plan("bad")
    s.add_room("Tiny", "bedroom", 0, 0, 1500, 1500)
    assert s.export()["exported"] is False
    assert s.export(force=True)["exported"] is True


def test_mcp_server_over_stdio(tmp_path):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def run():
        env = dict(os.environ, FLOORPLAN_WORKDIR=str(tmp_path))
        params = StdioServerParameters(command=sys.executable, args=["-m", "floorplan.server"], env=env)
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                names = {t.name for t in (await s.list_tools()).tools}
                await s.call_tool("new_plan", {"name": "m"})
                added = await s.call_tool("add_room", {"name": "A", "type": "living", "x": 0, "y": 0, "width": 4000, "depth": 4000})
                dup = await s.call_tool("add_room", {"name": "A", "type": "living", "x": 0, "y": 0, "width": 1, "depth": 1})
                pic = await s.call_tool("preview", {})
                return names, added, dup, pic

    names, added, dup, pic = asyncio.run(run())
    assert {"add_room", "add_door", "add_window", "validate", "preview", "export"} <= names
    assert not added.is_error
    assert dup.is_error and "already exists" in dup.content[0].text
    assert any(c.type == "image" for c in pic.content)


# ---- 3D -----------------------------------------------------------------------------

def test_model3d_cuts_openings_and_respects_cut_height():
    from floorplan.model3d import build_model3d

    plan = Plan.load(EXAMPLE)
    full = build_model3d(plan, R)
    kinds = {p.kind for p in full.parts}
    assert {"wall", "wall_cut", "floor", "slab", "door", "glass"} <= kinds
    assert abs(full.bounds[1][2] - R["model3d"]["wall_height_mm"]) < 1
    assert len([p for p in full.parts if p.kind == "door"]) == sum(d.kind == "door" for d in plan.doors)
    cut = build_model3d(plan, R, cut_height=1400)
    assert abs(cut.bounds[1][2] - 1400) < 1


def test_glb_round_trips(tmp_path):
    import trimesh

    from floorplan.model3d import build_model3d
    from floorplan.render3d import export_glb

    scene = trimesh.load(export_glb(build_model3d(Plan.load(EXAMPLE), R), tmp_path / "m.glb"))
    assert len(scene.geometry) > 20
    lo, hi = scene.bounds
    below = max(R["model3d"]["slab_mm"], R["storeys"]["plinth_mm"])  # the ground slab, or the plinth under it
    assert abs((hi[1] - lo[1]) - (R["model3d"]["wall_height_mm"] + below) / 1000) < 0.01  # y is up, metres


def test_ifc_is_valid_and_complete(tmp_path):
    import ifcopenshell
    import ifcopenshell.geom
    import ifcopenshell.validate

    from floorplan.ifc_export import export_ifc

    plan = Plan.load(EXAMPLE)
    f = ifcopenshell.open(str(export_ifc(plan, R, tmp_path / "m.ifc")))
    log = ifcopenshell.validate.json_logger()
    ifcopenshell.validate.validate(f, log)
    assert log.statements == []
    assert len(f.by_type("IfcSpace")) == len(plan.rooms)
    assert len(f.by_type("IfcDoor")) == sum(d.kind == "door" for d in plan.doors)
    assert len(f.by_type("IfcWindow")) == len(plan.windows)
    assert all(w.FillsVoids for w in f.by_type("IfcWindow"))
    it = ifcopenshell.geom.iterator(ifcopenshell.geom.settings(), f)
    assert it.initialize()


def test_viewer_html_is_self_contained(tmp_path):
    import json
    import re

    from floorplan.viewer import export_html

    page = export_html(Plan.load(EXAMPLE), R, tmp_path / "v.html").read_text(encoding="utf-8")
    data = json.loads(re.search(r'<script type="application/json" id="model">(.*?)</script>', page, re.S).group(1))
    assert len(data["rooms"]) == 11 and data["parts"]
    assert len(re.search(r'id="three-src">(.*?)</script>', page, re.S).group(1)) > 500_000
    small = export_html(Plan.load(EXAMPLE), R, tmp_path / "s.html", inline_engine=False).read_text(encoding="utf-8")
    assert len(small) < 250_000  # the model and textures only: the ~600 KB 3D engine is not inlined


def test_3d_preview_png(tmp_path):
    from PIL import Image

    s = PlanSession(workdir=tmp_path)
    s.open_plan(str(EXAMPLE))
    img = Image.open(s.preview_3d("dollhouse", 1400))
    assert img.size == (1200, 900)
    assert len(img.convert("RGB").getcolors(maxcolors=1_000_000) or []) > 50  # actually drew something


# --- storeys and stairs -------------------------------------------------------------

HOUSE = ROOT / "examples" / "two-storey-house.json"


def test_stair_risers_and_u_layout():
    from floorplan.stairs import stair_geom

    p = Plan.load(HOUSE)
    g = stair_geom(p, p.stairs[0], R)
    assert g.risers == 17 and abs(g.riser - 3150 / 17) < 0.01  # 3000 wall + 150 slab, risers <= 190
    assert g.flights == [9, 8] and g.fits
    assert 550 <= g.comfort <= 700
    assert g.steps[-1].z == 16 * g.riser  # the last riser steps onto the floor above
    assert sum(s.landing for s in g.steps) == 1
    # the hole in the floor above is exactly the flights plus the half landing
    assert abs(g.footprint.area - (1000 * 2000 + 2000 * 1000 + 1000 * 1750)) < 1


def test_two_storey_example_validates_clean():
    assert [i for i in validate(Plan.load(HOUSE), R)] == []


def test_stair_rules_catch_problems():
    from floorplan.model import Stair

    p = Plan.load(HOUSE)
    p.stairs[0].shape = "straight"  # one flight of 17 risers: too many, and too long for the room
    hits = {r for r, _ in rules_hit(p)}
    assert {"stair-flight", "stair-fit"} <= hits
    p = Plan.load(HOUSE)
    p.doors.append(Door("DX", "Stair", "Hall", 900, position=0.6))  # opens onto flight 2
    assert ("stairwell", "Ground floor: DX") in rules_hit(p)
    p = Plan.load(HOUSE)
    p.rooms = [r for r in p.rooms if r.name != "Landing"]  # nothing to arrive on
    p.doors = [d for d in p.doors if "Landing" not in (d.room_a, d.room_b)]
    p.windows = [w for w in p.windows if w.room != "Landing"]
    assert {r for r, _ in rules_hit(p)} >= {"stair-arrival", "reachable"}
    p = Plan.load(HOUSE)
    p.stairs.append(Stair("ST2", "Landing", "N"))  # top storey: leads nowhere
    assert ("stair-top", "ST2") in rules_hit(p)
    p = Plan.load(HOUSE)
    p.doors.append(Door("DY", "Hall", "Lobby", 900))  # rooms on different storeys
    assert ("door-storeys", "DY") in rules_hit(p)


def test_two_storey_outputs(tmp_path):
    import ifcopenshell
    import ifcopenshell.validate
    import trimesh

    from floorplan.ifc_export import export_ifc
    from floorplan.model3d import build_model3d
    from floorplan.render3d import export_glb

    p = Plan.load(HOUSE)
    doc = ezdxf.readfile(export_dxf(p, R, tmp_path / "h.dxf"))
    assert len(doc.audit().errors) == 0
    floors = [b.name for b in doc.blocks if b.name.startswith("FLOOR-")]
    assert len(floors) == 2 and len(list(doc.modelspace().query("INSERT"))) == 2
    assert any(e.dxf.layer == "A-FLOR-STRS" for e in doc.blocks[floors[0]])

    m = build_model3d(p, R)
    assert {s["elevation"] for s in m.storeys} == {0, 3150} and m.top == 6150
    assert {"stair", "rail", "guard"} <= {pt.kind for pt in m.parts}
    from floorplan.stairs import stair_geoms

    g = stair_geoms(p, R)[0]
    stair = next(pt.mesh for pt in m.parts if pt.kind == "stair")
    # one solid: its volume is exactly the steps', so no faces are doubled up inside it
    assert abs(stair.volume - sum(st.poly.area * st.z for st in g.steps)) < 1e3
    assert len(g.balusters()) == 15 and len(g.newels()) == 4 and g.guard()
    from floorplan.viewer import model_json

    mj = model_json(p, R)
    assert len(mj["stair_grids"]) == 1 and not any(pt["kind"] == "stair" for pt in mj["parts"])
    slabs = {pt.storey: pt.mesh.volume for pt in m.parts if pt.kind == "slab"}
    assert abs((slabs[0] - slabs[1]) / 150 - 5.75e6) < 1e4  # the stairwell hole, in mm²
    cut = build_model3d(p, R, cut_height=3150 + 1400)
    assert cut.label_storey() == 1 and cut.top <= 4550 + 1
    assert len(trimesh.load(export_glb(m, tmp_path / "h.glb")).geometry) == len(m.parts)

    f = ifcopenshell.open(str(export_ifc(p, R, tmp_path / "h.ifc")))
    log = ifcopenshell.validate.json_logger()
    ifcopenshell.validate.validate(f, log)
    assert log.statements == []
    assert sorted(s.Elevation for s in f.by_type("IfcBuildingStorey")) == [0.0, 3.15]
    assert len(f.by_type("IfcStair")) == 1 and len(f.by_type("IfcStairFlight")) == 2


def test_session_storeys_and_stairs(tmp_path):
    import shutil

    s = PlanSession(workdir=tmp_path)
    s.open_plan(str(shutil.copy(HOUSE, tmp_path / "house.json")))  # edits autosave, so work on a copy
    assert [st["name"] for st in s.describe()["storeys"]] == ["Ground floor", "First floor"]
    out = s.update_item("ST1", width=1200)
    assert out["stair"]["width_mm"] == 1200 and not out["stair"]["fits"]  # two 1200 flights need 2400; room is 2228 clear
    s.update_item("ST1", width=1000)
    s.update_room("Stair", new_name="Stairs")
    assert s.plan.stairs[0].room == "Stairs"
    assert s.check()["ok"]
    try:
        s.add_room("Attic", "store", 0, 0, 1000, 1000, storey=5)
        raise AssertionError("storey 5 should not exist")
    except ValueError:
        pass
    assert s.add_storey("Roof")["storey"] == 2
    assert s.preview_3d("dollhouse", 1400, storey="First floor").exists()


# --- importing 2D drawings ----------------------------------------------------------


def _same_rooms(orig, imported, tol=1.0):
    ox, oy = min(r.x for r in orig.rooms), min(r.y for r in orig.rooms)
    for r in orig.rooms:
        m = imported.room(r.name)
        assert m.storey == r.storey, r.name
        assert max(abs(m.x - 1000 - (r.x - ox)), abs(m.y - 1000 - (r.y - oy)), abs(m.w - r.w), abs(m.h - r.h)) <= tol, r.name


def test_import_round_trips_our_own_dxf(tmp_path):
    from floorplan.importer import import_dxf

    for name in ("two-bed-flat", "two-storey-house"):
        orig = Plan.load(ROOT / "examples" / f"{name}.json")
        dxf = export_dxf(orig, R, tmp_path / f"{name}.dxf")
        plan, report = import_dxf(dxf, R)
        assert len(plan.rooms) == len(orig.rooms) and not report["skipped"]
        _same_rooms(orig, plan)


def test_import_architect_style_dxf(tmp_path):
    import copy

    sys.path.insert(0, str(ROOT / "tests"))
    import architect_dxf as A

    from floorplan.importer import import_dxf

    rules = copy.deepcopy(R)
    rules["walls"]["exterior_mm"] = A.WALL  # the drawing's walls are all 150 mm
    plan, report = import_dxf(A.write(tmp_path / "a.dxf"), rules)
    assert report["units"].startswith("cm (guessed")
    assert "inside faces" in report["wall_lines"] and report["typical_wall_gap_mm"] == A.WALL
    reasons = {s["reason"] for s in report["skipped"]}
    assert "building, plot or sheet outline" in reasons and "looks like furniture or a fixture" in reasons
    got = {r.name: (r.x - 1000, r.y - 1000, r.x2 - 1000, r.y2 - 1000) for r in plan.rooms}
    assert got["Kitchen"] == A.TRUTH["Kitchen"][0] and got["Master Bedroom"] == A.TRUTH["Master Bedroom"][0]
    assert {plan.room(n).type for n in ("Living / Dining (1)", "Living / Dining (2)")} == {"living"}
    # the L-shaped living room comes back as two parts joined by an opening, covering the same area
    parts = [v for k, v in got.items() if k.startswith("Living")]
    assert sum((x2 - x1) * (y2 - y1) for x1, y1, x2, y2 in parts) == 5000 * 4000 + 2500 * 2500
    assert [(d.kind, {d.room_a, d.room_b}) for d in plan.doors] == [("opening", {"Living / Dining (1)", "Living / Dining (2)"})]
    assert not {i.rule for i in validate(plan, rules)} & {"overlap", "geometry", "jamb", "fit"}


def test_session_import_and_open_3d(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOORPLAN_NO_BROWSER", "1")
    s = PlanSession(workdir=tmp_path)
    out = s.open_plan(str(ROOT / "examples" / "two-storey-house.dxf"))  # a .dxf path imports
    assert len(out["rooms"]) == 14 and out["storeys"] == ["Ground floor", "First floor"]
    v = s.open_3d()
    assert Path(v["file"]).exists() and v["opened_in_browser"] is False
