"""Dimensions: the strings round the building, door set-out, room sizes, the grid string, levels and the plinth,
height dimensions on elevations and sections, and the plan's own dimensions."""

import json

import ezdxf
import pytest

from floorplan import dims as D
from floorplan.export import export_dxf
from floorplan.model import Plan, level_text


def _j(x):
    return json.loads(x) if isinstance(x, str) else x


def _house(server):
    server.new_plan("Dim test")
    server.add_room("Living", "living", 0, 0, 6000, 4500)
    server.add_room("Kitchen", "kitchen", 6000, 0, 3500, 4500)
    server.add_room("Bed", "bedroom", 0, 4500, 4500, 4000)
    server.add_room("Hall", "corridor", 4500, 4500, 5000, 4000)
    server.add_door("Living", "outside", side="S", position=0.7)
    server.add_door("Living", "Kitchen")
    server.add_door("Living", "Hall", position=0.8)
    server.add_door("Hall", "Bed")
    server.add_window("Living", "S", position=0.25)
    server.add_window("Bed", "W")
    return server.S


def _dims(doc):
    return [e for e in doc.modelspace() if e.dxftype() == "DIMENSION"]


def test_strings_round_the_building(studio):
    from floorplan import server

    S = _house(server)
    chains = D.outside_chains(S.plan, S.rules)
    assert set(chains) == {"S", "W", "N", "E"}
    south = {c.kind: c for c in chains["S"]}
    assert south["overall"].at == [0, 9500]
    assert south["walls"].at == [0, 6000, 9500]
    w1 = next(o for o in __import__("floorplan.geometry2d", fromlist=["wall_geometry"]).wall_geometry(S.plan, S.rules).openings if o.id == "W1")
    assert w1.start in south["openings"].at and w1.end in south["openings"].at
    assert [c.kind for c in chains["S"]] == ["openings", "walls", "overall"]  # nearest the building first
    lines = [c.line for c in chains["S"]]
    assert lines == sorted(lines, reverse=True) and lines[0] < -S.rules["walls"]["exterior_mm"] / 2
    assert [c.kind for c in chains["N"]] == ["walls", "overall"]  # no openings on the north face
    S.rules["dimensions"]["sides"] = ["S", "W"]
    assert set(D.outside_chains(S.plan, S.rules)) == {"S", "W"}


def test_grid_string_and_inside_dimensions(studio):
    from floorplan import server
    from floorplan.elements.point import grid_lines

    S = _house(server)
    server.add_element("column", at="corners")
    chains = D.outside_chains(S.plan, S.rules, grid_lines(S.plan, S.rules))
    assert chains["N"][-1].kind == "grid" and chains["N"][-1].at == [0, 9500]
    assert all(c.kind != "grid" for c in chains["S"])  # only beside the grid's bubbles
    inside = D.inside_chains(S.plan, S.rules)
    assert {c.kind for c in inside} == {"door"} and len(inside) == 3  # the three inside doors
    S.rules["dimensions"]["internal_rooms"] = True
    rooms = [c for c in D.inside_chains(S.plan, S.rules) if c.kind == "room"]
    assert len(rooms) == 2 * 4


def test_levels_and_plinth(studio, tmp_path):
    from floorplan import server

    S = _house(server)
    assert (level_text(0), level_text(3150), level_text(-450)) == ("±0.000", "+3.150", "-0.450")
    doc = ezdxf.readfile(export_dxf(S.plan, S.rules, tmp_path / "l.dxf"))
    texts = [m.plain_text() for m in doc.modelspace().query("MTEXT")]
    assert "FFL ±0.000" in texts and "GL -0.450" in texts
    assert len(_dims(doc)) > 20 and not doc.audit().has_errors
    S.rules["storeys"]["plinth_mm"] = 0
    texts = [m.plain_text() for m in ezdxf.readfile(export_dxf(S.plan, S.rules, tmp_path / "n.dxf")).modelspace().query("MTEXT")]
    assert not any(t.startswith("GL") for t in texts)


def test_plinth_in_3d_and_site_height(studio):
    from floorplan import server
    from floorplan.model3d import build_model3d
    from floorplan.site import height

    S = _house(server)
    m = build_model3d(S.plan, S.rules)
    plinth = [p for p in m.parts if p.kind == "plinth"]
    assert len(plinth) == 1 and plinth[0].mesh.bounds[0][2] == pytest.approx(-450)
    assert height(S.plan, S.rules) == pytest.approx(3000 + 450)


def test_height_dimensions_on_elevations_and_sections(studio):
    from floorplan import server

    _house(server)
    server.add_section(through="Hall")
    out = _j(server.export(view="south,A", force=True))
    doc = ezdxf.readfile(out["file"])
    heights = sorted({round(d.get_measurement()) for d in _dims(doc)})
    assert {450, 900, 1200, 3000, 3450} <= set(heights)  # plinth, sill, window, walls, overall
    assert not doc.audit().has_errors


def test_own_dimensions_follow_their_items(studio, tmp_path):
    from floorplan import server

    S = _house(server)
    server.add_element("column", at="corners")
    out = _j(server.add_dimension("grid:2", "W1.start"))["dimension"]
    assert out["along"] == "x" and out["length_mm"] > 0
    sw = next(e.id for e in S.plan.elements if (e.x, e.y) == (0, 0))
    se = next(e.id for e in S.plan.elements if (e.x, e.y) == (9500, 0))
    c = _j(server.add_dimension(sw, se, offset=-1200))["dimension"]
    assert c["length_mm"] == 9500 and c["along"] == "x"
    server.update_item(se, x=9000)
    (ax, _), (bx, _) = D.own_ends(S.plan, S.rules, S.plan.dimensions[1])
    assert bx - ax == 9000  # it followed the column
    diag = _j(server.add_dimension([0, 0], [3000, 4000]))["dimension"]
    assert diag["along"] == "aligned" and diag["length_mm"] == 5000
    doc = ezdxf.readfile(export_dxf(S.plan, S.rules, tmp_path / "o.dxf"))
    assert {9000, 5000} <= {round(d.get_measurement()) for d in _dims(doc)}
    with pytest.raises(Exception, match="not a point"):
        server.add_dimension("W99", "C1")
    with pytest.raises(Exception, match="nothing to measure"):
        server.add_dimension([0, 0], [0, 0])
    server.remove_item(sw)
    assert any(w["rule"] == "dimension-end" for w in _j(server.validate())["warnings"])
    assert Plan.from_dict(S.plan.to_dict()).dimensions == S.plan.dimensions
    server.remove_item(c["id"])
    assert len(S.plan.dimensions) == 2


def test_feet_drawing_keeps_its_dimensions(studio):
    from floorplan import server
    from floorplan.export import build_dxf_for_export

    S = _house(server)
    doc = build_dxf_for_export(S.plan, {**S.rules, "units": "ft"})
    texts = [m.plain_text() for m in doc.modelspace().query("MTEXT")]
    assert any("'-" in t for t in texts)  # 31'-2" and so on, as text once exploded
