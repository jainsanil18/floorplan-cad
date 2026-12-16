"""Building elements: kinds as data, columns placed by hand and by the helpers, the structural grid, their checks,
and how they show in the DXF, the 3D model and IFC."""

import json

import ezdxf
import ifcopenshell
import ifcopenshell.validate
import pytest

from floorplan import elements as EL
from floorplan.export import export_dxf
from floorplan.ifc_export import export_ifc
from floorplan.model import Element, Plan
from floorplan.model3d import build_model3d


def _j(x):
    return json.loads(x) if isinstance(x, str) else x


def _issues(server, rule, severity="errors"):
    return [i for i in _j(server.validate())[severity] if i["rule"] == rule]


def _house(server, storeys=1):
    """Four rooms round a 9500 x 8500 footprint: walls meet at 3 x 3 + 2 points."""
    server.new_plan("Element test")
    server.add_room("Living", "living", 0, 0, 6000, 4500)
    server.add_room("Kitchen", "kitchen", 6000, 0, 3500, 4500)
    server.add_room("Bed", "bedroom", 0, 4500, 4500, 4000)
    server.add_room("Hall", "corridor", 4500, 4500, 5000, 4000)
    server.add_door("Living", "outside", side="S", position=0.7)
    server.add_door("Living", "Kitchen")
    server.add_door("Living", "Hall", position=0.8)
    server.add_door("Hall", "Bed")
    for s in range(1, storeys):
        server.add_storey()
        for r in ("Living", "Kitchen", "Bed", "Hall"):
            rr = server.S.plan.room(r)
            server.add_room(f"{r} {s}", rr.type, rr.x, rr.y, rr.w, rr.h, storey=s)
    return server.S


# ---- kinds ------------------------------------------------------------------------------------------------

def test_built_in_kinds_are_valid_and_complete():
    buckets = set()
    for k, v in EL.KINDS.items():
        clean = EL.check_kind(v)
        buckets.add(clean["bucket"])
        assert set(clean["checks"]) == set(EL.CHECKS), k
    assert buckets == set(EL.BUCKETS)  # every bucket has built-in kinds


@pytest.mark.parametrize("change, message", [
    ({"bucket": "area", "mode": "level"}, "needs an offset"),
    ({"bucket": "area", "mode": "pool"}, "one of"),
    ({"bucket": "symbol", "size": 300}, "strokes or circles"),
    ({"bucket": "symbol", "size": 300, "strokes": [[[0, 0], [0.9, 0]]]}, "fractions"),
    ({"bucket": "blob"}, "bucket is one of"),
    ({"tag": "D"}, "taken"),
    ({"tag": "C1"}, "1 to 4 letters"),
    ({"w": 10}, "between"),
    ({"checks": {"fly": True}}, "no check 'fly'"),
    ({"checks": {"stacked": "yes"}}, "true or false"),
    ({"ifc": "IfcDoor"}, "ifc"),
    ({"layer": "S COLS!"}, "layer"),
])
def test_bad_kinds_are_refused(change, message):
    with pytest.raises(ValueError, match=message):
        EL.check_kind({"label": "Pier", "w": 300, **change})


def test_kinds_of_the_users_own(studio):
    from floorplan import server

    S = _house(server)
    out = _j(server.define_element_kind("pier", "point", 345, depth=345, label="Brick pier", tag="P", plan_style="hatch",
                                        ifc_class="IfcMember", checks={"max_spacing_mm": 3000}, scope="rules_file"))
    assert out["kind"] == "pier" and out["tag"] == "P" and out["checks"]["max_spacing_mm"] == 3000
    kinds = _j(server.list_element_kinds())
    assert kinds["buckets"]["point"]["pier"]["own"] and "column" in kinds["buckets"]["point"]
    assert "chajja" in kinds["buckets"]["wall"] and "beam" in kinds["buckets"]["line"] and "stacked" in kinds["check_menu"]
    added = _j(server.add_element("pier", x=3000, y=4500))
    assert added["added"][0]["id"] == "P1"
    with pytest.raises(Exception, match="built-in"):
        server.define_element_kind("column", 300)
    with pytest.raises(Exception, match="built-in"):
        server.remove_kind("column")
    assert _j(server.remove_kind("pier", scope="rules_file"))["reset"]
    assert _issues(server, "element-kind", "warnings")  # the placed pier is reported, not lost silently
    assert len(server.S.plan.elements) == 1
    build_model3d(S.plan, S.rules)  # and left out of the model rather than breaking it


