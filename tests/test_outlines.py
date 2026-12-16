"""Rooms of any outline: slanting walls, bays and curves, through the checks, the drawing, 3D and IFC."""

import json
import math

import pytest

from floorplan.geometry2d import polys, wall_geometry
from floorplan.lines import bulge_points, classify
from floorplan.model import all_openings, clear_area_m2, wall_segments


def _j(x):
    return json.loads(x) if isinstance(x, str) else x


def _bay_and_curve(server):
    server.new_plan("Bay and curve")
    server.add_room("Living", "living", outline=[[0, 0, 0.3], [6000, 0], [6000, 5000], [0, 5000]])
    server.add_room("Dining", "dining", outline=[[6000, 0], [9000, 0], [10000, 1500], [10000, 3500], [9000, 5000], [6000, 5000]])
    server.add_room("Hall", "corridor", 0, 5000, 10000, 1500)
    server.add_door("Living", "Dining")
    server.add_door("Hall", "Living", position=0.2)
    server.add_door("Hall", "outside", side="N")
    server.add_door("Dining", "Hall", position=0.3)
    server.add_window("Living", "S", width=3000)
    server.add_window("Dining", "NE", width=1200)
    server.add_window("Dining", "SE", width=1200)
    server.add_window("Dining", "E", width=1500)
    server.add_window("Living", "W", width=1500)
    return server.S


def test_line_frames():
    o, ang, c, a, b = classify((10000, 1500), (9000, 0))
    assert o == "A" and 0 < ang < 180
    assert classify((0, 5), (7, 5))[0] == "H" and classify((3, 0), (3, 9))[0] == "V"
    pts = bulge_points((0, 0), (2000, 0), 1.0)  # a half circle, bowing right of the way it runs (south here)
    assert all(math.hypot(x - 1000, y) == pytest.approx(1000, abs=0.5) for x, y in pts) and min(y for _, y in pts) < -900


def test_slanting_and_curved_rooms_check_clean(studio):
    from floorplan import server

    S = _bay_and_curve(server)
    v = _j(server.validate())
    assert v["errors"] == [] and v["warnings"] == []
    segs = wall_segments(S.plan)
    assert any(s.orient == "A" and s.exterior for s in segs)
    shared = [s for s in segs if len(s.rooms) == 2 and set(s.rooms) == {"Living", "Dining"}]
    assert shared and shared[0].end - shared[0].start == pytest.approx(5000)  # one wall between them, not two
    living = S.plan.room("Living")
    assert living.poly().area > 6000 * 5000  # the bow adds floor
    assert clear_area_m2(S.plan, living, S.rules) == pytest.approx(31.7, abs=0.1)
    rooms = {r["name"]: r for r in _j(server.get_plan())["rooms"]}
    assert rooms["Living"]["walls"][0]["curved"] and rooms["Dining"]["outline"][2] == [10000.0, 1500.0]


def test_windows_follow_slants_and_curves(studio):
    from floorplan import server

    S = _bay_and_curve(server)
    ops, problems = all_openings(S.plan)
    assert not problems
    w1 = [o for o in ops if o.id == "W1"]
    assert len(w1) > 3 and all(o.run_len > 0 for o in w1)  # a pane per facet, round the curve
    assert sum(o.end - o.start for o in w1) == pytest.approx(3000, abs=1)
    ne = next(o for o in ops if o.id == "W2")
    assert ne.orient == "A" and ne.into in (1, -1)
    geo = wall_geometry(S.plan, S.rules)
    assert min(p.area for p in polys(geo.cut)) > 50_000  # no slivers of wall left between the panes
    with pytest.raises(Exception, match="straight wall"):
        server.add_door("Living", "outside", side="S")
    with pytest.raises(Exception, match="N, S, E or W"):
        server.add_window("Hall", "NE")  # a rectangle's sides are N, S, E and W
    server.add_window("Living", "S", width=6200, position=0.5)  # the curve is 6355 mm round: too little for its jambs
    assert any(e["rule"] == "jamb" and "curved wall" in e["message"] for e in _j(server.validate())["errors"])


def test_outline_rooms_draw_and_model(studio, tmp_path):
    import ezdxf

    from floorplan.export import export_dxf
    from floorplan.model3d import build_model3d

    from floorplan import server

    S = _bay_and_curve(server)
    doc = ezdxf.readfile(export_dxf(S.plan, S.rules, tmp_path / "b.dxf"))
    texts = [t.plain_text() for b in doc.blocks for t in b if t.dxftype() == "MTEXT"] + \
            [t.plain_text() for t in doc.modelspace().query("MTEXT")]
    assert any(t.startswith("R ") for t in texts)  # the curve's radius
    dims = [d for b in doc.blocks for d in b if d.dxftype() == "DIMENSION"] + list(doc.modelspace().query("DIMENSION"))
    assert any(abs(d.get_measurement() - math.hypot(1000, 1500)) < 1 for d in dims)  # the bay's slanting sides
    m = build_model3d(S.plan, S.rules)
    glass = [p for p in m.parts if p.name.startswith("window W2")]
    gx, gy = glass[0].mesh.centroid[:2]
    assert 9300 < gx < 9800 and 3900 < gy < 4700  # on the NE slant, not off in the air
    for p in m.parts:
        if p.kind == "wall":
            assert p.mesh.is_volume or p.mesh.volume > 0
    f = _j(server.export_3d(format="ifc", force=True))["file"]
    text = open(f, encoding="utf-8", errors="ignore").read()
    assert "pane 2 of" in text and text.count("IFCSPACE(") == 3


def test_outline_edits(studio):
    from floorplan import server

    S = _bay_and_curve(server)
    server.update_room("Dining", x=6100)  # moving it moves its outline
    assert S.plan.room("Dining").outline[0][:2] == [6100.0, 0.0]
    server.update_room("Dining", outline=[[6000, 0], [10000, 0], [10000, 5000], [6000, 5000]])
    assert S.plan.room("Dining").w == 4000
    with pytest.raises(Exception, match="outline"):
        server.update_room("Dining", width=5000)
    with pytest.raises(Exception, match="outline"):
        server.extend_room("Dining", 10000, 0, 1000, 1000)
    with pytest.raises(Exception, match="crosses itself"):
        server.add_room("Bow", "bedroom", outline=[[0, 10000], [3000, 13000], [3000, 10000], [0, 13000]])
    server.add_room("Clash", "bedroom", outline=[[5000, 1000], [7000, 1000], [7000, 3000]])
    assert any(e["rule"] == "overlap" for e in _j(server.validate())["errors"])
