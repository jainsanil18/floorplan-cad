"""The plans folder as a library: grouping, a page and a picture per file, the app's file routes,
rules shared as a file, and Claude's list_files / view_file tools."""

import asyncio
import json
import re
import shutil
import sys
import urllib.error
from pathlib import Path

import pytest

from floorplan import library as LIB
from floorplan.model import Plan
from floorplan.rules import defaults, load_rules

from test_studio import _call

ROOT = Path(__file__).resolve().parents[1]
HOUSE = ROOT / "examples" / "two-storey-house.json"


@pytest.fixture()
def plans(tmp_path, monkeypatch, studio):
    """A plans folder with a plan, its exports under the plan's name in a subfolder, a DXF and a stray file."""
    from floorplan.export import build_dxf
    from floorplan.model3d import build_model3d
    from floorplan.render3d import export_glb

    d = tmp_path / "plans"
    (d / "out").mkdir(parents=True)
    monkeypatch.setenv("FLOORPLAN_WORKDIR", str(d))
    shutil.copy(HOUSE, d / "house.json")
    plan, rules = Plan.load(HOUSE), load_rules()
    build_dxf(plan, rules).saveas(d / "house.dxf")
    export_glb(build_model3d(plan, rules), d / "out" / "two-storey-house.glb")
    (d / "notes.txt").write_text("hello", encoding="utf-8")
    (d / "Studio").mkdir()
    (d / "Studio" / "rules.yaml").write_text("walls: {}\n", encoding="utf-8")
    return d


def test_files_are_grouped_by_plan(plans):
    groups = {g["group"]: g for g in LIB.list_files()}
    house = groups["house"]
    assert house["plan"] == "Two Storey House"
    # exports named after the plan (not the file) still join it; settings are left out
    assert [f["path"] for f in house["files"]] == ["house.json", "house.dxf", "out/two-storey-house.glb"]
    assert "notes" in groups and not any("Studio" in f["path"] for g in groups.values() for f in g["files"])
    assert LIB.sibling_plan(plans / "out" / "two-storey-house.glb") == plans / "house.json"


def test_files_are_labelled_in_plain_words(plans):
    from floorplan.cad3d import export_dxf3d
    from floorplan.model3d import build_model3d

    export_dxf3d(build_model3d(Plan.load(HOUSE), load_rules()), plans / "two-storey-house-3d.dxf")
    shutil.copy(plans / "two-storey-house-3d.dxf", plans / "house-model.dxf")  # told by what is in it, not by its name
    for name in ("house.png", "house-3d-dollhouse.png", "house-3d-south.png", "house-drawing.png", "house-3d.html", "house.ifc",
                 "two-storey-house-south-render.png", "two-storey-house-a.dxf", "two-storey-house-sun-2026-12-21.dxf",
                 "house-rooms.csv", "out/house.png"):
        (plans / name).write_text("", encoding="utf-8")
    house = next(g for g in LIB.list_files() if g["group"] == "house")
    labels = {f["path"]: f["label"] for f in house["files"]}
    assert labels == {
        "house.json": "2D and 3D plan", "house.dxf": "2D DXF", "two-storey-house-3d.dxf": "3D DXF", "house-model.dxf": "3D DXF · Model",
        "house.png": "2D picture", "house-3d-dollhouse.png": "3D picture", "house-3d-south.png": "3D picture · South side",
        "house-drawing.png": "2D picture · Imported drawing", "house-3d.html": "3D web page", "house.ifc": "BIM model (IFC)",
        "two-storey-house-south-render.png": "2D picture · South elevation · in colour", "two-storey-house-a.dxf": "2D DXF · Section A",
        "two-storey-house-sun-2026-12-21.dxf": "2D DXF · Sun study", "house-rooms.csv": "Table (CSV) · Rooms",
        "out/two-storey-house.glb": "3D model (GLB)"} | ({"out/house.png": labels["out/house.png"]} if "out/house.png" in labels else {})
    assert len(set(labels.values())) == len(labels)  # never two the same


