"""The wall, area, line and symbol buckets, schedules and quantities, opening tags, elevations and sections, and the
site rules (setbacks, FSI, coverage, height)."""

import csv
import json

import ezdxf
import ifcopenshell
import ifcopenshell.validate
import pytest

from floorplan import elements as EL
from floorplan.export import export_dxf
from floorplan.ifc_export import export_ifc
from floorplan.model import Plan
from floorplan.model3d import build_model3d


def _j(x):
    return json.loads(x) if isinstance(x, str) else x


def _issues(server, rule, severity="errors"):
    return [i for i in _j(server.validate())[severity] if i["rule"] == rule]


def _house(server, storeys=2, plot=None):
    """Four rooms round a 9500 x 8500 footprint, a stair, windows; the same rooms again on the floor above."""
    server.new_plan("Bucket test", *(plot or (None, None)))
    ox, oy = (3000, 3000) if plot else (0, 0)
    server.add_room("Living", "living", ox, oy, 6000, 4500)
    server.add_room("Kitchen", "kitchen", ox + 6000, oy, 3500, 4500)
    server.add_room("Bath", "bathroom", ox, oy + 4500, 2500, 4000)
    server.add_room("Stair", "staircase", ox + 2500, oy + 4500, 3000, 4000)
    server.add_room("Bed", "bedroom", ox + 5500, oy + 4500, 4000, 4000)
    server.add_door("Living", "outside", side="S", position=0.7)
    server.add_door("Living", "Kitchen")
    server.add_door("Living", "Stair", position=0.3)
    server.add_window("Living", "S", position=0.25)
    server.add_window("Kitchen", "E")
    server.add_window("Bed", "E")
    if storeys > 1:
        server.add_stair("Stair", "N", shape="U")
        server.add_storey()
        server.add_room("Hall", "living", ox, oy, 9500, 4500, storey=1)
        server.add_room("Landing", "staircase", ox + 2500, oy + 4500, 3000, 4000, storey=1)
        server.add_room("Bath 2", "bathroom", ox, oy + 4500, 2500, 4000, storey=1)
        server.add_room("Bed 2", "bedroom", ox + 5500, oy + 4500, 4000, 4000, storey=1)
        server.add_window("Bed 2", "E")
    return server.S


# ---- placing every bucket -------------------------------------------------------------------------------

def test_every_bucket_places_draws_builds_and_exports(studio, tmp_path):
    from floorplan import server

    S = _house(server)
    assert len(_j(server.add_element("chajja", at="windows", all_storeys=True))["added"]) == 4
    server.add_element("loft", room="Bed", side="N")
    server.add_element("sunken_slab", room="Bath")
    server.add_element("shaft", rect=[100, 7800, 600, 500])
    server.add_element("column", at="corners", all_storeys=True)
    beams = _j(server.add_element("beam", at="grid"))["added"]
    assert beams and all(len(b["ends"]) == 2 for b in beams)
    server.add_element("roof_slab", at="footprint", storey=1)
    server.add_element("parapet", at="outline", storey=1)
    server.add_element("light_point", at="rooms")
    server.add_element("north_arrow", x=11000, y=9000)
    assert not [i for i in _j(server.validate())["errors"] if i["rule"].startswith("element")]

    doc = ezdxf.readfile(export_dxf(S.plan, S.rules, tmp_path / "b.dxf"))
    layers = {e.dxf.layer for e in doc.modelspace()} | {e.dxf.layer for b in doc.blocks for e in b}
    for kind in ("chajja", "beam", "sunken_slab", "light_point", "parapet"):
        assert EL.KINDS[kind]["layer"] in layers, kind
    assert not doc.audit().has_errors

    m = build_model3d(S.plan, S.rules)
    names = " ".join(p.name for p in m.parts)
    assert "chajja" in names and "beam" in names and "parapet" in names and "sunken slab" in names
    assert not any("light point" in p.name for p in m.parts)  # symbols are plan only

    f = ifcopenshell.open(str(export_ifc(S.plan, S.rules, tmp_path / "b.ifc")))
    assert f.by_type("IfcBeam") and f.by_type("IfcShadingDevice") and f.by_type("IfcColumn")
    assert any(s.PredefinedType == "ROOF" for s in f.by_type("IfcSlab"))
    assert any("Shaft opening" in (o.Name or "") for o in f.by_type("IfcOpeningElement"))  # the shaft cuts the floor above
    log = ifcopenshell.validate.json_logger()
    ifcopenshell.validate.validate(f, log)
    assert not log.statements


