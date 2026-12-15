"""Projects (one folder each), the master library (materials and named rules files), feet and inches, and the
app's project and settings API."""

import base64
import json
import shutil
import urllib.error
from pathlib import Path

import pytest

from floorplan import paths
from floorplan import projects as PJ
from floorplan.export import build_dxf_for_export, ftin
from floorplan.model import Plan
from floorplan.rules import (clear_project_rules, delete_rules_file, load_rules, new_rules_file, rename_rules_file,
                             reset_rule, rules_names, rules_overrides, save_project_rules_as, set_rule, user_overrides)
from floorplan.session import PlanSession

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples"


@pytest.fixture()
def plans(tmp_path, monkeypatch):
    """An empty plans folder with its own Studio, and no project open."""
    folder = tmp_path / "plans"
    folder.mkdir()
    monkeypatch.setenv("FLOORPLAN_WORKDIR", str(folder))
    monkeypatch.setenv("FLOORPLAN_STUDIO", str(folder / "Studio"))
    for k in ("FLOORPLAN_PROJECT", "FLOORPLAN_UNITS", "FLOORPLAN_RULES_NAME", "FLOORPLAN_RULES"):
        monkeypatch.delenv(k, raising=False)
    paths.set_project(None)
    yield folder
    paths.set_project(None)


def test_project_from_dxf_html_and_nothing(plans):
    a = PJ.create("Flat A", "two-bed-flat.dxf", (EX / "two-bed-flat.dxf").read_bytes())
    assert a["id"] == "flat-a" and a["source_kind"] == "dxf" and a["rules"] == "Default"
    assert (plans / "flat-a" / "project.json").exists() and a["plan"].startswith("flat-a/")
    assert Plan.load(plans / a["plan"]).rooms  # the drawing was read into a plan
    b = PJ.create("Viewer B", "flat-3d.html", (EX / "two-bed-flat-3d.html").read_bytes())
    assert b["source_kind"] == "html"
    c = PJ.create("Empty C")
    assert c["source"] is None
    assert {p["id"] for p in PJ.list_projects()} == {"flat-a", "viewer-b", "empty-c"}
    assert PJ.create("Flat A")["id"] == "flat-a-2"  # never two projects in one folder
    # the files list is the project's own, and project.json is not one of its files
    names = [f["name"] for g in PJ.files("flat-a") for f in g["files"]]
    assert "two-bed-flat.dxf" in names and "project.json" not in names
    with pytest.raises(ValueError, match="3D viewer"):
        PJ.create("Bad", "page.html", b"<html><body>hello</body></html>")
    with pytest.raises(ValueError):
        PJ.create("Bad", "notes.txt", b"hello")
    assert not (plans / "bad").exists()  # a refused file leaves no half-made project


def test_loose_files_become_a_project(plans):
    shutil.copy(EX / "two-bed-flat.json", plans / "two-bed-flat.json")
    shutil.copy(EX / "two-bed-flat.png", plans / "two-bed-flat.png")
    assert any(g["files"] for g in PJ.other_files())
    p = PJ.make_from("two-bed-flat.json")
    moved = {f["name"] for g in PJ.files(p["id"]) for f in g["files"]}
    assert {"two-bed-flat.json", "two-bed-flat.png"} <= moved
    assert not PJ.other_files() and not (plans / "two-bed-flat.json").exists()


def test_each_project_keeps_its_own_materials_and_rules_file(plans):
    a, b = PJ.create("A"), PJ.create("B")
    paths.set_project(PJ.folder(a["id"]))
    set_rule("finishes.walls", "exposed_brick")  # goes to A's project.json, not the library
    assert json.loads((plans / "a" / "project.json").read_text(encoding="utf-8"))["finishes"]["walls"] == "exposed_brick"
    paths.set_project(PJ.folder(b["id"]))
    assert load_rules()["finishes"]["walls"] != "exposed_brick"
    # B uses its own rules file, copied from Default; A's walls don't change
    new_rules_file("Client X")
    PJ.set_rules(b["id"], "Client X")
    set_rule("walls.exterior_mm", 300, scope="rules_file")
    assert load_rules()["walls"]["exterior_mm"] == 300
    paths.set_project(PJ.folder(a["id"]))
    assert load_rules()["walls"]["exterior_mm"] == 230
    assert user_overrides(rules_name="Client X")["walls"]["exterior_mm"] == 300
    # materials are shared: added once, every project can pick them
    set_rule("materials.my_tile", {"name": "My tile", "kind": "floors", "color": [200, 40, 40], "size_mm": 600})
    paths.set_project(PJ.folder(b["id"]))
    assert "my_tile" in load_rules()["materials"]
    # renaming a rules file takes its projects along; deleting it puts them back on Default
    rename_rules_file("Client X", "Client Y")
    assert PJ.info(b["id"])["rules"] == "Client Y" and PJ.users_of("Client Y") == ["B"]
    delete_rules_file("Client Y")
    assert PJ.info(b["id"])["rules"] == "Default" and rules_names() == ["Default"]
    with pytest.raises(ValueError):
        rename_rules_file("Default", "Other")