def test_a_dxf_is_drawn_fast_in_colour_and_in_black(plans, monkeypatch):
    """The app draws DXFs with ezdxf's own SVG writer; matplotlib took six to thirty seconds a file."""
    import floorplan.importer as importer

    monkeypatch.setattr(importer, "drawing_picture", lambda *a, **k: pytest.fail("drawn the slow way"))
    colour = LIB.picture(plans / "house.dxf", vector=True).read_text(encoding="utf-8")
    black = LIB.picture(plans / "house.dxf", "bw", vector=True).read_text(encoding="utf-8")

    def used(svg):  # the colours in it, apart from the white page
        return {c.lower() for c in re.findall(r"#[0-9a-fA-F]{6}", svg)} - {"#ffffff"}

    assert "<svg" in colour and len(used(colour)) > 3
    assert "<svg" in black and used(black) == {"#000000"}


def test_paths_stay_in_the_plans_folder(plans):
    assert LIB.resolve("two-storey-house.glb") == (plans / "out" / "two-storey-house.glb").resolve()  # a bare name
    for bad in ("../outside.json", str(ROOT / "README.md")):
        with pytest.raises(ValueError):
            LIB.resolve(bad)
    with pytest.raises(FileNotFoundError):
        LIB.resolve("missing.json")


def test_each_kind_of_file_is_described_and_pictured(plans):
    d = LIB.describe(plans / "house.json")
    assert d["kind"] == "plan" and d["name"] == "Two Storey House" and len(d["storeys"]) == 2 and d["stairs"] == 1
    assert {"rooms", "carpet_area_m2", "errors", "warnings", "furniture"} <= set(d)
    d = LIB.describe(plans / "house.dxf")
    assert d["kind"] == "drawing" and d["units"] == "mm" and d["entities"] > 50 and "A-WALL" in d["layers"]
    d = LIB.describe(plans / "out" / "two-storey-house.glb")
    assert d["parts"] > 10 and d["made_from_plan"] == "house.json"
    assert LIB.describe(plans / "notes.txt")["kind"] == "file"
    for f in ("house.json", "house.dxf", "out/two-storey-house.glb"):
        pic = LIB.picture(plans / f)
        assert pic.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert LIB.picture(plans / "house.json", three_d=True) != LIB.picture(plans / "house.json")
    assert LIB.picture(plans / "notes.txt") is None


def test_app_file_routes_and_rules_file(plans, studio):
    from floorplan.studio import _running, start

    url = start(None, open_browser=False)
    try:
        files = json.loads(_call(url + "api/files")[1])
        assert files["groups"][0]["files"] and files["folder"] == str(plans)
        assert b"/api/file?path=" in _call(url + "file?path=house.json")[1]
        assert json.loads(_call(url + "api/file?path=house.dxf")[1])["kind"] == "drawing"
        assert _call(url + "api/file/picture?path=house.json")[1][:4] == b"\x89PNG"
        assert b"Two Storey House" in _call(url + "viewer?plan=house.json")[1]
        assert _call(url + "raw?path=notes.txt")[1] == b"hello"
        for bad in ("raw?path=../../etc/passwd", "raw?path=Studio%2F..%2F..%2Fx"):
            with pytest.raises(urllib.error.HTTPError) as e:
                _call(url + bad)
            assert e.value.code in (400, 404)
        state = json.loads(_call(url + "api/state")[1])
        assert state["files"]["plans_folder"] == str(plans) and "connected" in state["claude"]
        _call(url + "api/file/show", {"path": "house.json"})
        assert json.loads(_call(url + "api/state")[1])["plan"]["name"] == "Two Storey House"
        # rules shared as a file: load someone's changes; bad files are refused and change nothing
        _call(url + "api/rule", {"key": "text.title_height_mm", "value": 7.5})
        d = json.loads(_call(url + "api/rules/load", {"text": "walls:\n  exterior_mm: 300\n"})[1])
        assert d["loaded"] == ["walls"] and d["state"]["rules"]["walls"]["exterior_mm"] == 300
        assert b"exterior_mm: 300" in _call(url + "api/rules/download")[1]
        for text in ("not: [valid", "nonsense_section: 1", "- a list"):
            with pytest.raises(urllib.error.HTTPError) as e:
                _call(url + "api/rules/load", {"text": text})
            assert e.value.code == 400
        assert load_rules()["walls"]["exterior_mm"] == 300
        assert "title_height_mm: 7.5" in (studio / "rules.yaml.bak").read_text()  # the old rules are kept
        assert load_rules()["text"]["title_height_mm"] == defaults()["text"]["title_height_mm"]  # and replaced, not merged
    finally:
        (h := _running.pop("httpd")).shutdown()
        h.server_close()
        _running.clear()
    assert defaults()["walls"]["exterior_mm"] != 300


