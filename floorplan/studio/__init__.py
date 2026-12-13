"""The Studio, the program's app: a page in the browser, served by the program itself on this computer only.
It lists every file in the plans folder with a page for each (the plan drawn and in 3D, a CAD drawing rendered,
what a BIM or 3D model holds), shows and changes the rules, picks materials for each part of the building, adds
new materials (an uploaded image or a pattern), and looks at a plan in 3D while doing it. Everything it changes is written to Studio/rules.yaml, the same file
Claude's set_rule / set_finish / add_material tools write, so Claude and the Studio always agree.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from .. import library as LIB
from .. import materials as MAT
from ..model import Plan
from ..paths import studio_dir, user_rules_file, workdir
from ..rules import _merge, defaults, load_rules, reset_rule, save_user_overrides, set_rule, user_overrides

HERE = Path(__file__).parent
SAMPLE = HERE.parent / "samples" / "sample-house.json"
PREFERRED_PORT = 8723
MAX_UPLOAD = 25 * 1024 * 1024


def _flatten(d: dict, pre: str = "") -> list[str]:
    out = []
    for k, v in d.items():
        key = f"{pre}{k}"
        out += _flatten(v, key + ".") if isinstance(v, dict) and v else [key]
    return out


def find_plans() -> list[dict]:
    """Plan files in the working folder (newest first), then the bundled sample house."""
    found = []
    for g in LIB.list_files():  # newest first, subfolders included
        for f in g["files"]:
            if f["kind"] != "plan":
                continue
            try:
                plan = Plan.load(LIB.root() / f["path"])
            except Exception:  # noqa: BLE001 - any JSON that is not a plan is just skipped
                continue
            if plan.rooms:
                found.append({"file": str(LIB.root() / f["path"]), "name": plan.name, "rooms": len(plan.rooms)})
    found.append({"file": str(SAMPLE), "name": "Sample house (built in)", "rooms": len(Plan.load(SAMPLE).rooms)})
    return found


def set_finish(slot: str, material: str | None, room_type: str | None = None) -> dict:
    """Say which material a part of the building uses (None = its plain colour; for floors, the room colours)."""
    if slot not in MAT.SLOTS:
        raise ValueError(f"part must be one of {', '.join(MAT.SLOTS)}")
    if material is not None:
        MAT.material(load_rules(), material)  # raises if unknown
    if slot == "floors":
        rules = load_rules()
        if room_type and room_type not in rules["room_types"]:
            raise ValueError(f"no room type {room_type!r}; there are: {', '.join(t for t in rules['room_types'] if t != 'default')}")
        return set_rule(f"finishes.floors.{room_type or 'default'}", material)
    if room_type:
        raise ValueError("only floors can differ by room type")
    return set_rule(f"finishes.{slot}", material)


def add_material(name: str, *, pattern: str | None = None, colors: list | None = None, image=None, size_mm: float = 1000,
                 roughness: float = 0.8, metalness: float = 0.0, opacity: float = 1.0, kind: str = "any",
                 use_for: str | None = None, room_type: str | None = None) -> str:
    """Add a material to the user's library (and optionally use it straight away). Returns its id."""
    mid, entry = MAT.new_material(name, pattern=pattern, colors=colors, image=image, size_mm=size_mm, roughness=roughness,
                                  metalness=metalness, opacity=opacity, kind=kind, existing=MAT.library(load_rules()))
    set_rule(f"materials.{mid}", entry)
    if use_for:
        set_finish(use_for, mid, room_type)
    return mid


