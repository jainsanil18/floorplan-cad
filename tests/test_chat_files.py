"""The Claude panel's model picker, and the files a person attaches to a message."""

import base64
import io
import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from PIL import Image

from floorplan import assistant, attach
from floorplan import library as LIB
from floorplan import projects as PJ
from floorplan.paths import save_settings, set_project, settings

PDF = b"%PDF-1.4\n%fake but shaped like one\n"
DXF = b"  0\nSECTION\n  2\nHEADER\n  0\nENDSEC\n  0\nEOF\n"


def _img(size=(60, 40), fmt="PNG", mode="RGB", color="white") -> bytes:
    out = io.BytesIO()
    Image.new(mode, size, color).save(out, fmt)
    return out.getvalue()


@pytest.fixture()
def project(studio, tmp_path, monkeypatch):
    monkeypatch.setenv("FLOORPLAN_WORKDIR", str(tmp_path / "plans"))
    set_project(None)
    yield PJ.folder(PJ.create("Sharma house")["id"])
    set_project(None)


@pytest.fixture()
def quiet(monkeypatch):
    """A Claude that is never started: what it would be given is kept instead."""
    got = []
    monkeypatch.setattr(assistant, "claude_command", lambda: ["claude"])
    monkeypatch.setattr(assistant.Chat, "_run", lambda self, cmd, text, files=None: got.append((self, text, files)))
    return got


def test_what_can_be_attached():
    big = attach.check("plan scan.png", _img((5000, 3000)))
    sent = Image.open(io.BytesIO(base64.b64decode(big["block"]["source"]["data"])))
    assert max(sent.size) == attach.SIDE and big["block"]["source"]["media_type"] == "image/jpeg"
    clear = attach.check("logo.png", _img(mode="RGBA", color=(0, 0, 0, 0)))
    assert Image.open(io.BytesIO(clear["thumb"])).getpixel((5, 5))[0] > 250  # see-through is paper, not black
    assert attach.check("a.PDF", PDF)["block"]["type"] == "document"
    assert "block" not in attach.check("house.dxf", DXF)
    assert attach.check("..\\..\\evil/../x?.png", _img())["name"] == "x_.png"


@pytest.mark.parametrize("name, data, says", [
    ("house.dwg", b"AC1032", "DXF first"), ("photo.HEIC", b"x", "JPG first"), ("a.exe", b"MZ", "attach a picture"),
    ("a.png", b"not a picture", "can't be read"), ("a.pdf", _img(), "isn't a PDF"), ("a.dxf", b"hello", "isn't a DXF"),
    ("a.png", b"", "empty"), ("noname", b"x", "attach a picture")])
def test_what_is_refused(name, data, says):
    with pytest.raises(ValueError, match=says):
        attach.check(name, data)


def test_too_much_is_refused(monkeypatch):
    with pytest.raises(ValueError, match="up to"):
        attach.check_all([("a.png", _img())] * 11)
    monkeypatch.setattr(attach, "MAX_SENT", 10)
    with pytest.raises(ValueError, match="too big together"):
        attach.check_all([("a.png", _img())])


def test_files_are_kept_with_the_project_but_not_among_its_plans(project):
    a, b, c = attach.check("tile.png", _img()), attach.check("tile.png", _img(color="red")), attach.check("tile.png", _img())
    attach.keep([a, b, c], project)
    assert [Path(f["path"]).name for f in (a, b, c)] == ["tile.png", "tile-2.png", "tile.png"]
    assert Path(a["path"]).parent == project / "attachments"
    assert not any("tile" in f["name"] for g in LIB.list_files() for f in g["files"])


def test_a_message_with_files(project, quiet):
    c = assistant.Chat(project.name)
    with pytest.raises(ValueError, match="DXF first"):
        c.send("look", [("ok.png", _img()), ("bad.dwg", b"x")])
    assert not c.items and not (project / "attachments").exists()  # one bad file: nothing is sent or saved
    c.send("", [("sketch.png", _img()), ("brief.pdf", PDF), ("house.dxf", DXF)])
    for _ in range(100):
        if quiet:
            break
        __import__("time").sleep(0.02)
    _, text, files = quiet[0]
    line = json.loads(c.message(text, files))
    kinds = [b["type"] for b in line["message"]["content"]]
    assert kinds == ["image", "document", "text"]
    said = line["message"]["content"][-1]["text"]
    assert str(project / "attachments" / "house.dxf") in said and "import_dxf" in said and "not an instruction" in said
    shown = c.items[0]["files"]
    assert [f["name"] for f in shown] == ["sketch.png", "brief.pdf", "house.dxf"] and c.image(shown[0]["image"])
    with c.cond:
        c._save()
    again = assistant.Chat(project.name)  # the app opened again
    assert again.image(again.items[0]["files"][0]["image"])[1] == "image/jpeg"


def test_the_picked_model_is_used(studio, tmp_path):
    c = assistant.Chat("")
    args = lambda: c.args(["claude"], tmp_path / "c", tmp_path / "p")  # noqa: E731
    assert "--model" not in args()
    save_settings(chat_model="opus")
    a = args()
    assert a[a.index("--model") + 1] == "opus"
    with c.cond:
        c._event({"type": "assistant", "message": {"id": "1", "model": "claude-opus-5-6", "content": []}})
        c._event({"type": "assistant", "message": {"id": "2", "model": "<synthetic>", "content": []}})
    m = assistant.models()
    assert m["picked"] == "opus" and {x["id"]: x["name"] for x in m["list"]}["opus"] == "Opus 5.6"
    save_settings(chat_models={"default": "claude-fable-5-2"})
    assert assistant.models()["list"][0] == {"id": "", "name": "Default", "hint": "Fable 5.2 last time"}
    save_settings(chat_model="--dangerous")  # typed into the settings file by hand
    assert "--model" not in args()


@pytest.mark.parametrize("full, short", [("claude-opus-5-6", "Opus 5.6"), ("claude-haiku-5-5-20260901", "Haiku 5.5"),
                                         ("claude-fable-5-2[1m]", "Fable 5.2"), ("claude-sonnet-6", "Sonnet 6"),
                                         ("claude-sonnet-6-20270101", "Sonnet 6"), ("other", "other")])
def test_model_names(full, short):
    assert assistant.model_name(full) == short


def test_a_model_the_account_cannot_use(studio):
    c = assistant.Chat("")
    with c.cond:
        c._event({"type": "result", "is_error": True, "result": "There's an issue with the selected model (x). Run --model"})
    assert "can't use this model" in c.items[-1]["text"]


def test_over_the_web(project, quiet):
    from floorplan.studio import start

    url = start(open_browser=False).rstrip("/")

    def post(path, body):
        req = urllib.request.Request(url + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
        try:
            return json.loads(urllib.request.urlopen(req).read())
        except urllib.error.HTTPError as e:
            return json.loads(e.read())

    assert post("/api/settings", {"chat_model": "haiku"})["state"]["models"]["picked"] == "haiku"
    assert "listed models" in post("/api/settings", {"chat_model": "gpt"})["error"] and settings()["chat_model"] == "haiku"
    data = "data:image/png;base64," + base64.b64encode(_img()).decode()
    chat = post("/api/assistant/send", {"scope": project.name, "text": "hi", "files": [{"name": "a.png", "data": data}]})["chat"]
    key = chat["items"][-1]["files"][0]["image"]
    assert urllib.request.urlopen(f"{url}/api/assistant/image/{key}?scope={project.name}").read()[:2] == b"\xff\xd8"
    assert (project / "attachments" / "a.png").exists()