def _own(pid: str) -> dict:
    return json.loads((PJ.folder(pid) / "project.json").read_text(encoding="utf-8")).get("rule_changes") or {}


def test_a_project_changes_its_own_rules(plans):
    """In a project, set_rule changes that project only, so nobody has to make a rules file in the library first."""
    a, b = PJ.create("A"), PJ.create("B")
    default_door = load_rules()["model3d"]["door_height_mm"]
    paths.set_project(PJ.folder(a["id"]))
    out = set_rule("model3d.door_height_mm", 2700)
    assert out["scope"] == "project" and out["old"] == default_door and out["file"].endswith("project.json")
    set_rule("room_types.pooja", {"fill": [250, 220, 150]})  # a new room type, for this project only
    assert _own("a") == {"model3d": {"door_height_mm": 2700}, "room_types": {"pooja": {"fill": [250, 220, 150]}}}
    assert load_rules()["model3d"]["door_height_mm"] == 2700 and "pooja" in load_rules()["room_types"]
    assert rules_overrides("Default") == {}  # the shared rules file is untouched
    paths.set_project(PJ.folder(b["id"]))
    assert load_rules()["model3d"]["door_height_mm"] == default_door and "pooja" not in load_rules()["room_types"]

    # the shared rules file, when asked: B follows it, A keeps its own value and is told so
    paths.set_project(PJ.folder(a["id"]))
    out = set_rule("model3d.door_height_mm", 2400, scope="rules_file")
    assert out["scope"] == "rules_file" and "keeps its own value" in out["note"]
    assert load_rules()["model3d"]["door_height_mm"] == 2700
    paths.set_project(PJ.folder(b["id"]))
    assert load_rules()["model3d"]["door_height_mm"] == 2400
    reset_rule("model3d.door_height_mm", scope="rules_file")

    # undoing a project's change goes back to its rules file
    paths.set_project(PJ.folder(a["id"]))
    assert reset_rule("model3d.door_height_mm")["reset"] is True
    assert load_rules()["model3d"]["door_height_mm"] == default_door and _own("a") == {"room_types": {"pooja": {"fill": [250, 220, 150]}}}
    # materials are still the library's, finishes still the project's
    assert set_rule("materials.slate", {"name": "Slate", "kind": "floors", "color": [80, 80, 90], "size_mm": 600})["scope"] == "library"
    set_rule("finishes.walls", "slate")
    info = json.loads((plans / "a" / "project.json").read_text(encoding="utf-8"))
    assert info["finishes"]["walls"] == "slate" and "materials" not in info["rule_changes"]
    assert clear_project_rules() == ["room_types.pooja.fill"]
    assert "rule_changes" not in json.loads((plans / "a" / "project.json").read_text(encoding="utf-8"))
    assert load_rules()["finishes"]["walls"] == "slate"  # its material choices stay

    # no project open: the rules file, and no project to change
    paths.set_project(None)
    assert set_rule("walls.interior_mm", 120)["scope"] == "rules_file"
    with pytest.raises(ValueError, match="no project"):
        set_rule("walls.interior_mm", 110, scope="project")
    with pytest.raises(ValueError, match="no project"):
        clear_project_rules()


def test_a_projects_rules_become_a_rules_file(plans):
    a = PJ.create("Gupta flat")
    paths.set_project(PJ.folder(a["id"]))
    set_rule("walls.interior_mm", 120, scope="rules_file")  # Default changes one thing
    set_rule("model3d.door_height_mm", 2700)
    set_rule("windows.height_mm", 1800)
    before = load_rules()
    out = save_project_rules_as("Gupta")
    assert out["rules_file"] == "Gupta" and out["copied_from"] == "Default"
    assert sorted(out["moved"]) == ["model3d.door_height_mm", "windows.height_mm"]
    assert PJ.info(a["id"])["rules"] == "Gupta" and _own(a["id"]) == {}
    assert rules_overrides("Gupta") == {"walls": {"interior_mm": 120}, "model3d": {"door_height_mm": 2700},
                                        "windows": {"height_mm": 1800}}
    after = load_rules()
    assert {k: after[k] for k in ("walls", "model3d", "windows")} == {k: before[k] for k in ("walls", "model3d", "windows")}
    with pytest.raises(ValueError, match="already"):
        save_project_rules_as("gupta")