def test_claude_connect_writes_its_config(plans, studio, tmp_path, monkeypatch):
    from floorplan.studio import _running, claude_status, start

    cfg = tmp_path / "claude" / "claude_desktop_config.json"
    monkeypatch.setenv("FLOORPLAN_CLAUDE_CONFIG", str(cfg))
    assert not claude_status()["connected"]
    url = start(None, open_browser=False)
    try:
        d = json.loads(_call(url + "api/claude/connect", {})[1])
        assert "Added Floorplan CAD" in d["message"] and d["state"]["claude"]["config"]
        assert json.loads(cfg.read_text())["mcpServers"]["floorplan-cad"]["env"]["FLOORPLAN_WORKDIR"] == str(plans)
    finally:
        (h := _running.pop("httpd")).shutdown()
        h.server_close()
        _running.clear()


def test_the_app_downloads_the_3d_model_as_a_cad_file(plans):
    import io
    import urllib.request

    import ezdxf

    from floorplan.studio import _running, start

    url = start(None, open_browser=False)
    try:
        for f in ("house.json", "out/two-storey-house.glb"):  # from the plan, and from a 3D file made from it
            with urllib.request.urlopen(url + "api/file/cad3d?path=" + f, timeout=120) as r:
                assert r.headers["Content-Disposition"] == 'attachment; filename="two-storey-house-3d.dxf"'
                doc = ezdxf.read(io.StringIO(r.read().decode("utf-8")))
            assert len(doc.modelspace().query("MESH")) > 10 and "3D-FIRST-FLOOR-WALL" in doc.layers
        stray = plans / "out" / "loose.glb"  # a GLB from elsewhere: converted as it is
        shutil.copy(plans / "out" / "two-storey-house.glb", stray)
        with urllib.request.urlopen(url + "api/file/cad3d?path=out/loose.glb", timeout=120) as r:
            assert 'filename="loose-3d.dxf"' in r.headers["Content-Disposition"]
            assert len(ezdxf.read(io.StringIO(r.read().decode("utf-8"))).modelspace().query("MESH")) > 10
        for bad in ("notes.txt", "../secret.json"):
            with pytest.raises(urllib.error.HTTPError) as e:
                _call(url + "api/file/cad3d?path=" + bad)
            assert e.value.code == 400
        assert not list(plans.rglob("*-3d.dxf"))  # downloaded, not saved into the plans folder
    finally:
        (h := _running.pop("httpd")).shutdown()
        h.server_close()
        _running.clear()


def test_claude_tools_go_through_the_files(plans):
    from mcp.server.mcpserver import Image

    from floorplan import server

    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert {"list_files", "view_file", "open_studio"} <= names
    groups = json.loads(server.list_files())["groups"]
    assert any(g["plan"] == "Two Storey House" for g in groups)
    out = server.view_file("house.json")
    assert isinstance(out[0], Image) and json.loads(out[1])["name"] == "Two Storey House"
    out = server.view_file("two-storey-house.glb")
    assert isinstance(out[0], Image) and json.loads(out[1])["made_from_plan"] == "house.json"
    with pytest.raises(Exception):
        server.view_file("../secret.json")
    assert "?file=house.json" in json.loads(server.open_studio(file="house.json"))["studio"]
    from floorplan.studio import _running

    if _running.get("httpd"):
        (h := _running.pop("httpd")).shutdown()
        h.server_close()
        _running.clear()


# ---- the app and the Claude extension share one folder; the app installs the extension ---------------

def _fake_claude(tmp_path, monkeypatch, version="0.2.0", folder=None):
    """A Claude Desktop settings folder with the extension installed (or not, when version is None)."""
    from floorplan.paths import EXTENSION_ID

    cdir = tmp_path / "Claude"
    monkeypatch.setenv("FLOORPLAN_CLAUDE_CONFIG", str(cdir / "claude_desktop_config.json"))
    if version:
        (cdir / "Claude Extensions" / EXTENSION_ID).mkdir(parents=True)
        (cdir / "Claude Extensions" / EXTENSION_ID / "manifest.json").write_text(json.dumps({"version": version}))
        (cdir / "Claude Extensions Settings").mkdir()
        (cdir / "Claude Extensions Settings" / f"{EXTENSION_ID}.json").write_text(
            json.dumps({"isEnabled": True, "userConfig": {"output_folder": str(folder)}}))
    return cdir


