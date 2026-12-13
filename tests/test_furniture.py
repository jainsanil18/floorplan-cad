"""Furniture: read from a drawing, kept in the plan, drawn in 2D and DXF, built in 3D and IFC, edited by Claude."""

import json

import pytest

from floorplan.export import build_dxf
from floorplan.furniture import KINDS, close_against_room, guess_kind, turn
from floorplan.importer import import_dxf
from floorplan.model import Plan
from floorplan.model3d import build_model3d
from floorplan.rules import load_rules
from floorplan.session import PlanSession
from floorplan.validate import validate
from floorplan.viewer import model_json


@pytest.fixture
def drawing(tmp_path):
    from tests.wall_dxf import make

    return make(tmp_path / "walls.dxf")


def test_furniture_comes_in_from_the_drawing(drawing):
    R = load_rules(user=False)
    plan, rep = import_dxf(drawing, R)
    assert rep["furniture"]["pieces"] == 7
    got = {(f.room, f.kind) for f in plan.furniture}
    assert got == {("Living", "sofa"), ("Bedroom", "bed"), ("Toilet", "wc"), ("Kitchen", "counter"),
                   ("Dining", "dining_table"), ("Dining", "chair")}
    by = {f.kind: f for f in plan.furniture}
    assert by["sofa"].facing == "N" and (by["sofa"].w, by["sofa"].d) == pytest.approx((2000, 900), abs=1)
    assert by["bed"].facing == "S" and by["wc"].facing == "S"  # backs to the north walls
    assert sorted(f.facing for f in plan.furniture if f.kind == "chair") == ["N", "S"]  # both face the table
    assert by["bed"].outline and by["bed"].x == pytest.approx(150 - 115 + 900, abs=60)  # from the inside face
    # the counter was only its front line: the walls close it into an L about 485 mm deep
    counter = by["counter"]
    assert counter.shape and counter.w > 2500 and counter.d > 3500
    from shapely.geometry import Polygon
    ring = Polygon(counter.shape)
    assert 400 < 2 * ring.area / ring.length < 600
    assert not [i for i in validate(plan, R) if i.rule.startswith("furniture")]


def test_furniture_in_2d_dxf_3d_ifc_and_viewer(drawing, tmp_path):
    R = load_rules(user=False)
    plan, _ = import_dxf(drawing, R)
    plan = Plan.from_dict(json.loads(json.dumps(plan.to_dict())))  # survives a save and load
    assert len(plan.furniture) == 7 and plan.furniture[0].outline
    doc = build_dxf(plan, R)
    assert len(doc.modelspace().query('LWPOLYLINE[layer=="A-FURN"]')) >= 7
    m = build_model3d(plan, R)
    kinds = {p.kind for p in m.parts}
    assert {"furniture", "upholstery", "fixture"} <= kinds
    sofa = [p for p in m.parts if p.kind == "upholstery" and p.room == "Living"][0]
    assert sofa.mesh.bounds[1][2] == pytest.approx(15 + 800, abs=1)  # on the floor finish, sofa height
    assert sofa.material == "beige_fabric"
    cut = build_model3d(plan, R, cut_height=600)  # a dollhouse cut trims tall pieces like the walls
    assert max(p.mesh.bounds[1][2] for p in cut.parts if p.kind in ("furniture", "upholstery")) <= 600.5
    assert {p["kind"] for p in model_json(plan, R)["parts"]} >= {"furniture", "fixture"}
    from floorplan.ifc_export import export_ifc

    f = export_ifc(plan, R, tmp_path / "h.ifc")
    import ifcopenshell

    ifc = ifcopenshell.open(str(f))
    assert len(ifc.by_type("IfcFurniture")) == 6 and ifc.by_type("IfcSanitaryTerminal")[0].PredefinedType == "TOILETPAN"


def test_claude_can_add_move_turn_and_remove_furniture(tmp_path):
    s = PlanSession(workdir=tmp_path)
    s.new_plan("Flat")
    s.add_room("Bedroom", "bedroom", 0, 0, 4000, 4000)
    s.add_room("Hall", "corridor", 0, 4000, 4000, 1500)
    s.add_door("Bedroom", "Hall", position=0.5)
    s.add_door("Hall", "outside", side="N")
    out = s.add_furniture("Bedroom", "bed", against="W")
    bed = s._furniture(out["id"])
    assert bed.facing == "E" and (bed.w, bed.d) == (2000, 1800)  # turned: its length runs east-west
    assert bed.x == pytest.approx(1000) and bed.y == pytest.approx((4000 - 115 - 57.5) / 2, abs=1)
    s.update_furniture(bed.id, facing="N")
    assert (bed.w, bed.d) == (1800, 2000)
    # a wardrobe right in front of the door warns, and moving it clears the warning
    w = s.add_furniture("Bedroom", "wardrobe", against="N", position=0.5)["id"]
    assert any(i.rule == "furniture-door" for i in validate(s.plan, s.rules))
    s.update_furniture(w, against="E")
    assert not any(i.rule.startswith("furniture") for i in validate(s.plan, s.rules))
    s.update_item(w, x=5000)  # through the wall
    assert any(i.rule == "furniture-outside" for i in validate(s.plan, s.rules))
    assert [f["kind"] for f in s.describe()["furniture"]] == ["bed", "wardrobe"]
    s.update_room("Bedroom", new_name="Master")
    assert {f.room for f in s.plan.furniture} == {"Master"}
    s.remove_item(w)
    assert len(s.plan.furniture) == 1
    s.remove_room("Master")
    assert s.plan.furniture == []
    with pytest.raises(ValueError):
        s.add_furniture("Hall", "spaceship")


def test_turning_keeps_the_drawings_lines():
    pts = [(100, 0), (0, 50)]
    assert turn(pts, "N", "W") == [(0, 100), (-50, 0)]
    assert turn(turn(pts, "N", "E"), "E", "N") == [(100.0, 0.0), (0.0, 50.0)]


def test_kind_guesses():
    assert guess_kind("BED", 3100, 2000, "bedroom", 0.7) == "bed"
    assert guess_kind("thyyu", 610, 380, "toilet", 0.6) == "wc"
    assert guess_kind("x", 2400, 600, "kitchen", 1) == "counter"
    assert guess_kind("x", 2000, 900, "living", 1) == "sofa"
    assert guess_kind("x", 600, 450, "dining", 1) == "chair"
    assert guess_kind("x", 1800, 600, "bedroom", 1) == "wardrobe"
    assert set(KINDS) >= {"bed", "sofa", "wc", "counter", "wardrobe", "dining_table"}
    # a front line that stops a few mm short of the walls still closes into a counter
    shape = close_against_room([[(0, 600), (2995, 600)]], (0, 0, 3000, 3000))
    assert shape is not None and shape.area == pytest.approx(600 * 3000, rel=0.01)


def test_furniture_tools(studio, drawing):
    import asyncio

    from floorplan import server

    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert {"add_furniture", "update_furniture"} <= names
    server.import_dxf(str(drawing))
    out = json.loads(server.add_furniture("Bedroom", "wardrobe", against="E"))
    assert out["furniture"]["kind"] == "wardrobe" and out["furniture"]["facing"] == "W"
    json.loads(server.update_furniture(out["id"], kind="storage", label="Chest of drawers"))
    plan = json.loads(server.get_plan())
    assert {"kind": "storage", "label": "Chest of drawers"}.items() <= plan["furniture"][-1].items()
    assert len(plan["furniture"]) == 8
    json.loads(server.remove_item(out["id"]))
    assert len(json.loads(server.get_plan())["furniture"]) == 7