def test_claude_changes_the_project_rules(plans):
    """The tools Claude uses in a project's chat: set_rule changes the project, get_rules says so."""
    from floorplan import assistant, server

    a = PJ.create("Town house")
    paths.set_project(PJ.folder(a["id"]))
    out = json.loads(server.set_rule("model3d.door_height_mm", 2700))
    assert out["scope"] == "project" and server.S.rules["model3d"]["door_height_mm"] == 2700
    head = server.get_rules().splitlines()[0]
    assert "'Town house'" in head and "'Default'" in head and "model3d.door_height_mm" in head
    out = json.loads(server.save_rules_file("Town house rules"))
    assert out["rules_file"] == "Town house rules" and PJ.info(a["id"])["rules"] == "Town house rules"
    assert "no changes of its own" in server.get_rules().splitlines()[0]
    json.loads(server.reset_rule("model3d.door_height_mm", scope="rules_file"))
    assert server.S.rules["model3d"]["door_height_mm"] != 2700
    text = assistant.instructions(PJ.folder(a["id"]), PJ.info(a["id"]), rules_name="Town house rules")
    assert "change this project only" in text and "add_material makes a new texture" in text
    paths.set_project(None)
    from mcp.server.mcpserver.exceptions import ToolError

    with pytest.raises(ToolError, match="no project"):
        server.save_rules_file("Nothing")


def test_material_changes_reach_projects_through_the_app(plans):
    from floorplan.studio import _running, start
    from test_studio import _call

    a = PJ.create("Villa")
    url = start(None, open_browser=False)
    try:
        _call(url + "api/project/open", {"id": a["id"]})
        d = json.loads(_call(url + "api/material", {"name": "Red oxide", "pattern": "noise", "colors": ["#8b2f23", "#6e231b"],
                                                    "use_for": "floors"})[1])
        mid = d["created"]
        d = json.loads(_call(url + "api/material/update", {"id": mid, "changes": {"colors": ["#7a2a20", "#5a1d16"], "roughness": 0.3}})[1])
        assert d["updated"]["changed"] == ["colors", "roughness"] and d["state"]["materials"][mid]["roughness"] == 0.3
        d = json.loads(_call(url + "api/material/delete", {"id": mid})[1])
        assert d["deleted"]["was_used_by"] == ["project Villa"] and mid not in d["state"]["materials"]
        assert PJ.info(a["id"])["finishes"].get("floors", {}).get("default") != mid
    finally:
        (h := _running.pop("httpd")).shutdown()
        h.server_close()
        _running.clear()


def test_old_materials_move_out_of_the_rules_file(plans):
    studio = plans / "Studio"
    studio.mkdir()
    (studio / "rules.yaml").write_text("walls: {exterior_mm: 250}\nmaterials:\n  my_tile: {name: My tile, kind: floors, "
                                       "color: [200, 40, 40], size_mm: 600}\n", encoding="utf-8")
    R = load_rules()
    assert "my_tile" in R["materials"] and R["walls"]["exterior_mm"] == 250
    assert "materials" not in (studio / "rules.yaml").read_text(encoding="utf-8")
    assert "my_tile" in (studio / "materials.yaml").read_text(encoding="utf-8")
    assert (studio / "rules.yaml.bak").exists()


def test_viewer_html_is_restyled_with_the_project_materials(plans):
    b = PJ.create("B", "flat-3d.html", (EX / "two-bed-flat-3d.html").read_bytes())
    paths.set_project(PJ.folder(b["id"]))
    set_rule("finishes.walls", "exposed_brick")
    PJ.restyle_viewers(PJ.folder(b["id"]), load_rules())
    html = (plans / "b" / "flat-3d.html").read_text(encoding="utf-8")
    data = json.loads(html.split(PJ.VIEWER_MARK, 1)[1].split("</script>", 1)[0])
    assert data["finishes"]["walls"] == "exposed_brick" and "exposed_brick" in data["materials"]


