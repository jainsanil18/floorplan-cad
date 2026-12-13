"""Stairs read from the treads of a drawing: shape, direction, turn, width, tread, first step and flight split."""

import json

import pytest

from floorplan.importer import import_dxf
from floorplan.model import Plan, Room, Stair
from floorplan.rules import load_rules
from floorplan.stairs import read_stair, stair_geom
from floorplan.validate import validate

R = load_rules(user=False)
CLEAR = (0, 0, 2874, 4710)


def treads(x0, x1, ys):  # treads running east-west at each y
    return [((x0, y), (x1, y)) for y in ys]


def risers(y0, y1, xs):  # treads running north-south at each x
    return [((x, y0), (x, y1)) for x in xs]


def l_stair():
    """The usual Indian-house dog-leg in a 2.9 x 4.7 m room: up north along the west wall, wider bottom steps,
    a long line across the landing, then three steps east along the north wall."""
    t = 279
    segs = treads(61, 1508, [447, 447 + t, 447 + 2 * t])  # wider bottom steps
    segs += treads(61, 1204, [447 + k * t for k in range(3, 11)])
    segs += [((61, 3521), (3033, 3521))]  # the landing's edge, right across the room
    segs += risers(3521, 4664, [1267, 1547, 1826])
    segs += [((5000, 9000), (7000, 9000))]  # a stair elsewhere in the drawing: ignored
    return segs


def test_reads_an_l_stair():
    got = read_stair(l_stair(), [(508, 419)], CLEAR)
    assert got == {"direction": "N", "width": 1143, "tread": 279, "start": 447, "shape": "L", "side": "right",
                   "first_flight": 12}
    assert read_stair(l_stair(), [], CLEAR) == got  # without an UP note: the flight away from the second one


def test_reads_u_and_straight_stairs_any_way_round():
    # U: up south along the east half, back up north along the west half
    segs = treads(1500, 2700, [4000 - k * 250 for k in range(9)]) + treads(200, 1400, [2000 + k * 250 for k in range(8)])
    got = read_stair(segs, [(2100, 4150)], CLEAR)
    assert (got["shape"], got["direction"], got["width"], got["tread"]) == ("U", "S", 1200, 250)
    # walking south, the second flight is to the west: the walker's right
    assert got["side"] == "right" and got["first_flight"] == 9 and got["start"] == 710
    # straight, climbing east along the south wall of a wide room
    segs = risers(100, 1100, [600 + k * 260 for k in range(12)])
    got = read_stair(segs, [], (0, 0, 4710, 2874))
    assert (got["shape"], got["direction"], got["side"], got["width"], got["tread"]) == ("straight", "E", "right", 1000, 260)
    assert read_stair([((0, 0), (900, 0))], [], CLEAR) is None  # one line is not a stair


def test_drawn_start_and_flight_split_shape_the_stair():
    p = Plan("t", rooms=[Room("Stair", "staircase", 0, 0, 2990, 4940)])
    st = Stair("ST1", "Stair", "N", "L", "right", 1143, 279, 447, 12)
    p.stairs.append(st)
    g = stair_geom(p, st, R)
    assert g.flights == [12, 5] and g.fits
    first = min(s.poly.bounds[1] for s in g.steps)
    assert first == pytest.approx(115 + 447)  # the first step where the drawing has it
    assert [i.rule for i in validate(p, R) if i.rule == "stair-top"] and \
        all(i.severity == "warning" for i in validate(p, R) if i.rule == "stair-top")  # one floor only: a warning
    assert Plan.from_dict(json.loads(json.dumps(p.to_dict()))).rooms[0].name == "Stair"


def test_import_builds_the_stair(tmp_path):
    from tests.wall_dxf import make

    plan, rep = import_dxf(make(tmp_path / "w.dxf"), R)
    assert len(plan.stairs) == 1
    st = plan.stairs[0]
    assert (st.room, st.shape, st.direction, st.width, st.tread) == ("Staircase", "straight", "N", 1900, 250)
    assert st.start == pytest.approx(5500 - 5200 - 57.5, abs=30)
    assert rep["stairs"][0]["id"] == st.id
    saved = Plan.from_dict(json.loads(json.dumps(plan.to_dict())))
    assert (saved.stairs[0].start, saved.stairs[0].first_flight) == (st.start, None)


def test_stair_tools_take_start_and_flight_split(tmp_path):
    from floorplan.session import PlanSession

    s = PlanSession(workdir=tmp_path)
    s.new_plan("S")
    s.add_room("Stair", "staircase", 0, 0, 2990, 4940)
    out = s.add_stair("Stair", "N", "L", "right", width=1143, tread=279, start=447, first_flight=12)
    assert out["stair"]["flights"] == [12, 5] and out["stair"]["fits"]
    s.update_item(out["id"], first_flight=9, start=1143)
    assert s.describe()["stairs"][0]["flights"] == [9, 8]
