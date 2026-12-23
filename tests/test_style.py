"""My style (style.py): the notes about how the person likes their plans, Claude's two tools and the app's pages."""

import json
import urllib.error
import urllib.request

import pytest

from floorplan import assistant, server, style
from floorplan import projects as PJ
from floorplan.paths import project_info, set_project


@pytest.fixture()
def project(studio, tmp_path, monkeypatch):
    monkeypatch.setenv("FLOORPLAN_WORKDIR", str(tmp_path / "plans"))
    monkeypatch.setattr(server.S, "path", None)
    set_project(None)  # one an earlier test left open
    f = PJ.folder(PJ.create("Sharma house")["id"])
    yield f
    set_project(None)


def test_general_and_project_notes_are_kept_apart(project):
    style.add("Kitchen in the south-east corner.", "vastu")
    style.add("No stairs in the living room.", "layout", project)
    assert [n["text"] for n in style.notes()] == ["Kitchen in the south-east corner."]
    assert [n["text"] for n in style.notes(project)] == ["No stairs in the living room."]
    other = PJ.folder(PJ.create("Other house")["id"])
    text = style.for_claude(other)
    assert "Kitchen" in text and "stairs" not in text
    assert "stairs" in style.for_claude(project)
    PJ.rename(project.name, "Renamed")  # the rest of project.json and the notes leave each other alone
    assert style.notes(project) and project_info(project)["name"] == "Renamed"


def test_same_note_twice_and_replacing(studio):
    a = style.add("White kitchens")["note"]
    assert style.add("white kitchens.")["did"] == "already" and len(style.notes()) == 1
    done = style.add("Grey kitchens", replaces=[a["id"]])
    assert [n["text"] for n in style.notes()] == ["Grey kitchens"]
    style.undo(done)
    assert [n["text"] for n in style.notes()] == ["White kitchens"]
    with pytest.raises(KeyError):
        style.add("Blue kitchens", replaces=["nope"])
    assert len(style.notes()) == 1


def test_limits(studio):
    for bad in ("", "   ", "x" * 301):
        with pytest.raises(ValueError):
            style.add(bad)
    with pytest.raises(ValueError):
        style.add("fine", "colours of the wind")
    for i in range(style.MAX_NOTES):
        style.add(f"note {i}")
    with pytest.raises(ValueError, match="already"):
        style.add("one more")


def test_a_file_edited_by_hand(studio):
    studio.mkdir(parents=True, exist_ok=True)
    f = style.style_file()
    f.write_text("notes:\n- Big windows\n- {text: Teak doors, topic: nonsense}\n- 7\n- {topic: layout}\n", encoding="utf-8")
    assert [(n["text"], n["topic"]) for n in style.notes()] == [("Big windows", "other"), ("Teak doors", "other")]
    f.write_text("notes: [oops", encoding="utf-8")
    with pytest.raises(ValueError, match="can't be read"):
        style.add("x")  # never written over a file that can't be read
    assert f.read_text(encoding="utf-8") == "notes: [oops"
    assert "couldn't be read" in assistant.instructions(studio)  # the chat still starts, and Claude says so


def test_claude_reads_them_first_and_saves_them(project):
    with pytest.raises(Exception, match="no project is open"):
        server.remember_preference("No stairs in the living room", "project")
    out = json.loads(server.remember_preference("Kitchen in the south-east corner", "general", "vastu"))
    assert out["did"] == "add" and out["note"]["by"] == "claude"
    assert "Kitchen in the south-east" in server.get_rules()
    assert any("Kitchen" in ln for ln in json.loads(server.new_plan("Notes"))["style_notes"])
    set_project(project)
    json.loads(server.remember_preference("No stairs in the living room", "project"))
    assert "No stairs" in server.get_rules()
    assert "Kitchen" in assistant.instructions(project, PJ.info(project.name))
    assert "No stairs" in assistant.instructions(project, PJ.info(project.name))
    assert "No stairs" not in assistant.instructions(project.parent)
    json.loads(server.forget_preference(out["note"]["id"]))
    assert "Kitchen" not in server.get_rules() and style.notes() == []


def test_claude_desktop_follows_the_plans_own_project(project):
    """There no project is open: the open plan's folder says which house it is."""
    style.add("No stairs in the living room", "layout", project)
    set_project(None)
    server.S.new_plan("Plan")
    server.S.save_plan(str(project / "plan.json"))
    assert any("No stairs" in ln for ln in json.loads(server.open_plan(str(project / "plan.json")))["style_notes"])


def test_undo_in_the_chat(project):
    c = assistant.Chat(project.name)
    set_project(project)
    for n, text in enumerate((server.remember_preference("Teak doors", "general"),
                              json.dumps({"result": server.remember_preference("One big hall", "project")}))):
        with c.cond:
            c._event({"type": "assistant", "message": {"id": f"m{n}", "content": [
                {"type": "tool_use", "id": f"t{n}", "name": "mcp__floorplan__remember_preference", "input": {}}]}})
            c._event({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": f"t{n}", "content": [{"type": "text", "text": text}]}]}})
    style.add("Mine, added since")
    c.undo_style("t0")
    c.undo_style("t1")
    assert [n["text"] for n in style.notes()] == ["Mine, added since"] and style.notes(project) == []
    with pytest.raises(ValueError, match="undone"):
        c.undo_style("t0")
    assert assistant.Chat(project.name).items[0]["undone"]  # still so when the app opens again


def test_the_apps_pages(project):
    from floorplan.studio import _running, start

    url = start(open_browser=False).rstrip("/")
    _running["studio"].open_project(project.name) if "studio" in _running else None

    def post(what, **body):
        req = urllib.request.Request(f"{url}/api/style/{what}", json.dumps(body).encode(), {"Content-Type": "application/json"})
        try:
            return json.loads(urllib.request.urlopen(req).read())["state"]["style"]
        except urllib.error.HTTPError as e:
            return json.loads(e.read())["error"]

    assert post("add", text="Teak doors", topic="materials")["general"][0]["by"] == "you"
    own = post("add", text="One big hall", topic="layout", project=True)["project"][0]
    assert post("edit", id=own["id"], text="One very big hall", topic="layout", project=True)["project"][0]["text"] == "One very big hall"
    s = post("general", id=own["id"], project=True)
    assert s["project"] == [] and [n["text"] for n in s["general"]] == ["Teak doors", "One very big hall"]
    assert len(post("delete", id=s["general"][0]["id"])["general"]) == 1
    assert "removed" in post("delete", id="nope")
    style.style_file().write_text("notes: [oops", encoding="utf-8")
    assert "can't be read" in json.loads(urllib.request.urlopen(f"{url}/api/state").read())["style"]["problem"]


def test_a_chat_that_goes_on_hears_about_changed_notes(project):
    c = assistant.Chat(project.name)
    n = style.add("Teak doors")["note"]
    assert c.with_style("hello", project) == "hello"  # new: they are in its instructions
    c.session = "s1"
    assert c.with_style("hello", project) == "hello"
    with c.cond:
        c._save()
    style.remove(n["id"])
    c = assistant.Chat(project.name)  # also after the app was closed in between
    sent = c.with_style("hello", project)
    assert "no style notes any more" in sent and sent.endswith("\n\nhello")
    assert c.with_style("hello", project) == "hello"
    style.add("One big hall", project=project)
    assert "One big hall" in c.with_style("hello", project)