# ---- placing ----------------------------------------------------------------------------------------------

def test_placement_helpers(studio):
    from floorplan import server

    S = _house(server)
    plan = S.plan
    assert len(EL.place_points(plan, "corners")) == 4
    junctions = EL.place_points(plan, "junctions")
    # 4 corners, T junctions where the inside walls meet the outside ones (x=6000 S, x=4500 N, y=4500 W and E),
    # and the two T's along the middle wall (x=4500 and x=6000 on y=4500)
    assert len(junctions) == 10 and (4500.0, 4500.0) in junctions and (6000.0, 4500.0) in junctions
    exterior = EL.place_points(plan, "exterior")
    assert (4500.0, 4500.0) not in exterior and len(exterior) == 8
    with pytest.raises(ValueError, match="at is one of"):
        EL.place_points(plan, "everywhere")


def test_add_element_by_helper_skips_points_already_taken(studio):
    from floorplan import server

    S = _house(server, storeys=2)
    out = _j(server.add_element("column", at="junctions", all_storeys=True))
    # one ground floor junction is in the Living-Hall doorway: left out, and said so
    assert len(out["added"]) == 19 and not out.get("skipped_existing") and "doorway" in out["skipped_blocked"]
    assert out["grid"]["numbers_x"] == {"1": 0.0, "2": 4500.0, "3": 6000.0, "4": 9500.0}
    assert out["grid"]["letters_y"] == {"A": 0.0, "B": 4500.0, "C": 8500.0}
    with pytest.raises(Exception, match="already has one"):
        server.add_element("column", at="junctions", all_storeys=True)
    floating = _issues(server, "element-stacked", "warnings")  # only the one over the doorway has nothing below
    assert len(floating) == 1 and floating[0]["where"].startswith("First floor")
    c = S.plan.elements[0]
    assert EL.grid_ref(c, EL.grid_lines(S.plan, S.rules)) is not None


@pytest.mark.parametrize("args, message", [
    ({"x": 1000}, "both x and y"),
    ({}, "both x and y"),
    ({"x": 1, "y": 1, "at": "corners"}, "not both"),
    ({"at": "windows"}, "at is one of"),
    ({"x": 1000, "y": 1000, "rotation": 45}, "rotation"),
    ({"x": 1000, "y": 1000, "width": 5}, "between"),
])
def test_bad_placements_are_refused(studio, args, message):
    from floorplan import server

    S = _house(server)
    with pytest.raises(ValueError, match=message):
        S.add_element("column", **args)


def test_update_and_remove_an_element(studio):
    from floorplan import server

    S = _house(server)
    server.add_element("column", x=4500, y=4500)
    out = _j(server.update_item("C1", x=6000, rotation=90, depth=600, label="C1 (300x600)"))
    e = S.plan.elements[0]
    assert (e.x, e.rotation, e.d, e.label) == (6000, 90, 600, "C1 (300x600)")
    assert out["element"]["size_mm"] == [600, 230]  # turned: its depth now runs along x
    with pytest.raises(Exception, match="not an element"):
        server.update_item("D1", x=100)
    server.remove_item("C1")
    assert not S.plan.elements


def test_old_plans_load_and_elements_round_trip(tmp_path):
    old = {"name": "Old", "rooms": [{"name": "A", "type": "living", "x": 0, "y": 0, "w": 3000, "h": 3000}]}
    assert Plan.from_dict(old).elements == []
    p = Plan.from_dict(old)
    p.elements.append(Element("C1", "column", 0, 0, rotation=90, w=300))
    p.save(tmp_path / "p.json")
    back = Plan.load(tmp_path / "p.json")
    assert back.elements == p.elements and back.next_id("C") == "C2"


# ---- checks -----------------------------------------------------------------------------------------------

