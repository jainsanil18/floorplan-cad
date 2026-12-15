"""Door and window styles and sizes, rooms that aren't rectangles, and furniture of the user's own."""

import json

import ezdxf
import ifcopenshell
import pytest
from PIL import Image

from floorplan import furniture as FU
from floorplan.export import export_dxf
from floorplan.geometry2d import door_leaves
from floorplan.ifc_export import export_ifc
from floorplan.model import all_openings, clear_poly, door_height, wall_segments, window_span
from floorplan.model3d import build_model3d
from floorplan.render3d import export_glb


def _j(x):
    return json.loads(x) if isinstance(x, str) else x


def _errors(server, kind=None):
    v = _j(server.validate())
    return [e for e in v["errors"] if kind is None or e["rule"] == kind]


# ---- doors and windows ------------------------------------------------------------------------------

def _flat(server):
    server.new_plan("Styles test")
    server.add_room("Living", "living", 0, 0, 5000, 4000)
    server.add_room("Bed", "bedroom", 5000, 0, 4000, 4000)
    server.add_door("Living", "outside", side="S", style="double", width=1400)
    server.add_door("Bed", "Living", style="sliding", width=1200)
    server.add_window("Living", "W", width=1800, style="sliding")
    server.add_window("Living", "N", width=1500, style="french")
    server.add_window("Bed", "E", style="ventilator")
    server.add_window("Bed", "N", width=1200, sill=1100, height=1000)
    return server.S.plan, server.S.rules


def test_door_and_window_styles_and_sizes(studio, tmp_path):
    from floorplan import server

    plan, R = _flat(server)
    assert _errors(server) == []
    door_h = R["model3d"]["door_height_mm"]
    d1, d2 = plan.doors
    w_slide, w_french, w_vent, w_own = plan.windows
    assert door_height(d1, R) == door_h
    assert window_span(w_french, R) == (0, door_h)  # a French window reaches the floor
    assert window_span(w_vent, R) == (door_h - 450, door_h) and w_vent.width == 600
    assert window_span(w_own, R) == (1100, 2100)

    ops = {o.id: o for o in all_openings(plan)[0]}
    t = R["walls"]["exterior_mm"]
    assert len(door_leaves(plan, ops["D1"], t)) == 2 and door_leaves(plan, ops["D2"], R["walls"]["interior_mm"]) == []

    m = build_model3d(plan, R)
    frames = [p for p in m.parts if p.kind == "frame"]
    assert frames and all(p.material is None for p in frames)  # a frame is a plain colour, not a texture
    doors = [p for p in m.parts if p.kind == "door"]
    assert doors  # the double door's two leaves and the sliding door's panels
    # the French window's opening runs from the floor: no wall piece under it
    x0, x1 = ops["W2"].start, ops["W2"].end
    for p in m.parts:
        if p.kind in ("wall", "wall_cut"):
            lo, hi = p.mesh.bounds
            assert not (lo[0] > x0 + 1 and hi[0] < x1 - 1 and lo[1] > 3900 and hi[2] < 50)

    dxf = export_dxf(plan, R, tmp_path / "s.dxf")
    arcs = [e for e in ezdxf.readfile(dxf).modelspace() if e.dxftype() == "ARC"]
    assert len(arcs) == 2  # the double door's two swings; the sliding door has none

    f = ifcopenshell.open(str(export_ifc(plan, R, tmp_path / "s.ifc")))
    assert sorted(d.OperationType for d in f.by_type("IfcDoor")) == ["DOUBLE_DOOR_SINGLE_SWING", "SLIDING_TO_LEFT"]
    heights = sorted(round(w.OverallHeight * 1000) for w in f.by_type("IfcWindow"))  # IFC is in metres
    assert heights == sorted(round(window_span(w, R)[1] - window_span(w, R)[0]) for w in plan.windows)


def test_bad_opening_sizes_and_styles(studio):
    from floorplan import server

    _flat(server)
    with pytest.raises(Exception, match="style"):
        server.add_door("Bed", "outside", side="E", style="revolving")
    with pytest.raises(Exception, match="style"):
        server.update_item("W1", style="double")  # a door style on a window
    server.update_item("D1", height=9000)
    assert [e["where"] for e in _errors(server, "opening")] == ["D1"]
    server.update_item("D1", height=0)  # 0 = back to the rules' height
    server.update_item("W4", sill=2500)
    assert [e["where"] for e in _errors(server, "opening")] == ["W4"]


# ---- rooms that aren't rectangles ---------------------------------------------------------------------

def _l_house(server):
    server.new_plan("L test")
    server.add_room("Living", "living", 0, 0, 6500, 4000)
    out = _j(server.extend_room("Living", 0, 4000, 3000, 3000))
    server.add_room("Bed", "bedroom", 3000, 4000, 3500, 3500)
    server.extend_room("Living", 0, 7000, 1500, 500)
    server.add_door("Living", "outside", side="S", width=1000)
    server.add_door("Bed", "Living")
    server.add_window("Living", "W", width=1500, part=1)
    server.add_window("Living", "E", width=1500)
    server.add_window("Bed", "N", width=1500)
    return out