def test_the_app_uses_the_extensions_folder(tmp_path, monkeypatch):
    import sys

    from floorplan.paths import extension_info, workdir

    chosen = tmp_path / "architecture"
    chosen.mkdir()
    _fake_claude(tmp_path, monkeypatch, folder=chosen)
    monkeypatch.delenv("FLOORPLAN_WORKDIR", raising=False)
    assert extension_info() == {"version": "0.2.0", "folder": str(chosen), "enabled": True}
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert workdir() == chosen  # the installed app follows the extension
    monkeypatch.setenv("FLOORPLAN_WORKDIR", str(tmp_path / "x"))
    assert workdir() == tmp_path / "x"  # what Claude starts it with always wins


def test_the_app_installs_and_updates_the_extension(tmp_path, monkeypatch):
    import subprocess
    import sys
    import zipfile

    from floorplan import claude_ext
    from floorplan.app import VERSION

    _fake_claude(tmp_path, monkeypatch, version=None)
    assert not claude_ext.status()["can_install"]  # the command-line program carries no extension
    mcpb = tmp_path / "FloorplanCAD-darwin.mcpb"
    with zipfile.ZipFile(mcpb, "w") as z:
        z.writestr("manifest.json", json.dumps({"version": VERSION, "user_config": {"output_folder": {"default": "${DOCUMENTS}"}}}))
        z.writestr("server/FloorplanCAD", b"\0" * 1000)
    monkeypatch.setenv("FLOORPLAN_EXTENSION", str(mcpb))
    st = claude_ext.status()
    assert st["can_install"] and not st["installed"] and not st["needs_update"]

    opened = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: opened.append(cmd) or subprocess.CompletedProcess(cmd, 0))
    folder = tmp_path / "Plans"
    r = claude_ext.install(folder)
    assert opened[0][:3] == ["open", "-a", "Claude"] and "Click Install" in r["message"] and folder.is_dir()
    assert r["opened"] and r["file"] == opened[0][3] == str(claude_ext.prepared_path())
    with zipfile.ZipFile(opened[0][3]) as z:  # the install box starts with the app's folder
        assert json.loads(z.read("manifest.json"))["user_config"]["output_folder"]["default"] == str(folder)
        assert z.read("server/FloorplanCAD") == b"\0" * 1000

    _fake_claude(tmp_path / "old", monkeypatch, version="0.2.0", folder=folder)
    assert claude_ext.status()["needs_update"]  # an older extension: the app offers the update

    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1))
    with pytest.raises(RuntimeError, match="claude.ai/download"):
        claude_ext.install(folder)


def _fake_extension(tmp_path, monkeypatch):
    import tempfile
    import zipfile

    from floorplan.app import VERSION

    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))  # where the prepared copy goes, per test
    _fake_claude(tmp_path, monkeypatch, version=None)
    mcpb = tmp_path / "FloorplanCAD-win32.mcpb"
    with zipfile.ZipFile(mcpb, "w") as z:
        z.writestr("manifest.json", json.dumps({"version": VERSION, "user_config": {"output_folder": {"default": "${DOCUMENTS}"}}}))
    monkeypatch.setenv("FLOORPLAN_EXTENSION", str(mcpb))


def test_windows_without_an_mcpb_handler_offers_the_file(tmp_path, monkeypatch):
    """Claude Desktop may not register .mcpb on Windows: then opening the file only brings up Windows' 'How do you
    want to open this file?' box. The app skips that and hands over the file's path to install by hand."""
    import os
    import sys

    from floorplan import claude_ext

    _fake_extension(tmp_path, monkeypatch)
    started = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(os, "startfile", started.append, raising=False)
    monkeypatch.setattr(claude_ext, "claude_launcher", lambda: None)  # no Claude Desktop found

    monkeypatch.setattr(claude_ext, "has_handler", lambda ext=".mcpb": False)
    r = claude_ext.install(tmp_path / "Plans")
    assert not r["opened"] and not started  # no 'Open with' box
    assert "Install Extension" in r["message"] and "claude.ai/download" in r["message"]
    assert Path(r["file"]).is_file() and r["file"] == str(claude_ext.prepared_path())

    monkeypatch.setattr(claude_ext, "has_handler", lambda ext=".mcpb": True)
    r = claude_ext.install(tmp_path / "Plans")
    assert r["opened"] and started == [r["file"]] and "Click Install" in r["message"]

    def refuse(f):
        raise OSError("no association")

    monkeypatch.setattr(os, "startfile", refuse, raising=False)
    assert not claude_ext.install(tmp_path / "Plans")["opened"]  # opening failed: still offers the file