def test_a_shaft_cuts_the_floors_above_it(studio):
    from floorplan import server
    from floorplan.stairs import openings_above

    S = _house(server)
    server.add_element("shaft", rect=[100, 7800, 600, 500])
    holes = openings_above(S.plan, S.rules, 1)
    assert any(abs(h.area - 600 * 500) < 1 for h in holes)
    assert not any(abs(h.area - 600 * 500) < 1 for h in openings_above(S.plan, S.rules, 0))


def test_wall_element_on_a_missing_opening_is_an_error(studio):
    from floorplan import server

    S = _house(server, storeys=1)
    server.add_element("chajja", over="W1")
    S.plan.elements[0].over = "W99"
    assert _issues(server, "element-host")
    with pytest.raises(ValueError, match="side"):
        S.add_element("chajja", room="Bed", side="Q")


def test_level_area_and_its_room(studio):
    from floorplan import server

    S = _house(server, storeys=1)
    server.add_element("raised_platform", rect=[6200, 300, 1500, 1200])
    assert not _issues(server, "element-room")
    server.add_element("raised_platform", rect=[5000, 300, 2000, 1200])  # across the Living-Kitchen wall
    assert _issues(server, "element-room")
    lv = EL.levels(EL.placed(EL.geoms(S.plan, S.rules, 0)))
    assert {off for _, off in lv} == {450}


def test_beam_span_and_support_warnings(studio):
    from floorplan import server

    _house(server, storeys=1)
    server.add_element("beam", path=[[0, 2000], [9500, 2000]])  # across the open middle of the rooms
    warn = _j(server.validate())["warnings"]
    assert any(w["rule"] == "element-span" for w in warn)
    server.add_element("beam", path=[[3000, 1000], [3000, 3000]])
    assert _issues(server, "element-support", "warnings")


def test_user_kinds_in_other_buckets(studio):
    from floorplan import server

    S = _house(server, storeys=1)
    _j(server.define_element_kind("deep chajja", "wall", depth=900, height=100, z_ref="head", base=150, overhang=300,
                                  tag="DC", plan_style="dashed", layer="A-CHAJ", ifc_class="IfcShadingDevice"))
    _j(server.define_element_kind("plinth beam", "line", width=230, height=300, tag="PB", ifc_class="IfcBeam"))
    _j(server.define_element_kind("ac point", "symbol", size=300, circles=[[0, 0, 0.4]], text="AC", tag="AC"))
    out = _j(server.add_element("deep_chajja", over="W2"))["added"][0]
    assert out["id"] == "DC1" and out["length_mm"] == 1200 + 600
    server.add_element("plinth_beam", path=[[0, 0], [9500, 0]])
    server.add_element("ac_point", x=2000, y=2000)
    assert {e.kind for e in S.plan.elements} == {"deep_chajja", "plinth_beam", "ac_point"}
    with pytest.raises(Exception, match="built-in"):
        server.define_element_kind("beam", "line", width=200)


# ---- schedules, tags --------------------------------------------------------------------------------------

def test_schedules_and_quantities(studio):
    from floorplan import server

    S = _house(server)
    server.add_element("column", at="corners", all_storeys=True)
    server.add_element("chajja", at="windows")
    out = _j(server.schedule(csv=True))
    t = out["tables"]
    assert [r[0] for r in t["doors"]["rows"]] == [d.id for d in S.plan.doors]
    assert {r[0] for r in t["windows"]["rows"]} == {w.id for w in S.plan.windows}
    assert len(t["elements"]["rows"]) == len(S.plan.elements)
    q = {r[0]: r[2] for r in t["quantities"]["rows"]}
    assert q["Column"] == 8 and q["Doors"] == len(S.plan.doors) and q["Total built-up area"] > 150
    assert len(out["csv_files"]) == 4
    with open(out["csv_files"][0], encoding="utf-8") as f:
        assert next(csv.reader(f))[0] == "id"
    with pytest.raises(Exception, match="no schedule"):
        S.schedule(["boq"])


def test_opening_tags_and_schedule_tables_in_the_dxf(studio, tmp_path):
    from floorplan import server

    S = _house(server, storeys=1)
    texts = lambda doc: [m.plain_text() for m in doc.modelspace().query("MTEXT")]  # noqa: E731
    doc = ezdxf.readfile(export_dxf(S.plan, S.rules, tmp_path / "t.dxf"))
    assert {"D1", "D2", "W1"} <= set(texts(doc))
    S.rules["drawing"]["opening_tags"] = False
    S.rules["drawing"]["schedules"] = True
    doc = ezdxf.readfile(export_dxf(S.plan, S.rules, tmp_path / "s.dxf"))
    assert "DOOR SCHEDULE" in texts(doc) and "WINDOW SCHEDULE" in texts(doc)
    assert not doc.audit().has_errors