class Studio:
    def __init__(self, plan_file: str | None = None):
        self.plan_file = plan_file
        self.lock = threading.Lock()

    # ---- state ------------------------------------------------------------------------------
    def rules(self) -> dict:
        return load_rules()

    def plan(self) -> Plan:
        if not self.plan_file or not Path(self.plan_file).exists():
            self.plan_file = find_plans()[0]["file"]
        return Plan.load(self.plan_file)

    def stamp(self) -> str:
        f = user_rules_file()
        return hashlib.sha1(f.read_bytes()).hexdigest()[:10] if f.exists() else "0"

    def texture_url(self, mid: str) -> str:
        return f"/api/texture/{mid}?v={self.stamp()}"

    def look(self, rules: dict | None = None) -> dict:
        from ..viewer import look_json

        return look_json(rules or self.rules(), texture_url=self.texture_url)

    def state(self) -> dict:
        rules = self.rules()
        lib = MAT.describe(rules)
        for mid, m in lib["materials"].items():
            m["thumb"] = self.texture_url(mid) if MAT.image_bytes(rules, mid) else None
        plain = {k: v for k, v in rules.items() if k not in ("materials", "finishes")}
        dflt = {k: v for k, v in defaults().items() if k not in ("materials", "finishes")}
        plan = self.plan()
        return {
            **lib,
            "rules": plain, "defaults": dflt,
            "changed": _flatten(user_overrides()),
            "room_types": [t for t in rules["room_types"] if t != "default"],
            "plan_room_types": sorted({r.type for r in plan.rooms}),
            "plans": find_plans(), "plan": {"file": self.plan_file, "name": plan.name},
            "files": {"rules": str(user_rules_file()), "folder": str(studio_dir()), "plans_folder": str(workdir())},
            "claude": claude_status(),
        }

    def load_rules_file(self, text: str) -> list[str]:
        """Use someone else's rules: a YAML file of changes (or a whole rules file) replaces your changes."""
        import yaml

        try:
            new = yaml.safe_load(text) or {}
        except yaml.YAMLError as e:
            raise ValueError(f"that is not a rules file (YAML): {e}") from e
        if not isinstance(new, dict):
            raise ValueError("a rules file is a set of named settings, like the one 'Download my rules' saves")
        unknown = [k for k in new if k not in defaults()]
        if unknown:
            raise ValueError(f"not rules this program knows: {', '.join(map(str, unknown[:6]))}")
        from ..export import build_dxf
        from ..validate import validate

        try:  # the rules must still draw and check a plan
            merged = _merge(defaults(), new)
            sample = Plan.load(SAMPLE)
            validate(sample, merged)
            build_dxf(sample, merged)
        except Exception as e:  # noqa: BLE001
            raise ValueError(f"those rules don't work: {e}") from e
        f = user_rules_file()
        if f.exists():
            f.with_suffix(".yaml.bak").write_bytes(f.read_bytes())
        save_user_overrides(new)
        return list(new)

    # ---- actions ----------------------------------------------------------------------------
    def set_finish(self, slot: str, material: str | None, room_type: str | None = None) -> None:
        set_finish(slot, material, room_type)

    def add_material(self, body: dict) -> str:
        image = None
        if body.get("image"):
            m = re.match(r"data:image/[\w.+-]+;base64,(.*)$", body["image"], re.S)
            if not m:
                raise ValueError("the image must be a data: URL of a picture")
            image = base64.b64decode(m.group(1))
        return add_material(body.get("name", ""), pattern=None if image else body.get("pattern"), colors=body.get("colors"),
                            image=image, size_mm=float(body.get("size_mm") or 1000), roughness=float(body.get("roughness", 0.8)),
                            metalness=float(body.get("metalness", 0.0)), opacity=float(body.get("opacity", 1.0)),
                            kind=body.get("kind") or "any", use_for=body.get("use_for"), room_type=body.get("room_type"))

    def delete_material(self, mid: str) -> None:
        if mid in (defaults().get("materials") or {}):
            raise ValueError("built-in materials cannot be deleted")
        entry = (user_overrides().get("materials") or {}).get(mid)
        if entry is None:
            raise KeyError(f"no material {mid!r} of yours")
        reset_rule(f"materials.{mid}")
        fin = user_overrides().get("finishes") or {}
        for slot, v in fin.items():  # anything that used it goes back to the default finish
            if v == mid:
                reset_rule(f"finishes.{slot}")
            elif isinstance(v, dict):
                for rt, x in v.items():
                    if x == mid:
                        reset_rule(f"finishes.{slot}.{rt}")
        if entry.get("texture"):
            f = studio_dir() / "textures" / entry["texture"]
            if f.exists():
                f.unlink()

    # ---- pages --------------------------------------------------------------------------------
    def viewer(self, plan_rel: str | None = None) -> str:
        from ..viewer import viewer_page

        rules = self.rules()
        plan = Plan.load(LIB.resolve(plan_rel)) if plan_rel else self.plan()
        return viewer_page(plan, rules, rules_name="Studio", texture_url=self.texture_url,
                           extra={"keep_camera": not plan_rel})


def claude_status() -> dict:
    """Whether Claude Desktop can use this program: as an installed extension, or in its config file; and
    whether this copy (the app) can install or update the extension itself."""
    from .. import claude_ext
    from ..app import SERVER_KEY, claude_config_path

    ext = claude_ext.status()
    out = {"inside_claude": os.environ.get("FLOORPLAN_UNDER_MCP") == "1", "extension": ext["installed"], "config": False,
           "extension_version": ext["version"], "app_version": ext["app_version"], "can_install": ext["can_install"],
           "needs_update": ext["needs_update"]}
    cfg = claude_config_path()
    try:
        out["config"] = SERVER_KEY in (json.loads(cfg.read_text(encoding="utf-8") or "{}").get("mcpServers") or {})
    except (OSError, ValueError):
        pass
    out["connected"] = out["inside_claude"] or out["extension"] or out["config"]
    return out