def test_windows_hands_the_file_to_claude_desktops_launcher(tmp_path, monkeypatch):
    """Claude Desktop from the Microsoft Store registers no .mcpb handler, only its claude-desktop.exe launcher,
    which takes the file on its command line and shows the install box (the running Claude gets it). The app
    uses the launcher first, and never brings up Windows' 'Open with' box."""
    import os
    import subprocess
    import sys

    from floorplan import claude_ext

    _fake_extension(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "platform", "win32")
    local = tmp_path / "Local"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    assert claude_ext.claude_launcher() is None  # no Claude Desktop
    old = local / "AnthropicClaude" / "claude.exe"  # the older installer
    old.parent.mkdir(parents=True)
    old.write_bytes(b"")
    assert claude_ext.claude_launcher() == old
    store = local / "Microsoft" / "WindowsApps" / "claude-desktop.exe"  # the Microsoft Store version
    store.parent.mkdir(parents=True)
    store.write_bytes(b"")
    assert claude_ext.claude_launcher() == store

    started, launched = [], []
    monkeypatch.setattr(os, "startfile", started.append, raising=False)
    monkeypatch.setattr(claude_ext, "has_handler", lambda ext=".mcpb": False)
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: launched.append(cmd))
    r = claude_ext.install(tmp_path / "Plans")
    assert r["opened"] and "Click Install" in r["message"] and not started
    assert launched == [[str(store), r["file"]]]

    def broken(cmd, **kw):
        raise OSError("blocked")

    monkeypatch.setattr(subprocess, "Popen", broken)  # the launcher fails: the file handler, if any, is next
    monkeypatch.setattr(claude_ext, "has_handler", lambda ext=".mcpb": True)
    r = claude_ext.install(tmp_path / "Plans")
    assert r["opened"] and started == [r["file"]]


def test_the_windows_app_builds_the_extension_from_its_own_files(tmp_path, monkeypatch):
    """The Windows app carries only the extension's manifest and icon (a 100 MB smaller installer); installing
    builds the .mcpb from them, the command-line program beside the app, and the app's _internal folder."""
    import sys
    import tempfile
    import zipfile

    from floorplan import claude_ext
    from floorplan.app import VERSION

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    try:
        import pack_mcpb
    finally:
        sys.path.pop(0)
    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    monkeypatch.delenv("FLOORPLAN_EXTENSION", raising=False)
    app = tmp_path / "Floorplan CAD"
    internal = app / "_internal"
    (internal / "numpy").mkdir(parents=True)
    (internal / "numpy" / "core.pyd").write_bytes(b"np" * 50)
    (internal / "python312.dll").write_bytes(b"py" * 50)
    (internal / "app-mode.txt").write_text("app")
    (app / "Floorplan CAD.exe").write_bytes(b"app")
    (app / "floorplan-cad.exe").write_bytes(b"cli")
    pack_mcpb.write_template(internal / "extension")
    monkeypatch.setattr(sys, "_MEIPASS", str(internal), raising=False)

    assert claude_ext.bundled() == internal / "extension" / "manifest.json"
    assert claude_ext.status()["can_install"]
    out = claude_ext.prepare(tmp_path / "Plans")
    assert out == claude_ext.prepared_path() and out.name == f"FloorplanCAD-{VERSION}-win32.mcpb"
    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
        m = json.loads(z.read("manifest.json"))
        assert m["server"]["entry_point"] == "server/floorplan-cad.exe"
        assert m["server"]["mcp_config"]["command"] == "${__dirname}/server/floorplan-cad.exe"
        assert m["user_config"]["output_folder"]["default"] == str(tmp_path / "Plans") and m["version"] == VERSION
        assert z.read("server/floorplan-cad.exe") == b"cli" and "icon.png" in names
        assert z.read("server/_internal/numpy/core.pyd") == b"np" * 50 and "server/_internal/python312.dll" in names
        # not the template, not the app-mode marker (Claude runs it with `mcp` anyway), not the app's window program
        assert not any("extension/" in n or "app-mode" in n or "Floorplan CAD.exe" in n for n in names)

    (app / "floorplan-cad.exe").unlink()  # an app built without the command-line program cannot offer it
    assert claude_ext.bundled() is None