def test_feet_and_inches(plans):
    assert ftin(3810) == "12'-6\"" and ftin(114.3) == "0'-4\""
    plan = Plan.load(EX / "two-bed-flat.json")
    m = build_dxf_for_export(plan, load_rules())
    assert m.header["$INSUNITS"] == 4
    paths.save_settings(units="ft")
    R = load_rules()
    assert R["units"] == "ft"
    doc = build_dxf_for_export(plan, R)
    assert doc.header["$INSUNITS"] == 1 and doc.header["$LUNITS"] == 4
    assert not doc.modelspace().query("DIMENSION")  # dimensions become lines and text in inches
    text = " ".join(e.dxf.text if e.dxftype() == "TEXT" else e.text for e in doc.modelspace().query("TEXT MTEXT"))
    assert "sq ft" in text and "FT-IN" in text and "m²" not in text.replace("(", " ").split("sq ft")[0]
    # the drawing is the same size, in inches instead of millimetres
    from ezdxf import bbox  # a submodule: `import ezdxf` alone loads it only if another test already did

    ext = lambda d: bbox.extents(d.modelspace(), fast=True).size.x  # noqa: E731
    assert ext(doc) == pytest.approx(ext(m) / 25.4, rel=0.02)
    with pytest.raises(ValueError):
        set_rule("units", "ft")  # units are a setting, not a rule


def test_relative_paths_are_in_the_plans_folder(plans, tmp_path, monkeypatch):
    shutil.copy(EX / "two-bed-flat.json", plans / "two-bed-flat.json")
    (plans / "sub").mkdir()
    shutil.copy(EX / "two-storey-house.json", plans / "sub" / "house.json")
    monkeypatch.chdir(tmp_path)  # started somewhere else, as Claude Code does
    s = PlanSession(workdir=plans)
    assert s.open_plan("two-bed-flat.json")["rooms"]
    assert s.path == plans / "two-bed-flat.json"
    s.open_plan("house.json")  # a bare file name is found in a subfolder
    assert s.path == plans / "sub" / "house.json"


def test_studio_projects_api(plans):
    from floorplan.studio import _running, start
    from test_studio import _call

    url = start(None, open_browser=False)
    try:
        st = json.loads(_call(url + "api/state")[1])
        assert st["projects"] == [] and st["project"] is None and st["units"] == "m"
        dxf = "data:application/dxf;base64," + base64.b64encode((EX / "two-bed-flat.dxf").read_bytes()).decode()
        d = json.loads(_call(url + "api/project/new", {"name": "Gupta flat", "source_name": "gupta.dxf", "data": dxf})[1])
        assert d["created"]["id"] == "gupta-flat" and d["state"]["project"]["id"] == "gupta-flat"
        assert d["state"]["plan"]["rel"].startswith("gupta-flat/")
        d = json.loads(_call(url + "api/finish", {"slot": "floors", "material": "oak_planks"})[1])
        assert d["state"]["project"]["finishes"]["floors"]["default"] == "oak_planks"
        d = json.loads(_call(url + "api/rulesfile/new", {"name": "Client X", "copy_from": "Default"})[1])
        assert [r["name"] for r in d["state"]["rules_files"]] == ["Default", "Client X"]
        d = json.loads(_call(url + "api/project/rules", {"id": "gupta-flat", "rules": "Client X"})[1])
        assert d["state"]["project"]["rules"] == "Client X"
        d = json.loads(_call(url + "api/rule", {"key": "walls.exterior_mm", "value": 300, "rules_file": "Client X"})[1])
        assert d["state"]["project_rules"]["walls"]["exterior_mm"] == 300
        # the project's Rules tab changes the project only
        d = json.loads(_call(url + "api/rule", {"key": "model3d.door_height_mm", "value": 2700, "scope": "project"})[1])
        st = d["state"]
        assert st["project_changed"] == ["model3d.door_height_mm"] and st["project_rules"]["model3d"]["door_height_mm"] == 2700
        assert st["project_base"]["model3d"]["door_height_mm"] != 2700 and st["project_base"]["walls"]["exterior_mm"] == 300
        assert "door_height_mm" not in json.dumps(st["rules_files"])  # no rules file changed
        d = json.loads(_call(url + "api/project/rules/save", {"name": "Gupta"})[1])
        assert d["saved"]["rules_file"] == "Gupta" and d["state"]["project"]["rules"] == "Gupta"
        assert d["state"]["project_changed"] == [] and d["state"]["project_rules"]["model3d"]["door_height_mm"] == 2700
        _call(url + "api/rule", {"key": "walls.interior_mm", "value": 120})
        d = json.loads(_call(url + "api/project/rules/clear", {})[1])
        assert d["cleared"] == ["walls.interior_mm"] and d["state"]["project_changed"] == []
        _call(url + "api/project/rules", {"id": "gupta-flat", "rules": "Client X"})
        d = json.loads(_call(url + "api/settings", {"units": "ft", "sidebar": "closed"})[1])
        assert d["state"]["units"] == "ft" and d["state"]["sidebar"] == "closed"
        with pytest.raises(urllib.error.HTTPError) as e:
            _call(url + "api/settings", {"units": "cubits"})
        assert e.value.code == 400
        files = json.loads(_call(url + "api/files")[1])
        assert all(f["path"].startswith("gupta-flat/") for g in files["groups"] for f in g["files"])
        assert json.loads(_call(url + "api/files?scope=other")[1])["groups"] == []
    finally:
        (h := _running.pop("httpd")).shutdown()
        h.server_close()
        _running.clear()
    # the app opens the last project again next time
    assert paths.settings()["last_project"] == "gupta-flat"


