"""Materials, the user's rules layer, finishes in the 3D model, and the Studio's web API."""

import asyncio
import base64
import io
import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import pytest
import trimesh
from PIL import Image

from floorplan import materials as M
from floorplan.model import Plan
from floorplan.model3d import build_model3d
from floorplan.render3d import export_glb
from floorplan.rules import defaults, load_rules, reset_rule, set_rule, user_overrides
from floorplan.viewer import model_json

ROOT = Path(__file__).resolve().parents[1]
HOUSE = ROOT / "examples" / "two-storey-house.json"


def test_every_builtin_material_renders_and_tiles():
    R = load_rules()
    assert len(M.library(R)) >= 20
    for mid in M.library(R):
        r, g, b, a = M.rgba(R, mid)
        assert 0 < a <= 255
        img = M.image_bytes(R, mid)
        if img:
            px = np.asarray(Image.open(io.BytesIO(img[0])).convert("RGB"), float)
            assert px.shape == (M.PX, M.PX, 3)
            # seamless: the jump across the wrap is no bigger than across any other column
            wrap = np.abs(px[:, 0] - px[:, -1]).mean()
            inner = np.abs(np.diff(px, axis=1)).mean(axis=(0, 2))
            assert wrap <= np.percentile(inner, 99) + 6, mid
    assert M.rgba(R, "clear_glass")[3] < 255


def test_box_uv_shows_textures_at_real_size():
    floor = trimesh.creation.box((1200, 1200, 10))
    uv = M.box_uv(floor.triangles, 1200)
    assert uv.max(axis=0) - uv.min(axis=0) == pytest.approx([1, 1])


def test_user_rules_layer(studio, tmp_path):
    assert set_rule("walls.exterior_mm", 300)["old"] == 230
    assert load_rules()["walls"]["exterior_mm"] == 300
    assert load_rules(user=False)["walls"]["exterior_mm"] == 230
    # a plan's own rules file still wins over the user's layer
    f = tmp_path / "plan-rules.yaml"
    f.write_text("walls: {exterior_mm: 250}\n", encoding="utf-8")
    assert load_rules(f)["walls"]["exterior_mm"] == 250
    # new room types are allowed, unknown keys and wrong kinds are not
    set_rule("room_types.pooja", {"fill": [250, 220, 150], "min_area_m2": 2})
    assert load_rules()["room_types"]["pooja"]["min_area_m2"] == 2
    with pytest.raises(KeyError):
        set_rule("walls.exterior_thickness", 200)
    with pytest.raises(ValueError):
        set_rule("walls.exterior_mm", "thick")
    with pytest.raises(ValueError):
        set_rule("walls.exterior_mm", -5)
    with pytest.raises(ValueError):
        set_rule("walls", 200)
    assert reset_rule("walls.exterior_mm")["reset"]
    assert "walls" not in user_overrides()
    assert load_rules()["walls"]["exterior_mm"] == 230


def test_finishes_reach_the_3d_model_and_fall_back(studio):
    from floorplan.studio import add_material, set_finish

    plan = Plan.load(HOUSE)
    parts = build_model3d(plan, load_rules()).parts
    assert {p.material for p in parts if p.kind == "wall"} == {"plaster"}
    assert {p.material for p in parts if p.kind == "floor"} == {None}  # room colours by default

    set_finish("floors", "oak_planks")
    set_finish("floors", "anti_skid_tiles", "bathroom")
    mid = add_material("Grey slate", pattern="tiles", colors=["#5f6b73", "#2f363b"], size_mm=800, use_for="doors")
    R = load_rules()
    parts = build_model3d(plan, R).parts
    fl = {p.room: p.material for p in parts if p.kind == "floor"}
    assert fl["Bath 1"] == "anti_skid_tiles" and fl["Living"] == "oak_planks"
    assert {p.material for p in parts if p.kind == "door"} == {mid}
    with pytest.raises(ValueError):
        set_finish("doors", "oak_planks", "bathroom")  # only floors differ by room type
    with pytest.raises(KeyError):
        set_finish("walls", "no_such_material")
    # a finish naming a material that has gone falls back to the plain colour instead of failing
    reset_rule(f"materials.{mid}")
    parts = build_model3d(plan, load_rules()).parts
    assert {p.material for p in parts if p.kind == "door"} == {None}