def test_column_in_a_doorway_outside_or_overlapping_is_an_error(studio):
    from floorplan import server

    S = _house(server)
    d = next(o for o in __import__("floorplan.model", fromlist=["all_openings"]).all_openings(S.plan)[0] if o.id == "D1")
    server.add_element("column", x=(d.start + d.end) / 2, y=0)
    assert _issues(server, "element-opening")
    server.remove_item("C1")
    server.add_element("column", x=20000, y=20000)
    assert _issues(server, "element-placement")
    server.remove_item("C1")  # ids are reused once free
    server.add_element("column", x=4500, y=4500)
    server.add_element("round_column", x=4500, y=4600)
    assert _issues(server, "element-overlap")


def test_floating_column_spacing_and_furniture_are_warnings(studio):
    from floorplan import server

    _house(server, storeys=2)
    server.add_element("column", x=4500, y=4500, storey=1)
    assert _issues(server, "element-stacked", "warnings")
    server.add_element("column", x=0, y=0)
    server.add_element("column", x=9500, y=0)  # 9500 apart on grid line A: more than 5000
    assert _issues(server, "element-spacing", "warnings")
    server.add_furniture("Living", "sofa", x=300, y=300)
    server.add_element("round_column", x=600, y=600)
    assert _issues(server, "element-furniture", "warnings")


def test_bad_storey_is_an_error():
    from floorplan.validate import validate

    p = Plan(name="x")
    p.rooms.append(__import__("floorplan.model", fromlist=["Room"]).Room("A", "living", 0, 0, 3000, 3000))
    p.elements.append(Element("C1", "column", 0, 0, storey=3))
    rules = __import__("floorplan.rules", fromlist=["load_rules"]).load_rules(user=False)
    assert [i for i in validate(p, rules) if i.rule == "element-storey"]


# ---- drawings, 3D and IFC ------------------------------------------------------------------------------------

def test_columns_in_the_dxf(studio, tmp_path):
    from floorplan import server

    S = _house(server)
    server.add_element("column", at="junctions")
    doc = ezdxf.readfile(export_dxf(S.plan, S.rules, tmp_path / "c.dxf"))
    msp = doc.modelspace()
    assert len(msp.query('HATCH[layer=="S-COLS"]')) == 9  # the junction in the Living-Hall doorway is skipped
    assert len(msp.query('LINE[layer=="S-GRID"]')) == 4 + 3
    bubbles = [m.plain_text() for m in msp.query('MTEXT[layer=="S-GRID"]')]
    assert sorted(bubbles) == ["1", "2", "3", "4", "A", "B", "C"]
    assert not doc.audit().has_errors
    S.rules["drawing"]["grid"] = False
    doc = ezdxf.readfile(export_dxf(S.plan, S.rules, tmp_path / "n.dxf"))
    assert not doc.modelspace().query('LINE[layer=="S-GRID"]')


def test_feet_drawing_with_columns(studio, tmp_path):
    from floorplan import server
    from floorplan.export import build_dxf_for_export

    S = _house(server)
    server.add_element("round_column", x=4500, y=4500)
    rules = {**S.rules, "units": "ft"}
    doc = build_dxf_for_export(S.plan, rules)
    assert doc.modelspace().query("CIRCLE")  # the grid bubbles survive the switch to inches


def test_columns_in_3d_and_ifc(studio, tmp_path):
    from floorplan import server

    S = _house(server, storeys=2)
    server.add_element("column", at="corners", all_storeys=True)
    m = build_model3d(S.plan, S.rules)
    cols = [p for p in m.parts if p.kind == "column"]
    assert len(cols) == 8
    lo, hi = cols[0].mesh.bounds
    assert hi[2] - lo[2] == pytest.approx(3000 + S.rules["model3d"]["slab_mm"], abs=1)  # ground floor: up to the floor above
    cut = build_model3d(S.plan, S.rules, cut_height=1400)
    assert any(p.kind == "wall_cut" and "column" in p.name for p in cut.parts)
    assert max(p.mesh.bounds[1][2] for p in cut.parts if p.kind == "column") <= 1400.5

    f = ifcopenshell.open(str(export_ifc(S.plan, S.rules, tmp_path / "c.ifc")))
    ifc_cols = f.by_type("IfcColumn")
    assert len(ifc_cols) == 8 and all(c.PredefinedType == "COLUMN" for c in ifc_cols)
    assert "(A-1)" in " ".join(c.Name for c in ifc_cols)
    log = ifcopenshell.validate.json_logger()
    ifcopenshell.validate.validate(f, log)
    assert not log.statements
