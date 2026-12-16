"""Pitched roofs: gable, hip and shed over rectangles, L shapes and outlines, in 3D, drawings, IFC and checks."""

import json
import math

import pytest

from floorplan.model3d import build_model3d
from floorplan.roof import roof_geom


def _j(x):
    return json.loads(x) if isinstance(x, str) else x


def _rect(server, w=9000, d=6000):
    server.new_plan("Roof test")
    server.add_room("Living", "living", 0, 0, w, d)
    server.add_door("Living", "outside", side="S")
    server.add_window("Living", "S", width=2400, position=0.25)
    server.add_window("Living", "W", width=2400)
    return server.S


def _L(server):
    server.new_plan("Roof L")
    server.add_room("Living", "living", 0, 0, 8000, 5000)
    server.add_room("Bed", "bedroom", 0, 5000, 4000, 4000)
    server.add_door("Living", "outside", side="S")
    server.add_door("Bed", "Living")
    server.add_window("Living", "S", width=2400, position=0.25)
    server.add_window("Bed", "W", width=1500)
    server.add_window("Living", "E", width=1500)
    return server.S


def test_gable_over_a_rectangle(studio):
    from floorplan import server

    S = _rect(server)
    out = _j(server.set_roof(kind="gable", pitch_deg=30, overhang_mm=600))
    r = out["roof"]
    ext = S.rules["walls"]["exterior_mm"]
    half = (6000 + ext) / 2 + 600  # the ridge runs the long way, east-west
    assert r["eaves_level_mm"] == round(3000 - 600 * math.tan(math.radians(30)))
    assert r["ridge_level_mm"] == pytest.approx(r["eaves_level_mm"] + half * math.tan(math.radians(30)), abs=2)
    assert r["faces"] == 2 and r["gables"] == 2 and out["errors"] == 0
    g = roof_geom(S.plan, S.rules)
    assert [k for k, _, _ in g.lines] == ["ridge"]
    m = build_model3d(S.plan, S.rules)
    roof = next(p for p in m.parts if p.kind == "roof")
    assert roof.mesh.bounds[1][2] == pytest.approx(g.top_z, abs=1)
    gables = next(p for p in m.parts if p.name == "gable walls")
    assert gables.mesh.bounds[1][2] == pytest.approx(g.ridge_z, abs=40) and gables.mesh.volume > 0
    assert not any(p.kind == "roof" for p in build_model3d(S.plan, S.rules, 1400).parts)  # a cut-away leaves it off


def test_hip_and_valleys_on_an_L(studio):
    from floorplan import server

    S = _L(server)
    _j(server.set_roof(kind="hip", pitch_deg=30, overhang_mm=600))
    g = roof_geom(S.plan, S.rules)
    kinds = {k for k, _, _ in g.lines}
    assert kinds == {"ridge", "hip", "valley"} and not g.gables
    # every point under the eaves has exactly one roof over it, and it is never below the eaves
    from shapely.geometry import Point
    for x in range(-500, 8500, 700):
        for y in range(-500, 9500, 700):
            if g.eaves.buffer(-5).contains(Point(x, y)):
                z = g.height(x, y)
                assert z is not None and z >= g.eave_z - 1
    total = sum(f.poly.area for f in g.faces)
    assert total == pytest.approx(g.eaves.area, rel=0.002)  # the faces tile the eaves, no gaps or overlaps
    v = _j(server.validate())
    assert v["errors"] == []


def test_roof_on_an_outline_and_shed(studio):
    from floorplan import server

    server.new_plan("Roof bay")
    server.add_room("Hex", "living", outline=[[2000, 0], [6000, 0], [8000, 3000], [6000, 6000], [2000, 6000], [0, 3000]])
    server.add_door("Hex", "outside", side="S")
    server.add_window("Hex", "NE", width=1800)
    server.add_window("Hex", "SW", width=1800)
    r = _j(server.set_roof(kind="hip", pitch_deg=25))["roof"]
    assert r["faces"] == 6  # one slope off each wall
    out = _j(server.set_roof(kind="shed", pitch_deg=10, falls="N"))
    g = roof_geom(server.S.plan, server.S.rules)
    assert len(g.faces) == 1 and g.faces[0].plane[1] < 0  # falls to the north: lower as y grows
    assert out["roof"]["gables"] >= 1


def test_roof_in_drawings_ifc_and_checks(studio, tmp_path):
    import ezdxf

    from floorplan import server
    from floorplan.export import export_dxf

    S = _L(server)
    server.set_roof(kind="gable", pitch_deg=35)
    f = _j(server.export(view="roof,south", force=True))["file"]
    doc = ezdxf.readfile(f)
    texts = " ".join(t.plain_text() for t in doc.modelspace().query("MTEXT"))
    assert "ROOF PLAN" in texts and "RIDGE" in texts and "EAVES" in texts and "35°" in texts
    plan = ezdxf.readfile(export_dxf(S.plan, S.rules, tmp_path / "p.dxf"))
    assert any(e.dxf.layer == "A-ROOF-OTLN" for b in plan.blocks for e in b) or plan.modelspace().query('*[layer=="A-ROOF-OTLN"]')
    ifc = open(_j(server.export_3d(format="ifc", force=True))["file"], encoding="utf-8", errors="ignore").read()
    assert "IFCROOF(" in ifc and ".GABLE_ROOF." in ifc and "Roof face" in ifc and "Gable wall" in ifc
    server.set_roof(kind="gable", pitch_deg=75)
    assert any(e["rule"] == "roof-pitch" for e in _j(server.validate())["errors"])
    server.set_roof(kind="flat")
    assert S.plan.roof is None and roof_geom(S.plan, S.rules) is None
    with pytest.raises(Exception, match="flat"):
        server.preview(view="roof")


def test_rendered_elevation_tones_and_shadows(studio):
    import ezdxf

    from floorplan import server
    from floorplan.views import cast_shadows, views

    S = _rect(server)
    server.add_element(kind="chajja", at="windows")
    server.set_roof(kind="hip", pitch_deg=27, overhang_mm=600)
    v = views(S.plan, S.rules, ["south"])[0]
    shadows = cast_shadows(v.shade, v.look)
    # the eaves throw a band as deep as the overhang (light at 45°) right along the wall under them
    g = roof_geom(S.plan, S.rules)
    from shapely.geometry import LineString
    from shapely.ops import unary_union

    line = LineString([(-2000, g.eave_z - 300), (12000, g.eave_z - 300)])  # 300 mm below the eaves
    assert unary_union(shadows).intersection(line).length > 8500  # shaded nearly all along the 9.2 m front
    f = _j(server.export(view="south", style="render", force=True))["file"]
    assert f.endswith("-render.dxf")
    doc = ezdxf.readfile(f)
    hatches = [e for e in doc.modelspace().query("HATCH")]
    tone = [h for h in hatches if h.dxf.layer == "A-ELEV-TONE"]
    shade = [h for h in hatches if h.dxf.layer == "A-ELEV-SHAD"]
    assert tone and shade and all(h.transparency > 0.3 for h in shade)
    roof_tones = {h.rgb for h in tone if h.rgb and h.rgb[0] > h.rgb[2] + 30}  # the tiles: reddish
    assert len(roof_tones) >= 2  # the hip's slopes lit differently
    with pytest.raises(Exception, match="render"):
        server.export(style="render")  # a plan isn't rendered