def test_an_l_shaped_room(studio, tmp_path):
    from floorplan import server

    out = _l_house(server)
    assert out["part"] == 1
    plan, R = server.S.plan, server.S.rules
    assert _errors(server) == []
    living = plan.room("Living")
    # no wall where the room's own parts meet (y = 4000, x 0..3000), a wall where it meets Bed (x 3000..6500)
    on_line = [s for s in wall_segments(plan) if s.orient == "H" and abs(s.coord - 4000) < 1]
    assert [(s.start, s.end, s.rooms) for s in on_line] == [(3000, 6500, ("Bed", "Living"))]
    floor = clear_poly(plan, living, R)
    assert floor.geom_type == "Polygon" and 32 < floor.area / 1e6 < 34
    desc = _j(server.get_plan())
    room = next(r for r in desc["rooms"] if r["name"] == "Living")
    assert room["clear_area_m2"] == pytest.approx(floor.area / 1e6, abs=0.01) and len(room["parts"]) == 2
    w1 = next(o for o in all_openings(plan)[0] if o.id == "W1")
    assert w1.orient == "V" and w1.coord == 0 and 4000 <= w1.start < w1.end <= 7000  # on part 1's west wall

    m = build_model3d(plan, R)
    assert any(p.kind == "floor" and p.room == "Living" for p in m.parts)
    export_glb(m, tmp_path / "l.glb")
    assert export_dxf(plan, R, tmp_path / "l.dxf").exists()
    f = ifcopenshell.open(str(export_ifc(plan, R, tmp_path / "l.ifc")))
    space = next(s for s in f.by_type("IfcSpace") if s.Name == "Living")
    solid = space.Representation.Representations[0].Items[0]
    assert len(solid.SweptArea.OuterCurve.Points.CoordList) >= 6  # an L outline, not a box

    # moving the room moves its parts; taking a part off takes its window with it
    server.update_room("Living", x=500)
    assert living.parts[0][0] == 500
    server.update_room("Living", x=0)
    server.remove_room_part("Living", 1)
    assert len(living.parts) == 1 and "W1" not in {w.id for w in plan.windows}


def test_room_parts_are_checked(studio):
    from floorplan import server

    _l_house(server)
    with pytest.raises(Exception, match="overlaps Living itself"):
        server.extend_room("Living", 1000, 1000, 1000, 1000)
    with pytest.raises(Exception, match="doesn't share an edge"):
        server.extend_room("Living", 9000, 9000, 1000, 1000)
    with pytest.raises(Exception, match="no part 5"):
        server.add_window("Living", "N", part=5)
    with pytest.raises(Exception, match="part 0 is the room itself"):
        server.remove_room_part("Living", 9)
    server.add_room("Shed", "store", 3000, 7500, 1500, 1500)
    server.S.plan.room("Shed").parts.append([1000, 7000, 2500, 500])  # reaching into Living's alcove
    assert any("Shed" in e["where"] for e in _errors(server, "overlap"))


# ---- furniture of the user's own ----------------------------------------------------------------------

POOJA = {"name": "Pooja unit", "width": 900, "depth": 450, "height": 1800,
         "parts": [{"shape": "box", "u": 0, "v": 0, "z": 0, "w": 1, "d": 1, "h": 0.45},
                   {"shape": "box", "u": 0.05, "v": 0, "z": 0.45, "w": 0.9, "d": 0.5, "h": 0.5},
                   {"shape": "cylinder", "u": 0.4, "v": 0.6, "z": 0.45, "w": 0.2, "d": 0.2, "h": 0.1}],
         "lines": [[[0, 0.5], [1, 0.5]]]}


def test_furniture_of_the_users_own(studio, tmp_path):
    from floorplan import server

    _flat(server)
    pic, info = server.add_furniture_kind(**POOJA, scope="rules_file")
    info = json.loads(info)
    assert info["kind"] == "pooja_unit" and info["parts"] == 3 and Image.open(pic.path).size[0] > 100
    kinds = _j(server.list_furniture_kinds())
    assert kinds["pooja_unit"]["own"] and "sofa" in kinds
    server.add_furniture("Living", "pooja_unit", against="W")
    plan, R = server.S.plan, server.S.rules
    f = plan.furniture[0]
    assert FU.footprint_poly(plan, R, f).area == pytest.approx(900 * 450, rel=0.01)
    assert len(FU.plan_lines(plan, R, f)) >= 4  # outline, parts and the extra line
    m = build_model3d(plan, R)
    piece = [p for p in m.parts if p.kind == "furniture" and "pooja" in p.name.lower()]
    lo, hi = piece[0].mesh.bounds
    assert hi[2] - lo[2] == pytest.approx(1800 * 0.95, abs=1)  # its tallest part reaches 0.45 + 0.5 of its height
    export_glb(m, tmp_path / "f.glb")
    assert export_dxf(plan, R, tmp_path / "f.dxf").exists()
    assert not [w for w in _j(server.validate())["warnings"] if w["rule"].startswith("furniture")]

    out = _j(server.remove_furniture_kind("pooja_unit", scope="rules_file"))
    assert out["reset"] and "pooja_unit" not in _j(server.list_furniture_kinds())
    build_model3d(server.S.plan, server.S.rules)  # a placed piece of a removed kind still builds, as a block


@pytest.mark.parametrize("change, message", [
    ({"name": "sofa"}, "built-in"),
    ({"width": 10}, "between"),
    ({"parts": [{"shape": "box", "u": 0.8, "v": 0, "z": 0, "w": 0.5, "d": 1, "h": 1}]}, "inside the piece"),
    ({"parts": [{"shape": "cone", "u": 0, "v": 0, "z": 0, "w": 1, "d": 1, "h": 1}]}, "box or cylinder"),
    ({"slot": "glass"}, "slot"),
])
def test_bad_furniture_kinds_are_refused(studio, change, message):
    from floorplan import server

    server.new_plan("Kinds test")
    with pytest.raises(Exception, match=message):
        server.add_furniture_kind(**{**POOJA, **change}, scope="rules_file")