def _reveal_file(p: Path) -> None:
    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", str(p)])  # noqa: S603, S607
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(p)])  # noqa: S603, S607
    else:
        subprocess.Popen(["xdg-open", str(p.parent)])  # noqa: S603, S607


def _reveal(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(folder)  # type: ignore[attr-defined]  # noqa: S606
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)])  # noqa: S603


def make_handler(studio: Studio, port_ref: list):
    class Handler(BaseHTTPRequestHandler):
        server_version = "FloorplanStudio"

        def log_message(self, *a):  # quiet: the MCP server's stdout is the protocol channel
            pass

        def _host_ok(self) -> bool:
            # only pages served from this computer may talk to the Studio (blocks DNS-rebinding tricks)
            host = (self.headers.get("Host") or "").lower()
            return host in (f"127.0.0.1:{port_ref[0]}", f"localhost:{port_ref[0]}")

        def _send(self, code: int, body: bytes, ctype: str, cache: bool = False) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data, code: int = 200) -> None:
            self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _raw(self, p: Path, download: bool) -> None:
            types = {".html": "text/html; charset=utf-8", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                     ".json": "application/json; charset=utf-8", ".pdf": "application/pdf", ".yaml": "text/plain; charset=utf-8",
                     ".dxf": "application/dxf", ".glb": "model/gltf-binary", ".ifc": "application/x-step"}
            body = p.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", types.get(p.suffix.lower(), "application/octet-stream"))
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            # a file from the folder runs in a sandbox: it cannot use the app's own controls
            self.send_header("Content-Security-Policy", "sandbox allow-scripts allow-downloads")
            if download or p.suffix.lower() not in types or p.suffix.lower() in (".dxf", ".glb", ".ifc"):
                self.send_header("Content-Disposition", f'attachment; filename="{p.name}"')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            url = urlparse(self.path)
            try:
                if url.path == "/":
                    page = (HERE / "studio.html").read_bytes()
                    return self._send(200, page, "text/html; charset=utf-8")
                q = {k: v[0] for k, v in parse_qs(url.query).items()}
                if url.path == "/viewer":
                    with studio.lock:
                        return self._send(200, studio.viewer(q.get("plan")).encode("utf-8"), "text/html; charset=utf-8")
                if url.path == "/file":
                    return self._send(200, (HERE / "file.html").read_bytes(), "text/html; charset=utf-8")
                if url.path == "/api/files":
                    return self._json({"folder": str(LIB.root()), "groups": LIB.list_files()})
                if url.path == "/api/file":
                    with studio.lock:
                        return self._json(LIB.describe(LIB.resolve(q["path"])))
                if url.path == "/api/file/picture":
                    with studio.lock:
                        pic = LIB.picture(LIB.resolve(q["path"]), q.get("view", "dollhouse"))
                    if pic is None:
                        return self._send(404, b"no picture for this file", "text/plain")
                    ctype = "image/jpeg" if pic.suffix.lower() in (".jpg", ".jpeg") else "image/png"
                    return self._send(200, pic.read_bytes(), ctype)
                if url.path == "/raw":
                    p = LIB.resolve(q["path"])
                    return self._raw(p, download="download" in q)
                if url.path == "/api/file/cad3d":  # the 3D model as a CAD file (DXF), downloaded, not saved
                    from .. import cad3d
                    from ..model3d import build_model3d

                    p = LIB.resolve(q["path"])
                    with studio.lock:
                        src = LIB.sibling_plan(p)
                        if src is not None:  # from the plan: layers per storey and kind
                            plan = Plan.load(src)
                            doc, name = cad3d.model_doc(build_model3d(plan, studio.rules()), plan.name), LIB._slug(plan.name)
                        elif p.suffix.lower() == ".glb":
                            doc, name = cad3d.glb_doc(p), LIB._slug(p.stem) or "model"
                        else:
                            raise ValueError("this file has no 3D model to turn into a CAD file")
                    body = cad3d.dxf_bytes(doc)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/dxf")
                    self.send_header("Content-Disposition", f'attachment; filename="{name}-3d.dxf"')
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)
                    return None
                if url.path == "/api/rules/download":
                    body = user_rules_file().read_bytes() if user_rules_file().exists() else b"# no changes from the defaults yet\n"
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-yaml; charset=utf-8")
                    self.send_header("Content-Disposition", 'attachment; filename="floorplan-rules.yaml"')
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return None
                if url.path == "/api/state":
                    with studio.lock:
                        return self._json(studio.state())
                if url.path == "/api/look":
                    with studio.lock:
                        return self._json(studio.look())
                if url.path.startswith("/api/texture/"):
                    mid = unquote(url.path.rsplit("/", 1)[1])
                    b = MAT.image_bytes(studio.rules(), mid)
                    if not b:
                        return self._send(404, b"no texture", "text/plain")
                    return self._send(200, b[0], b[1], cache="v" in parse_qs(url.query))
                return self._send(404, b"not found", "text/plain")
            except (KeyError, ValueError, FileNotFoundError) as e:
                return self._json({"error": str(e.args[0] if e.args else e)}, 400)

        def do_POST(self):  # noqa: N802
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._json({"error": "send JSON"}, 415)
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_UPLOAD:
                return self._json({"error": "that file is too big (25 MB at most)"}, 413)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
                path = urlparse(self.path).path
                with studio.lock:
                    out: dict = {}
                    if path == "/api/rule":
                        set_rule(body["key"], body.get("value"))
                    elif path == "/api/rule/reset":
                        reset_rule(body["key"])
                    elif path == "/api/finish":
                        studio.set_finish(body["slot"], body.get("material"), body.get("room_type"))
                    elif path == "/api/material":
                        out["created"] = studio.add_material(body)
                    elif path == "/api/material/delete":
                        studio.delete_material(body["id"])
                    elif path == "/api/plan":
                        if body["file"] not in {p["file"] for p in find_plans()}:
                            raise ValueError("pick one of the listed plans")
                        studio.plan_file = body["file"]
                    elif path == "/api/reveal":
                        _reveal(studio_dir())
                    elif path == "/api/file/reveal":
                        _reveal_file(LIB.resolve(body["path"]))
                    elif path == "/api/folder/reveal":
                        _reveal(LIB.root())
                    elif path == "/api/claude/reveal":  # the prepared extension file, to install it by hand
                        from .. import claude_ext

                        f = claude_ext.prepared_path()
                        if f is None or not f.exists():
                            raise FileNotFoundError("press Install in Claude Desktop first")
                        _reveal_file(f)
                    elif path == "/api/file/show":  # show this plan in the Materials and Rules 3D view
                        p = LIB.resolve(body["path"])
                        Plan.load(p)
                        studio.plan_file = str(p)
                    elif path == "/api/rules/load":
                        out["loaded"] = studio.load_rules_file(body["text"])
                    elif path == "/api/claude/connect":
                        from .. import claude_ext

                        if claude_ext.bundled() is not None:  # the app: install (or update) the real extension
                            r = claude_ext.install(workdir())
                            out.update(message=r["message"], extension_file=r["file"], opened=r["opened"])
                        else:
                            from ..app import install_claude

                            out["message"] = install_claude(workdir=str(workdir()))
                    else:
                        return self._json({"error": "unknown action"}, 404)
                    return self._json({**out, "state": studio.state(), "look": studio.look()})
            except (KeyError, ValueError, FileNotFoundError, json.JSONDecodeError) as e:
                return self._json({"error": str(e.args[0] if e.args else e)}, 400)

    return Handler


_running: dict = {}


def start(plan_file: str | None = None, open_browser: bool = True, page: str = "") -> str:
    """Start the Studio (once per program run) and return its address (with `page`, e.g. '?file=house.json')."""
    if "url" not in _running:
        studio = Studio(plan_file)
        port_ref = [0]
        handler = make_handler(studio, port_ref)
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", PREFERRED_PORT), handler)
        except OSError:  # taken (another copy running): any free port
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port_ref[0] = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True, name="studio").start()
        _running.update(url=f"http://127.0.0.1:{port_ref[0]}/", studio=studio, httpd=httpd)
    elif plan_file:
        _running["studio"].plan_file = plan_file
    if open_browser and not os.environ.get("FLOORPLAN_NO_BROWSER"):
        webbrowser.open(_running["url"] + page)
    return _running["url"] + page


def serve_forever(plan_file: str | None = None, open_browser: bool = True) -> None:
    """For `FloorplanCAD studio`: run until Ctrl-C."""
    url = start(plan_file, open_browser)
    print(f"Floorplan CAD Studio is running at {url}\nYour settings: {user_rules_file()}\nPress Ctrl-C to stop.", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        _running["httpd"].shutdown()