# ---- elevations and sections ------------------------------------------------------------------------------

def test_sections_and_elevations(studio, tmp_path):
    from floorplan import server

    S = _house(server)
    sec = _j(server.add_section(through="Stair"))["section"]
    assert sec["label"] == "A" and sec["look"] == "N" and sec["y"] == 6500
    assert _j(server.add_section(x=4000, look="W"))["section"]["label"] == "B"
    with pytest.raises(Exception, match="misses the building"):
        server.add_section(y=50000)
    with pytest.raises(Exception, match="looks N or S"):
        server.add_section(y=2000, look="E")
    out = server.preview(view="A")
    assert str(out[0].path).endswith("bucket-test-a.png")
    f = _j(server.export(view="elevations", force=True))["file"]
    doc = ezdxf.readfile(f)
    titles = [m.plain_text() for m in doc.modelspace().query("MTEXT")]
    assert {"SOUTH ELEVATION", "NORTH ELEVATION", "EAST ELEVATION", "WEST ELEVATION"} <= set(titles)
    assert not doc.audit().has_errors
    doc = ezdxf.readfile(_j(server.export(view="sections", force=True))["file"])
    assert doc.modelspace().query('HATCH[layer=="A-SECT-CUT"]')  # walls and slabs cut by the line are filled
    plan_doc = ezdxf.readfile(export_dxf(S.plan, S.rules, tmp_path / "p.dxf"))
    marks = [e for b in plan_doc.blocks for e in b if e.dxftype() == "MTEXT" and e.dxf.layer == "A-ANNO-SECT"]
    assert {m.plain_text() for m in marks} == {"A", "B"}
    with pytest.raises(Exception, match="no view"):
        S.preview(view="Z")
    server.remove_item(sec["id"])
    assert [c.label for c in S.plan.sections] == ["B"]
    assert Plan.from_dict(S.plan.to_dict()).sections == S.plan.sections


def test_section_cut_through_a_wall_is_filled():
    from floorplan.model import Room
    from floorplan.rules import load_rules
    from floorplan.views import views

    p = Plan(name="box")
    p.rooms.append(Room("A", "living", 0, 0, 4000, 3000))
    p.sections.append(__import__("floorplan.model", fromlist=["Section"]).Section("SEC1", "A", y=1500, look="N"))
    rules = load_rules(user=False)
    (v,) = views(p, rules, ["A"])
    walls = [poly for poly, kind in v.cut if kind == "wall"]
    # the two side walls, cut through their full height
    assert len(walls) == 1 and sum(len(getattr(w, "geoms", [w])) for w in walls) == 2
    t = rules["walls"]["exterior_mm"]
    assert walls[0].area == pytest.approx(2 * t * 3000, rel=0.01)  # 230 thick, the walls' 3000 height


# ---- site rules -------------------------------------------------------------------------------------------

def test_site_rules(studio):
    from floorplan import server

    S = _house(server, plot=(16000, 15000))
    site = _j(server.get_plan())["site"]
    assert site["plot_m2"] == 240 and site["coverage_pct"] > 0
    S.rules["site"].update({"front": "S", "setbacks_mm": {"front": 3500, "rear": 1500, "left": 1000, "right": 1000}})
    bad = _issues(server, "site-setback")
    assert len(bad) == 1 and "front" in bad[0]["where"]
    S.rules["site"]["setbacks_mm"]["front"] = 2800  # the outer wall face is at 3000 - 115
    assert not _issues(server, "site-setback")
    S.rules["site"].update({"max_fsi": 0.5, "max_coverage_pct": 20, "max_height_mm": 5000})
    assert _issues(server, "site-fsi") and _issues(server, "site-coverage") and _issues(server, "site-height")
    S.rules["site"].update({"max_fsi": 2.0, "max_coverage_pct": 60, "max_height_mm": 15000})
    assert not [i for i in _j(server.validate())["errors"] if i["rule"].startswith("site")]


def test_site_rules_without_a_plot_warn(studio):
    from floorplan import server

    S = _house(server, storeys=1)
    S.rules["site"]["max_fsi"] = 1.5
    assert _issues(server, "site-plot", "warnings")
