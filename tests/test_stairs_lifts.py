"""Winders, spiral stairs, ramps and lifts: their geometry, 3D solids, drawings, IFC and checks."""

import json

import pytest

from floorplan.model3d import build_model3d
from floorplan.stairs import stair_geoms


def _j(x):
    return json.loads(x) if isinstance(x, str) else x


def _duplex(server, w=2800, d=5000):
    server.new_plan("Stairs test")
    server.add_room("Living", "living", 0, 0, 6000, 5000)
    server.add_room("Stair", "staircase", 6000, 0, w, d)
    server.add_door("Living", "outside", side="S")
    server.add_door("Stair", "Living", position=0.2)
    server.add_window("Living", "W", width=2000)
    server.add_storey("First floor")
    server.add_room("Bed", "bedroom", 0, 0, 6000, 5000, storey=1)
    server.add_room("Landing", "staircase", 6000, 0, w, d, storey=1)
    server.add_door("Bed", "Landing", position=0.8)
    server.add_window("Bed", "S", width=2000)
    return server.S


def _stair_mesh(S):
    return next(p.mesh for p in build_model3d(S.plan, S.rules).parts if p.kind == "stair")


@pytest.mark.parametrize("shape,turn", [("L", 3), ("U", 6)])
def test_winders_turn_on_tapered_steps(studio, shape, turn):
    from floorplan import server

    S = _duplex(server)
    plain = _j(server.add_stair("Stair", direction="N", shape=shape))["stair"]
    server.remove_item("ST1")
    out = _j(server.add_stair("Stair", direction="N", shape=shape, winders=True))["stair"]
    f1, k, f2 = out["flights"]  # risers before the turn, winders, risers after it (the last one onto the floor above)
    assert out["winders"] and k == turn and f1 + (k - 1) + f2 == out["risers"]
    assert out["needs_clear_mm"][0] < plain["needs_clear_mm"][0]  # winders need less room than a landing
    g = stair_geoms(S.plan, S.rules)[0]
    zs = [st.z for st in g.steps]
    assert zs == sorted(zs) and len(set(zs)) == len(zs) == out["risers"] - 1 and not any(st.landing for st in g.steps)
    tapered = [st for st in g.steps if len(st.poly.exterior.coords) != 5 or abs(st.poly.area - st.poly.envelope.area) > 1]
    assert len(tapered) >= turn - 1
    m = _stair_mesh(S)
    assert m.is_watertight and m.volume > 0  # one closed solid: sections cut it cleanly
    with pytest.raises(Exception, match="winders"):
        server.add_stair("Stair", direction="N", shape="straight", winders=True)


def test_spiral_stair(studio, tmp_path):
    from floorplan import server
    from floorplan.export import export_dxf

    S = _duplex(server, 2400, 2400)
    out = _j(server.add_stair("Stair", direction="N", shape="spiral"))
    st = out["stair"]
    assert st["shape"] == "spiral" and st["fits"] and st["headroom_mm"] > 2000
    assert not [e for e in out["first_errors"] if "ST1" in str(e)]
    g = stair_geoms(S.plan, S.rules)[0]
    assert g.solid == "treads" and g.column is not None
    cx, cy = g.centre
    first = g.steps[0].poly.centroid
    assert first.x > cx  # walking north anticlockwise, you start on the east side
    m = _stair_mesh(S)
    assert m.bounds[1][2] >= g.floor_to_floor - 1  # the column reaches the floor above
    import ezdxf

    doc = ezdxf.readfile(export_dxf(S.plan, S.rules, tmp_path / "s.dxf"))
    assert any(e.dxftype() == "CIRCLE" for b in doc.blocks for e in b) or doc.modelspace().query("CIRCLE")
    f = _j(server.export_3d(format="ifc", force=True))["file"]
    assert "SPIRAL_STAIR" in open(f, encoding="utf-8", errors="ignore").read()
    server.update_item("ST1", tread=150)  # treads too short: the step formula and a tight spiral
    assert any("ST1" in str(e) for e in _j(server.validate())["errors"])


def test_ramp_slopes_to_the_entrance(studio):
    from floorplan import server

    S = _duplex(server)
    out = _j(server.add_element(kind="ramp", x=3000, y=-2815))["added"][0]
    assert out["rect"] == [2400.0, -5515.0, 1200.0, 5400.0]
    part = next(p for p in build_model3d(S.plan, S.rules).parts if "ramp RA1" in p.name)
    (x0, y0, z0), (x1, y1, z1) = part.mesh.bounds
    assert z0 == pytest.approx(-450) and z1 == pytest.approx(0, abs=1)  # from the ground up to the floor
    assert not [e for e in _j(server.validate())["errors"] if "RA1" in str(e)]
    server.update_item("RA1", rect=[2400, -3115, 1200, 3000])  # 450 in 3 m: 1 in 6.7
    assert any("ramp-slope" in str(e) for e in _j(server.validate())["errors"])
    f = _j(server.export_3d(format="ifc", force=True))["file"]
    assert "IFCRAMP" in open(f, encoding="utf-8", errors="ignore").read().upper()


def test_lift_shaft_through_the_storeys(studio, tmp_path):
    import ezdxf

    from floorplan import server
    from floorplan.export import export_dxf

    S = _duplex(server)
    server.add_element(kind="lift", x=1100, y=3900)
    m = build_model3d(S.plan, S.rules)
    lift = next(p for p in m.parts if "lift LF1" in p.name)
    top = 3150 + 3000 + 1200  # the top storey's walls and the overrun
    assert lift.mesh.bounds[1][2] == pytest.approx(top, abs=1)
    slab = next(p for p in m.parts if p.kind == "slab" and p.storey == 1)
    from shapely.geometry import Point, Polygon
    tops = [Polygon(t[:, :2]) for t, n in zip(slab.mesh.triangles, slab.mesh.face_normals) if n[2] > 0.9]
    assert not any(t.buffer(-1).contains(Point(1100, 3900)) for t in tops)  # a hole for the shaft
    doc = ezdxf.readfile(export_dxf(S.plan, S.rules, tmp_path / "l.dxf"))
    texts = [t.plain_text() for b in doc.blocks for t in b if t.dxftype() == "MTEXT"]
    assert texts.count("LIFT") == 2  # drawn on both storeys
    assert "ELEVATOR" in open(_j(server.export_3d(format="ifc", force=True))["file"], encoding="utf-8", errors="ignore").read()