def test_claude_panel_carries_on_with_the_project_plan(plans, monkeypatch):
    """Each message to the Claude panel starts the tools afresh. They must open the plan the chat was working on,
    or the second message ("add furniture") finds no rooms."""
    import importlib

    from floorplan import assistant, server

    p = PJ.create("Town house")
    f = PJ.folder(p["id"])
    shutil.copy(EX / "two-bed-flat.json", f / "town-house.json")
    assert assistant.latest_plan(f) == f / "town-house.json"  # project.json is not a plan
    chat = assistant.Chat(scope=p["id"])
    env = chat.tool_env()
    assert env["FLOORPLAN_PLAN"] == str(f / "town-house.json") and env["FLOORPLAN_PROJECT"] == str(f)
    assert "town-house.json is open already" in assistant.instructions(f, PJ.info(p["id"]), plan=f / "town-house.json")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    srv = importlib.reload(server)  # as a new tool server starts
    try:
        assert srv.S.plan.rooms and srv.S.path == f / "town-house.json"
    finally:
        monkeypatch.delenv("FLOORPLAN_PLAN")
        importlib.reload(server)


FAKE_CLAUDE = r'''
import json, sys
a = sys.argv[1:]
text = sys.stdin.read()
sid = a[a.index("--resume") + 1] if "--resume" in a else None
out = lambda **e: print(json.dumps(e), flush=True)
if sid == "gone":
    out(type="result", subtype="error_during_execution", is_error=True, session_id=sid,
        startup_failure_reason="resume_target_not_found")
    sys.exit(1)
sid = sid or "session-1"
out(type="system", subtype="init", session_id=sid, mcp_servers=[])
out(type="assistant", message={"id": "m1", "content": [{"type": "tool_use", "id": "t1", "name": "mcp__floorplan-cad__preview", "input": {}}]})
out(type="user", message={"content": [{"type": "tool_result", "tool_use_id": "t1", "content": [
    {"type": "image", "source": {"data": "iVBORw0KGgo=", "media_type": "image/png"}}]}]})
out(type="assistant", message={"id": "m2", "content": [{"type": "text", "text": f"[{sid}] {text}"}]})
out(type="result", subtype="success", session_id=sid)
'''


def _wait_done(chat):
    import time

    for _ in range(200):
        if not chat.running:
            return chat.snapshot()
        time.sleep(0.05)
    raise AssertionError("the chat never finished")