def test_image_materials_and_bad_input(studio, tmp_path):
    from floorplan.studio import add_material

    photo = tmp_path / "tile.png"
    Image.new("RGB", (1600, 900), "#808a94").save(photo)
    mid = add_material("Tile photo", image=str(photo), size_mm=600, use_for="floors", room_type="kitchen")
    saved = studio / "textures" / f"{mid}.jpg"
    assert saved.exists() and max(Image.open(saved).size) == 1024  # shrunk to at most 1024 px
    assert load_rules()["finishes"]["floors"]["kitchen"] == mid
    assert M.base_color(load_rules(), mid) == pytest.approx((128, 138, 148), abs=3)
    for kw in ({"pattern": "zigzag", "colors": ["#ffffff"]}, {"pattern": "tiles"}, {"image": b"not an image"},
               {"pattern": "tiles", "colors": ["#fff"], "size_mm": 1}, {"pattern": "solid", "colors": ["#ffffff"], "opacity": 0}):
        with pytest.raises(ValueError):
            add_material("Bad", **kw)
    assert add_material("Tile photo", pattern="solid", colors=["#ffffff"]) == "tile_photo_2"  # names never clash


def test_claude_draws_a_texture(studio):
    """A drawing is how Claude designs a texture the patterns can't make; shapes crossing an edge wrap round."""
    from floorplan.studio import add_material

    dot = {"background": "#ffffff", "shapes": [{"type": "circle", "cx": 1.0, "cy": 0.5, "r": 0.1, "fill": "#ff0000"}], "noise": 0}
    im = np.asarray(Image.open(io.BytesIO(M.draw_texture(dot))).convert("RGB")).astype(int)
    px = M.PX
    assert tuple(im[px // 2, 2]) == pytest.approx((255, 0, 0), abs=8)  # the half off the right edge is on the left
    assert tuple(im[px // 2, px - 3]) == pytest.approx((255, 0, 0), abs=8)
    assert tuple(im[px // 2, px // 2]) == (255, 255, 255)
    mid = add_material("Hex tiles", drawing={"background": "#ccc8b8", "shapes": [
        {"type": "polygon", "points": [[0.25, 0.1], [0.75, 0.1], [0.9, 0.5], [0.75, 0.9], [0.25, 0.9], [0.1, 0.5]],
         "fill": "#2f6e73", "stroke": "#ffffff", "width": 0.01},
        {"type": "line", "points": [[0, 0], [1, 1]], "stroke": "#000000"},
        {"type": "rect", "x": 0.9, "y": 0.9, "w": 0.2, "h": 0.2, "fill": "#e9e4d8"},
        {"type": "ellipse", "cx": 0.5, "cy": 0.5, "rx": 0.1, "ry": 0.05, "fill": "#ffffff"}]}, size_mm=600, use_for="floors")
    entry = load_rules()["materials"][mid]
    assert entry["texture"] == "hex_tiles.png" and (studio / "textures" / "hex_tiles.png").exists()
    assert len(entry["drawing"]["shapes"]) == 4 and entry["drawing"]["background"] == "#ccc8b8"
    assert M.describe(load_rules())["materials"][mid]["source"] == "drawing (4 shapes)"
    assert M.image_bytes(load_rules(), mid)[1] == "image/png"
    for bad, msg in (({"shapes": [{"type": "star"}]}, "type"), ({"shapes": [{"type": "rect", "x": 0, "fill": "#fff000"}]}, "needs"),
                     ({"shapes": [{"type": "polygon", "points": [[0, 0], [1, 1]], "fill": "#ffffff"}]}, "points"),
                     ({"shapes": [{"type": "circle", "cx": 0, "cy": 0, "r": 1}]}, "fill or a stroke"),
                     ({"shapes": [{"type": "circle", "cx": 0, "cy": 0, "r": 1, "fill": "red"}]}, "#rrggbb"),
                     ({"shapes": [{"type": "line", "points": [[0, 0], [1, 1]], "width": 2}]}, "width"),
                     ({"shapes": [{"type": "rect", "x": 0, "y": 0, "w": 1, "h": 1, "fill": "#ffffff"}] * 601}, "at most"),
                     ({"layers": []}, "background, shapes"), ({"noise": 3}, "noise")):
        with pytest.raises(ValueError, match=msg):
            add_material("Bad", drawing=bad)
    with pytest.raises(ValueError, match="one of"):
        add_material("Bad", drawing=dot, pattern="tiles", colors=["#ffffff"])


def test_materials_are_changed_and_deleted(studio, tmp_path):
    from floorplan.studio import add_material, delete_material, update_material

    mid = add_material("Slate", pattern="tiles", colors=["#5f6b73", "#2f363b"], size_mm=600)
    out = update_material(mid, colors=["#444444", "#111111"], size_mm=800, name="Dark slate")
    assert out["changed"] == ["colors", "name", "size_mm"]
    e = load_rules()["materials"][mid]
    assert e["pattern"] == "tiles" and e["colors"] == ["#444444", "#111111"] and e["size_mm"] == 800 and e["name"] == "Dark slate"
    update_material(mid, drawing={"background": "#555555", "shapes": [{"type": "rect", "x": 0, "y": 0, "w": 0.5, "h": 0.5, "fill": "#333333"}]})
    e = load_rules()["materials"][mid]
    assert "pattern" not in e and "colors" not in e and e["texture"] == f"{mid}.png" and e["size_mm"] == 800
    photo = tmp_path / "slate.jpg"
    Image.new("RGB", (64, 64), "#334455").save(photo)
    update_material(mid, image=str(photo))
    e = load_rules()["materials"][mid]
    assert e["texture"] == f"{mid}.jpg" and "drawing" not in e
    assert not (studio / "textures" / f"{mid}.png").exists()  # the old drawn image is gone
    with pytest.raises(ValueError, match="recoloured"):
        update_material(mid, colors=["#ffffff"])
    with pytest.raises(ValueError, match="say what to change"):
        update_material(mid)
    with pytest.raises(KeyError):
        update_material("nothing_like_it", size_mm=500)
    # a built-in material can be changed, and deleting it puts the built-in version back
    builtin = next(iter(defaults()["materials"]))
    update_material(builtin, size_mm=1234, roughness=0.2)
    assert load_rules()["materials"][builtin]["size_mm"] == 1234
    assert delete_material(builtin) == {"id": builtin, "deleted": False, "restored": "the built-in version"}
    assert load_rules()["materials"][builtin] == defaults()["materials"][builtin]
    with pytest.raises(ValueError, match="cannot be deleted"):
        delete_material(builtin)
    # deleting one of the user's own takes its image too, and whatever used it goes back
    set_rule("finishes.walls", mid)
    out = delete_material(mid)
    assert out["deleted"] is True and out["was_used_by"] == ["rules file Default"]
    assert mid not in load_rules()["materials"] and not (studio / "textures" / f"{mid}.jpg").exists()
    assert load_rules()["finishes"].get("walls") != mid


def test_viewer_and_glb_carry_textures(studio, tmp_path):
    from floorplan.studio import set_finish

    set_finish("floors", "oak_planks")
    R, plan = load_rules(), Plan.load(HOUSE)
    data = model_json(plan, R)
    assert data["materials"]["oak_planks"]["map"].startswith("data:image/jpeg;base64,")
    assert data["materials"]["oak_planks"]["size"] == 1.2
    assert data["finishes"]["floors"]["default"] == "oak_planks"
    floor = next(p for p in data["parts"] if p["kind"] == "floor")
    assert floor["rtype"] and len(floor["fallback"]) == 4
    out = export_glb(build_model3d(plan, R), tmp_path / "h.glb", R)
    scene = trimesh.load(out)
    textured = [g for g in scene.geometry.values() if getattr(g.visual, "uv", None) is not None]
    assert textured and any(g.visual.material.name == "oak_planks" for g in textured)


def _call(url, body=None, host=None):
    req = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None,
                                 {"Content-Type": "application/json", **({"Host": host} if host else {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.status, r.read()


def test_viewer_survives_starting_hidden():
    """The app opens on the Files tab, where the 3D view is hidden and 0x0. Its camera distance then came out
    infinite, was saved as null, and the Materials and Rules tabs showed an empty 3D view for the rest of the
    session. The viewer must ignore a 0x0 size and refuse a saved camera with a missing number."""
    from floorplan import viewer

    src = (Path(viewer.__file__).parent / "viewer.html").read_text(encoding="utf-8")
    assert "if (!w || !h) return;" in src  # the resize observer skips a hidden (0x0) page
    assert "if (!(cam.aspect > 0)" in src  # fit() never divides by a zero-width view
    assert "finite({...cv, ...saved.cv})" in src and "sessionStorage.removeItem(camKey)" in src
    assert "if (!finite(cv)" in src  # place() repairs a broken camera rather than drawing nothing


def test_studio_web_api(studio):
    from floorplan.studio import _running, start

    url = start(str(HOUSE), open_browser=False)
    try:
        assert b"Floorplan CAD" in _call(url)[1]
        state = json.loads(_call(url + "api/state")[1])
        assert state["plan"]["name"] == "Two Storey House" and "oak_planks" in state["materials"]
        assert "materials" not in state["rules"] and state["rules"]["walls"]["exterior_mm"] == 230
        viewer = _call(url + "viewer")[1].decode()
        assert '"keep_camera":true' in viewer and "/api/texture/plaster" in viewer
        assert _call(url + "api/texture/oak_planks")[1][:2] == b"\xff\xd8"  # a JPEG
        d = json.loads(_call(url + "api/finish", {"slot": "walls", "material": "exposed_brick"})[1])
        assert d["state"]["finishes"]["walls"] == "exposed_brick" and d["look"]["materials"]["exposed_brick"]["map"]
        d = json.loads(_call(url + "api/rule", {"key": "walls.exterior_mm", "value": 300})[1])
        assert d["state"]["rules"]["walls"]["exterior_mm"] == 300 and "walls.exterior_mm" in d["state"]["changed"]
        img = io.BytesIO()
        Image.new("RGB", (64, 64), "#336699").save(img, "PNG")
        d = json.loads(_call(url + "api/material", {"name": "Blue", "size_mm": 500, "image": "data:image/png;base64,"
                                                    + base64.b64encode(img.getvalue()).decode()})[1])
        assert d["created"] == "blue" and not d["state"]["materials"]["blue"]["builtin"]
        _call(url + "api/material/delete", {"id": "blue"})
        assert not (studio / "textures" / "blue.jpg").exists()
        with pytest.raises(urllib.error.HTTPError) as e:
            _call(url + "api/material/delete", {"id": "plaster"})
        assert e.value.code == 400 and "built-in" in json.load(e.value)["error"]
        with pytest.raises(urllib.error.HTTPError) as e:  # another website pointing a hostname at 127.0.0.1
            _call(url + "api/state", host="attacker.example")
        assert e.value.code == 403
    finally:
        (h := _running.pop("httpd")).shutdown()
        h.server_close()
        _running.clear()


def test_claude_tools_for_rules_and_materials(studio):
    from floorplan import server

    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert {"set_rule", "reset_rule", "list_materials", "set_finish", "add_material", "update_material",
            "delete_material", "save_rules_file", "open_studio", "remember_preference", "forget_preference"} <= names
    server.S.open_plan(str(HOUSE))
    out = json.loads(server.set_rule("room_types.bedroom.min_area_m2", 30))
    assert out["plan_check"]["error_count"] > 0  # the open plan is re-checked against the new rule
    assert server.S.rules["room_types"]["bedroom"]["min_area_m2"] == 30
    pic, info = server.add_material("Herringbone grey", pattern="planks", colors=["#8d8a84", "#b5b1a9"], size_mm=900,
                                    use_for="floors", room_type="bedroom")
    assert Image.open(pic.path).size == (512, 512) and json.loads(info)["added"] == "herringbone_grey"
    lib = json.loads(server.list_materials())
    assert lib["finishes"]["floors"]["bedroom"] == "herringbone_grey"
    drawing = {"background": "#8a6440", "shapes": [{"type": "polygon", "points": [[0, 0], [0.5, 0], [0.5, 0.125], [0, 0.125]],
                                                    "fill": "#b98a5a"}]}
    out = json.loads(server.update_material("herringbone_grey", drawing=drawing, size_mm=1200)[1])
    assert out["material"]["source"] == "drawing (1 shapes)" and out["material"]["size_mm"] == 1200
    out = json.loads(server.delete_material("herringbone_grey"))
    assert out["deleted"] and "herringbone_grey" not in json.loads(server.list_materials())["materials"]
    assert server.S.rules["finishes"]["floors"].get("bedroom") != "herringbone_grey"
    json.loads(server.reset_rule("room_types.bedroom"))
    assert server.S.rules["room_types"]["bedroom"]["min_area_m2"] == defaults()["room_types"]["bedroom"]["min_area_m2"]



def test_picture_tools_work_over_mcp(studio):
    """Tools that answer with a picture and JSON, called the way Claude calls them: through MCP, which checks each
    answer against the tool's declared return type (calling the Python function directly skips that check)."""
    from floorplan import server

    def call(name, args):
        out = asyncio.run(server.mcp.call_tool(name, args))
        assert not out.is_error, f"{name}: {out.content}"
        assert [c.type for c in out.content] == ["image", "text"], name
        return json.loads(out.content[1].text)

    server.new_plan("MCP pictures")
    assert call("add_material", {"name": "Slate", "pattern": "tiles", "colors": ["#5f6b73", "#2f363b"]})["added"] == "slate"
    assert call("update_material", {"material": "slate", "size_mm": 600})["id"] == "slate"
    kind = call("add_furniture_kind", {"name": "Bar counter", "width": 1500, "depth": 500, "height": 1050,
                                       "scope": "rules_file"})
    assert kind["kind"] == "bar_counter"

# ---- importing drawings whose walls are lines -------------------------------------------------------

def test_wall_line_drawing_imports_rooms_doors_windows(tmp_path):
    from tests.wall_dxf import make
    from floorplan.importer import drawing_picture, import_dxf
    from floorplan.validate import validate
    from floorplan.wallplan import parse_size

    assert parse_size("20'-41/2\"X13'-0\"") == pytest.approx((20.375 * 304.8, 13 * 304.8))
    assert parse_size("9'-101/2\"X13'-0\"")[0] == pytest.approx(9.875 * 304.8)
    assert parse_size("3.39 x 3.77") == pytest.approx((3390, 3770))
    assert parse_size("3390X3770") == pytest.approx((3390, 3770))
    assert parse_size("LIVING") is None

    R = load_rules(user=False)
    dxf = make(tmp_path / "walls.dxf")
    plan, rep = import_dxf(dxf, R)  # auto must pick the wall reading: no room here is a closed shape
    assert rep["method"].startswith("walls")
    rooms = {r.name: r for r in plan.rooms}
    assert {"Living", "Dining", "Kitchen", "Bedroom", "Toilet", "Staircase"} <= set(rooms)
    assert "Ground Floor Plan" not in rooms  # the title sits outside the building
    corridor = [r for r in plan.rooms if r.type == "corridor"]
    assert len(corridor) == 1 and corridor[0].w == pytest.approx(9000, abs=60)
    # rooms land on the wall centre lines of the made-up plan
    assert (rooms["Living"].x, rooms["Living"].w, rooms["Living"].h) == pytest.approx((1000, 3500, 4000), abs=60)
    assert (rooms["Dining"].w, rooms["Kitchen"].w, rooms["Bedroom"].w) == pytest.approx((2500, 3000, 4500), abs=60)
    assert all(c["matches"] for c in rep["size_check"]) and len(rep["size_check"]) == 4
    assert rooms["Staircase"].type == "staircase" and rooms["Toilet"].type == "toilet"

    def joins(a, b):
        return next((d for d in plan.doors if {d.room_a, d.room_b} == {a, b}), None)

    c = corridor[0].name
    assert joins("Dining", "Kitchen").kind == "door" and joins("Dining", "Kitchen").width == pytest.approx(900, abs=30)
    assert joins("Bedroom", c).kind == "door" and joins("Toilet", c).width == pytest.approx(750, abs=30)
    assert joins("Living", "Dining").kind == "opening"  # open plan: no wall between them
    assert joins("Living", c).kind == "opening" and joins("Staircase", c).kind == "opening"
    entrance = joins(c, "outside")
    assert entrance.kind == "door" and entrance.side == "W"  # a mirrored door block still counts
    assert {(w.room, w.side) for w in plan.windows} == {("Living", "S"), ("Bedroom", "N"), ("Kitchen", "E")}
    assert {w.room: w.width for w in plan.windows}["Living"] == pytest.approx(2000, abs=60)
    assert rep["rooms_with_no_way_in"] == []
    errors = [i for i in validate(plan, R) if i.severity == "error" and i.rule in ("overlap", "reachable", "placement", "jamb")]
    assert errors == []
    png = drawing_picture(dxf, tmp_path / "drawing.png", plan, rep)
    assert Image.open(png).size[0] > 400


def test_outline_drawings_still_use_outlines(tmp_path):
    from floorplan.importer import import_dxf
    from floorplan.session import PlanSession

    s = PlanSession(workdir=tmp_path)
    s.new_plan("Outlines")
    s.add_room("Living", "living", 0, 0, 4000, 4000)
    s.add_room("Kitchen", "kitchen", 4000, 0, 3000, 4000)
    s.add_door("Living", "outside", side="S")
    s.add_door("Living", "Kitchen")
    out = tmp_path / "ours.dxf"
    s.export(str(out), force=True)
    plan, rep = import_dxf(out, load_rules(user=False))
    assert {r.name for r in plan.rooms} == {"Living", "Kitchen"}


def test_import_tool_returns_a_picture(studio, tmp_path):
    from tests.wall_dxf import make
    from floorplan import server

    out = server.import_dxf(str(make(tmp_path / "w.dxf")))
    assert len(out) == 2 and isinstance(out[0], server.Image)
    assert json.loads(out[1])["drawing_picture"].endswith("-drawing.png")


def test_a_failing_page_answers_500_not_a_dropped_connection(studio, monkeypatch):
    """A packaged build once lacked matplotlib's SVG backend: the plan drawing's request raised ImportError, the
    handler let it escape and closed the connection unanswered, and the app sat on 'Loading…'. Any unexpected
    error must come back as a 500 with the reason."""
    from floorplan import library
    from floorplan.studio import _running, start

    def broken(*a, **k):
        raise ModuleNotFoundError("No module named 'matplotlib.backends.backend_svg'")

    import shutil

    shutil.copyfile(HOUSE, library.root() / "house.json")
    monkeypatch.setattr(library, "picture", broken)
    url = start(str(HOUSE), open_browser=False)
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            _call(url + "api/file/picture?path=house.json&fmt=svg")
        assert e.value.code == 500 and b"backend_svg" in e.value.read()
        assert b"Floorplan CAD" in _call(url)[1]  # and the Studio carries on
    finally:
        (h := _running.pop("httpd")).shutdown()
        h.server_close()
        _running.clear()


def test_viewer_plays_the_day_and_hides_closed_in_labels():
    """Play the day once wrote each frame's hour (~0.014 h) into the 5-minute time slider, which rounded it away:
    the clock never moved. The played hour lives in its own variable. And a floor's room names hide once the cut is
    above its ceiling under a roof, else they float on the outside walls."""
    from floorplan import viewer

    src = (Path(viewer.__file__).parent / "viewer.html").read_text(encoding="utf-8")
    assert 'step="0.0833"' in src  # the slider's step, which a frame's advance is smaller than
    assert "playH += (now - lastT) / 1200" in src and "h = playH ?? +$('stime').value" in src
    assert "const roofed = () =>" in src and "|| roofed())" in src


def _stop():
    from floorplan.studio import _running

    (h := _running.pop("httpd")).shutdown()
    h.server_close()
    _running.clear()


def test_a_slow_drawing_does_not_hold_up_the_app(studio, monkeypatch):
    """While Claude built a house the drawings were made under the app's one lock, so every button and the file list
    waited for them, up to half a minute. Only another drawing may wait for a drawing."""
    import shutil
    import threading

    from floorplan import library
    from floorplan.studio import start

    shutil.copyfile(HOUSE, library.root() / "house.json")
    drawing, go_on = threading.Event(), threading.Event()
    real = library.picture

    def slow(*a, **k):
        drawing.set()
        assert go_on.wait(20)
        return real(*a, **k)

    monkeypatch.setattr(library, "picture", slow)
    url = start(str(HOUSE), open_browser=False)
    got = []
    t = threading.Thread(target=lambda: got.append(_call(url + "api/file/picture?path=house.json&fmt=svg")))
    try:
        t.start()
        assert drawing.wait(10)
        for page in ("api/state", "api/files", "api/file?path=house.json"):  # all answered while it draws
            assert _call(url + page)[0] == 200
        assert not got
        go_on.set()
        t.join(30)
        assert b"<svg" in got[0][1][:2000]
    finally:
        go_on.set()
        _stop()


def test_the_3d_page_fits_in_the_app(studio):
    import shutil

    from floorplan import library
    from floorplan.studio import start

    shutil.copyfile(HOUSE, library.root() / "house.json")
    url = start(str(HOUSE), open_browser=False)
    try:
        assert '"embed":true' in _call(url + "viewer?plan=house.json")[1].decode()
        assert '"embed":true' in _call(url + "viewer")[1].decode()  # the Materials tab's too
    finally:
        _stop()


def test_a_plot_shows_before_its_first_room(studio):
    """A plot alone is already a drawing: the app said "no rooms yet" and showed nothing in 2D or 3D."""
    from floorplan import library
    from floorplan.rules import load_rules
    from floorplan.viewer import model_json

    f = library.root() / "plot.json"
    plot = Plan(name="Plot", plot_w=15240, plot_h=30480)
    plot.save(f)
    rules = load_rules()
    rules["site"] = {**(rules.get("site") or {}), "front": "S", "setbacks_mm": {"front": 1524, "rear": 0, "left": 0, "right": 1524}}
    d = library.describe(f)
    assert d["plot"] == [15240, 30480] and d["rooms"] == [] and not d["errors"]
    assert "<svg" in library.picture(f, vector=True).read_text(encoding="utf-8")
    m = model_json(plot, rules)
    assert m["plot"] == {"w": 15.24, "d": 30.48, "inner": [0, 1.524, 13.716, 30.48]}
    assert m["bounds"] == [[0, 0, -30.48], [15.24, 3, 0]] and m["height"] >= 3  # something for the camera to look at
    assert len(m["storeys"]) == 1  # the 3D page stopped with an error without one
    assert model_json(Plan(name="Empty"), rules)["bounds"][1][0] == 10 and len(model_json(Plan(name="Empty"), rules)["storeys"]) == 1
    house = Plan.load(HOUSE)
    assert model_json(house, rules)["bounds"][1][1] > 5  # a built plan is framed by its building, as before


def test_a_plan_downloads_as_2d_and_3d_dxf_and_the_chat_width_is_kept(studio, tmp_path):
    import shutil

    import ezdxf

    from floorplan import library
    from floorplan.studio import start

    shutil.copyfile(HOUSE, library.root() / "house.json")
    url = start(str(HOUSE), open_browser=False)
    try:
        for kind, name, meshes in (("cad2d", "two-storey-house.dxf", False), ("cad3d", "two-storey-house-3d.dxf", True)):
            with urllib.request.urlopen(url + f"api/file/{kind}?path=house.json", timeout=60) as r:
                assert f'filename="{name}"' in r.headers["Content-Disposition"]
                (tmp_path / name).write_bytes(r.read())
            doc = ezdxf.readfile(tmp_path / name)
            assert len(doc.modelspace()) and bool(doc.modelspace().query("MESH")) == meshes and not doc.audit().errors
        assert json.loads(_call(url + "api/state")[1])["chat_width"] == 0  # the usual width
        _call(url + "api/settings", {"chat_width": 560})
        assert json.loads(_call(url + "api/state")[1])["chat_width"] == 560
    finally:
        _stop()


def test_plan_drawing_follows_the_rules_and_the_save(studio):
    """The 2D drawing is kept per save and per rules: a thicker wall or a new save is drawn, the same one is not."""
    import os
    import shutil

    from floorplan import library
    from floorplan.rules import load_rules

    p = library.root() / "house.json"
    shutil.copyfile(HOUSE, p)
    rules = load_rules()
    a = library.picture(p, vector=True, rules=rules)
    assert a.suffix == ".svg" and library.picture(p, vector=True, rules=rules) == a
    assert not list(a.parent.glob("*.tmp"))
    thick = {**rules, "walls": {**rules["walls"], "exterior_mm": 400}}
    b = library.picture(p, vector=True, rules=thick)
    assert b != a and b.read_bytes() != a.read_bytes()
    os.utime(p, (p.stat().st_atime, p.stat().st_mtime + 5))
    assert library.picture(p, vector=True, rules=rules) != a
    # materials are not in a 2D drawing: changing them draws nothing again
    assert library.picture(p, vector=True, rules={**rules, "finishes": {"walls": "x"}}) == library.picture(p, vector=True, rules=rules)


def test_a_plan_drawn_in_an_empty_project_is_found(studio):
    """A project opened empty kept saying it had no plan on its Materials tab after Claude had drawn one."""
    import shutil

    from floorplan import projects as PJ
    from floorplan.studio import start

    p = PJ.create("Empty one")
    url = start(None, open_browser=False)
    try:
        assert json.loads(_call(url + "api/project/open", {"id": p["id"]})[1])["state"]["plan"]["rel"] is None
        shutil.copyfile(HOUSE, PJ.folder(p["id"]) / "house.json")
        assert json.loads(_call(url + "api/state")[1])["plan"]["rel"] == "empty-one/house.json"
    finally:
        _stop()
