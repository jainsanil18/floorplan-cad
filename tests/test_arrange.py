"""Moving things by hand (arrange.py), and materials that belong to one element or piece."""

import json
import re
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from floorplan import arrange as A
from floorplan import assistant
from floorplan import server as V
from floorplan.model import Element, Furniture, Plan, Room
from floorplan.rules import load_rules
from floorplan.session import PlanSession
from floorplan.viewer import model_json


def _plan() -> Plan:
    p = Plan(name="Drag", rooms=[Room("Living", "living", 0, 0, 5000, 4000), Room("Bed", "bedroom", 5000, 0, 4000, 4000),
                                 Room("Upper", "living", 0, 0, 5000, 4000, storey=1)])
    p.furniture.append(Furniture("F1", "Living", "sofa", 1200, 2000, 2000, 900, "S"))
    p.elements += [Element("P1", "raised_platform", rect=[1000, 1000, 2000, 1500]), Element("C1", "column", x=0, y=0),
                   Element("R1", "railing", path=[[500, 500], [2500, 500]]), Element("S1", "sunken_slab", room="Bed")]
    return p


@pytest.fixture()
def file(tmp_path):
    return _plan().save(tmp_path / "drag.json")


def _f(p: Path, i="F1"):
    q = Plan.load(p)
    return next(x for x in [*q.furniture, *q.elements] if x.id == i)


def test_what_can_be_dragged():
    d = A.items(_plan(), load_rules())
    ids = [i["id"] for i in d["items"]]
    assert set(ids) == {"F1", "P1", "C1", "R1"}  # not the slab, which fills its room
    assert ids.index("P1") < ids.index("F1")  # small things are picked before big ones under them
    assert d["offsets"]["1"] > 9000 and {r["storey"] for r in d["rooms"]} == {0, 1}


def test_move_turn_and_undo(file):
    R, start = load_rules(), file.read_text(encoding="utf-8")
    assert A.change(file, R, "move", ["F1", "P1", "C1", "R1"], 300, 200)["undo"] == 1
    assert (_f(file).x, _f(file).y) == (1500, 2200)
    assert _f(file, "P1").rect == [1300, 1200, 2000, 1500]
    assert (_f(file, "C1").x, _f(file, "C1").y) == (300, 200)
    assert [p[:2] for p in _f(file, "R1").path] == [[800, 700], [2800, 700]]
    A.change(file, R, "turn", ["F1", "P1"])
    assert _f(file).facing == "E" and (_f(file).w, _f(file).d) == (900, 2000)
    assert _f(file, "P1").rect[2:] == [1500, 2000]
    A.change(file, R, "undo")
    assert A.change(file, R, "undo")["undo"] == 0 and file.read_text(encoding="utf-8") == start
    with pytest.raises(ValueError, match="nothing to undo"):
        A.change(file, R, "undo")


def test_four_turns_come_back(file):
    was = _f(file)
    for _ in range(4):
        A.change(file, load_rules(), "turn", ["F1"])
    assert _f(file) == was


def test_furniture_follows_the_room_it_is_dropped_in(file):
    R = load_rules()
    A.change(file, R, "move", ["F1"], 5500, 0)
    f = _f(file)
    assert f.room == "Bed" and f.x >= f.w / 2
    A.change(file, R, "undo")
    A.change(file, R, "move", ["F1"], -900, 0)  # into the wall: kept inside
    assert _f(file).x == 1000
    A.change(file, R, "undo")
    A.change(file, R, "move", ["F1", "P1"], A.items(_plan(), R)["offsets"]["1"], 0)  # onto the other storey's drawing
    assert _f(file).room == "Upper" and _f(file, "P1").storey == 1 and _f(file, "P1").rect[0] == pytest.approx(1000)


def test_a_refused_move_changes_nothing(file):
    start = file.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="drop it inside"):
        A.change(file, load_rules(), "move", ["P1", "F1"], 0, 50000)
    with pytest.raises(ValueError, match="attached"):
        A.change(file, load_rules(), "move", ["S1"], 10, 0)
    assert file.read_text(encoding="utf-8") == start and A.undo_count(file) == 0