def test_the_studio_never_shares_a_port_with_another_copy():
    """A second copy must not bind the port a running copy listens on (on Windows SO_REUSEADDR would let it, and
    requests would reach either copy): it gets 'address in use' and start() falls back to a free port."""
    import socket
    from http.server import BaseHTTPRequestHandler

    from floorplan import studio as S

    other = socket.socket()
    other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # like a running copy built on the plain server
    other.bind(("127.0.0.1", 0))
    other.listen()
    try:
        with pytest.raises(OSError):
            S._Server(("127.0.0.1", other.getsockname()[1]), BaseHTTPRequestHandler)
    finally:
        other.close()


def test_has_handler_answers_on_this_platform():
    from floorplan import claude_ext

    assert isinstance(claude_ext.has_handler(".mcpb"), bool)
    assert claude_ext.has_handler(".floorplan-no-such-type-xyz") is (sys.platform != "win32")


def test_studio_shows_the_extension_file(plans, studio, tmp_path, monkeypatch):
    from floorplan import claude_ext
    from floorplan import studio as S

    _fake_extension(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(claude_ext, "has_handler", lambda ext=".mcpb": False)
    monkeypatch.setattr(claude_ext, "claude_launcher", lambda: None)
    revealed = []
    monkeypatch.setattr(S, "_reveal_file", revealed.append)
    url = S.start(None, open_browser=False)
    try:
        with pytest.raises(urllib.error.HTTPError) as e:  # nothing prepared yet
            _call(url + "api/claude/reveal", {})
        assert e.value.code == 400
        d = json.loads(_call(url + "api/claude/connect", {})[1])
        assert d["opened"] is False and d["extension_file"] == str(claude_ext.prepared_path())
        _call(url + "api/claude/reveal", {"path": "C:/elsewhere/evil.mcpb"})  # the page can't pick what is shown
        assert revealed == [claude_ext.prepared_path()]
    finally:
        (h := S._running.pop("httpd")).shutdown()
        h.server_close()
        S._running.clear()


def test_ready_made_prompts():
    from floorplan import server

    prompts = {p.name: p for p in asyncio.run(server.mcp.list_prompts())}
    assert set(prompts) == {"make_plan", "import_drawing", "review_files", "make_3d", "check_plan"}
    assert [a.name for a in prompts["make_plan"].arguments if a.required] == ["brief"]
    text = asyncio.run(server.mcp.get_prompt("import_drawing", {"file": "client.dxf"})).messages[0].content.text
    assert "'client.dxf'" in text and "import_dxf" in text and "export_3d" in text
    text = asyncio.run(server.mcp.get_prompt("check_plan", {})).messages[0].content.text
    assert "list_files" in text and "Don't change the plan" in text


def test_app_mode_marker(tmp_path, monkeypatch):
    """The Windows app is told apart from the command-line program by a marker file inside it."""
    import sys

    from floorplan import app

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Floorplan CAD.exe"))
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert not app.in_app_bundle()
    (tmp_path / "app-mode.txt").write_text("app")
    assert app.in_app_bundle()
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "none"), raising=False)
    monkeypatch.setattr(sys, "executable", "/Applications/FloorplanCAD.app/Contents/MacOS/FloorplanCAD")
    assert app.in_app_bundle()


def test_app_falls_back_to_browser(monkeypatch):
    """No web view (a PC without Edge WebView2): the app opens in the browser instead of failing."""
    import builtins
    import threading

    from floorplan import desktop

    real_import = builtins.__import__

    def no_webview(name, *a, **k):
        if name == "webview":
            raise ImportError("no WebView2")
        return real_import(name, *a, **k)

    opened, boxes = [], []
    if sys.platform == "win32":  # never the real box: it waits for someone to click OK, and the test with it
        import ctypes

        monkeypatch.setattr(ctypes.windll.user32, "MessageBoxW", lambda hwnd, msg, title, flags: boxes.append(msg) or 1)
    monkeypatch.setattr(builtins, "__import__", no_webview)
    monkeypatch.setattr(desktop.webbrowser, "open", opened.append)
    monkeypatch.setattr(threading.Event, "wait", lambda self, *a: True)
    assert desktop.run() == 0
    assert opened and opened[0].startswith("http://127.0.0.1:") and opened[0].endswith("?app=1")
    if sys.platform == "win32":
        assert len(boxes) == 1 and opened[0] in boxes[0] and "Click OK to quit" in boxes[0]