def test_chat_is_kept_when_the_app_closes(plans, tmp_path, monkeypatch):
    """A project's chat (its messages, pictures and Claude's conversation) is saved, so after the app opens again
    it's still there and the next message carries on the same conversation."""
    import sys

    from floorplan import assistant

    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE, encoding="utf-8")
    monkeypatch.setattr(assistant, "claude_command", lambda: [sys.executable, str(fake)])
    p = PJ.create("Town house")
    c = assistant.Chat(p["id"])
    c.send("draw a house")
    s = _wait_done(c)
    assert s["items"][-1]["text"] == "[session-1] draw a house" and c.session == "session-1"
    key = s["items"][1]["images"][0]
    # the app is closed and opened again
    c2 = assistant.Chat(p["id"])
    assert [i["kind"] for i in c2.items] == ["user", "tool", "text"] and c2.session == "session-1"
    assert c2.image(key) == (base64.b64decode("iVBORw0KGgo="), "image/png")
    c2.send("add furniture")
    assert _wait_done(c2)["items"][-1]["text"] == "[session-1] add furniture"  # resumed, not a new conversation
    assert assistant.Chat("").items == []  # each project (and the library) has its own chat
    # Claude Code no longer has the conversation: a new one starts, and the message is not lost
    c2.session = "gone"
    c2.send("add a door")
    s = _wait_done(c2)
    assert "couldn't find the earlier conversation" in s["items"][-2]["text"]
    assert s["items"][-1]["text"] == "[session-1] add a door"
    # New chat forgets it, on disk too
    c2.reset()
    assert assistant.Chat(p["id"]).items == [] and not (paths.studio_dir() / "chats" / p["id"]).exists()


def test_dxf_pictures_in_colour_and_black_and_white(plans):
    """A DXF's picture used to paint everything black, so filled rooms showed as black blocks. Now it shows the
    file's own colours, or black lines on white with the room fills left out."""
    import numpy as np
    from PIL import Image

    from floorplan import library as LIB

    shutil.copy(EX / "two-bed-flat.dxf", plans / "flat.dxf")

    def look(view):
        px = np.asarray(Image.open(LIB.picture(plans / "flat.dxf", view)).convert("RGB")).astype(int)
        coloured = (px.max(axis=2) - px.min(axis=2) > 40).mean()  # share of clearly coloured pixels
        black = (px.max(axis=2) < 60).mean()
        return coloured, black

    colour, bw = look("dollhouse"), look("bw")
    assert colour[0] > 0.05  # the room fills show in their colours
    assert bw[0] < 0.001  # only black, white and greys
    assert bw[1] < 0.15  # rooms aren't black blocks: lines and wall poché only


def test_a_3d_dxf_is_pictured_in_3d(tmp_path, monkeypatch):
    """export_3d(dxf) and "Download 3D as CAD" write the same MESH file; drawn flat from above it was only a tangle
    of triangle edges, so the app (and Claude's view_file) picture it in 3D instead."""
    monkeypatch.setenv("FLOORPLAN_WORKDIR", str(tmp_path))
    from floorplan import library as LIB
    from floorplan.session import PlanSession

    s = PlanSession()
    s.new_plan("Cube")
    s.add_room("Living", "living", 0, 0, 4000, 3500)
    s.add_door("Living", "outside", side="S")
    s.save_plan(str(tmp_path / "cube.json"))
    flat = Path(s.export(str(tmp_path / "cube.dxf"), force=True)["file"])
    solid = Path(s.export_3d("dxf", str(tmp_path / "cube-3d.dxf"), force=True)["file"])

    assert LIB.describe(flat).get("three_d") is False
    info = LIB.describe(solid)
    assert info["three_d"] and info["solids"] > 3 and info["made_from_plan"].endswith("cube.json")
    model = LIB.dxf_model(solid)
    assert model is not None and {p.kind for p in model.parts} >= {"3d-wall", "3d-door"}
    assert abs(model.bounds[1][0] - model.bounds[0][0] - 4000) < 400  # millimetres, as written
    pic3d, flat_pic = LIB.picture(solid), LIB.picture(solid, "bw")  # the 3D picture, and the old flat drawing
    assert pic3d.exists() and flat_pic.exists() and pic3d != flat_pic
    assert LIB.picture(flat) == LIB.picture(flat, "color")  # a 2D drawing is still drawn flat
    # the DXF itself opens in the orbitable viewer: its own parts and colours, nothing from the plan
    from floorplan.viewer import dxf_model_json, dxf_viewer_page

    mj = dxf_model_json(solid)
    assert mj["from_file"] == "cube-3d.dxf" and len(mj["parts"]) == len(model.parts) and not mj["rooms"]
    assert {"wall", "door"} <= {p["kind"] for p in mj["parts"]}
    assert "cube-3d.dxf" in dxf_viewer_page(solid, inline_engine=False) and dxf_viewer_page(flat) is None
    # the app's pages get a 2D drawing and a plan as SVG, sharp at any size; Claude's view_file still gets a PNG
    for f in (flat, tmp_path / "cube.json"):
        svg = LIB.picture(f, vector=True)
        assert svg.suffix == ".svg" and "<svg" in svg.read_text(encoding="utf-8")[:2000]
        assert LIB.picture(f).suffix == ".png"