def test_undo_never_takes_back_someone_elses_change(file):
    A.change(file, load_rules(), "move", ["F1"], 100, 0)
    p = Plan.load(file)
    p.name = "Changed by Claude"
    p.save(file)
    assert A.undo_count(file) == 0


def test_claude_keeps_what_was_moved_by_hand(tmp_path, studio):
    s = PlanSession(tmp_path)
    _plan().save(tmp_path / "drag.json")
    s.open_plan("drag.json")
    A.change(tmp_path / "drag.json", load_rules(), "move", ["F1"], 400, 0)
    s.refresh_plan()
    s.update_item("P1", label="Pool")
    assert _f(tmp_path / "drag.json").x == 1600 and _f(tmp_path / "drag.json", "P1").label == "Pool"


def _post(url, body):
    req = urllib.request.Request(url + "api/plan/change", json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_the_app_moves_things_but_not_while_claude_works(tmp_path, studio, monkeypatch):
    from floorplan import projects as PJ
    from floorplan.studio import start

    monkeypatch.setenv("FLOORPLAN_WORKDIR", str(tmp_path / "plans"))
    url = start(open_browser=False)
    url = url if url.endswith("/") else url + "/"
    from floorplan.studio import _running

    pid = PJ.create("Drag")["id"]
    st = _running["studio"]
    st.project = pid
    p = _plan().save(PJ.folder(pid) / "drag.json")
    q = urllib.request.quote(str(p))
    d = json.loads(urllib.request.urlopen(f"{url}api/plan/items?path={q}").read())
    assert len(d["items"]) == 4 and d["undo"] == 0
    svg = urllib.request.urlopen(f"{url}api/file/picture?path={q}&fmt=svg").read().decode()
    assert re.search(r'<svg data-mm="[\d.]+ -[\d.]+ ', svg)  # the pages need it to place things over the picture
    code, r = _post(url, {"path": str(p), "do": "move", "ids": ["F1"], "dx": 250, "dy": 0})
    assert code == 200 and r["undo"] == 1 and _f(p).x == 1450
    monkeypatch.setattr(assistant, "running_scopes", lambda: [pid])
    code, r = _post(url, {"path": str(p), "do": "move", "ids": ["F1"], "dx": 250, "dy": 0})
    assert code >= 400 and "Claude is working" in r["error"] and _f(p).x == 1450


# ---- a material of its own -------------------------------------------------------------------------------------

def _mats(plan, rules):
    d = model_json(plan, rules)
    return {(q["item"], q["mat"]) for q in d["parts"] if q.get("item")}, set(d["materials"])


def test_one_things_material_reaches_the_3d_page():
    R, p = load_rules(), _plan()
    pool, sofa = sorted(V.MAT.library(R))[:2]
    p.elements[0].material, p.furniture[0].material = pool, sofa
    parts, mats = _mats(p, R)
    assert {("P1", pool), ("F1", sofa)} <= parts and {pool, sofa} <= mats
    p.furniture[0].material = "deleted_since"  # falls back to the finish of its slot
    assert not any(i == "F1" and m for i, m in _mats(p, R)[0])


def test_material_is_checked_and_only_saved_when_given(tmp_path, studio):
    s = PlanSession(tmp_path)
    _plan().save(tmp_path / "drag.json")
    assert '"material"' not in (tmp_path / "drag.json").read_text(encoding="utf-8")
    s.open_plan("drag.json")
    mid = sorted(V.MAT.library(s.rules))[0]
    with pytest.raises(Exception, match="no material"):
        s.update_item("P1", material="nope")
    s.update_item("P1", material=mid)
    assert _f(tmp_path / "drag.json", "P1").material == mid
    s.update_item("P1", material="")
    assert '"material"' not in (tmp_path / "drag.json").read_text(encoding="utf-8")
