"""The Studio, the program's app: a page in the browser (or the desktop window), served by the program itself on this
computer only.

On the left, projects (one folder each, made from a DXF drawing, a 3D viewer or nothing) and the library shared by
every project: materials, and named rules files. A project's files are listed beside the file being looked at, and
the Claude panel on the right works on the open project. A project picks a rules file and keeps its own changes on
top of it (rules and material choices); Claude's set_rule / set_finish / add_material tools write the same files, so
Claude and the app agree.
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
from .. import projects as PJ
from ..model import Plan
from ..paths import (
    DEFAULT_RULES_NAME, UNITS, materials_file, project_info, rules_file, save_project_info, save_settings,
    set_project, settings, studio_dir, units, user_rules_file, workdir,
)
from ..rules import (
    _merge, clear_project_rules, defaults, delete_rules_file, load_rules, new_rules_file, project_rule_changes,
    rename_rules_file, reset_rule, rules_names, rules_overrides, save_project_rules_as, save_user_overrides, set_rule,
)

HERE = Path(__file__).parent
SAMPLE = HERE.parent / "samples" / "sample-house.json"
PREFERRED_PORT = 8723
MAX_UPLOAD = 60 * 1024 * 1024  # a DXF of up to ~40 MB, sent as base64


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
    """Say which material a part of the building uses (None = its plain colour; for floors, the room colours).
    With a project open it is that project's choice; otherwise the rules file's."""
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


def add_material(name: str, *, pattern: str | None = None, colors: list | None = None, image=None, drawing: dict | None = None,
                 size_mm: float = 1000, roughness: float = 0.8, metalness: float = 0.0, opacity: float = 1.0, kind: str = "any",
                 use_for: str | None = None, room_type: str | None = None) -> str:
    """Add a material to the library (and optionally use it straight away). Returns its id."""
    mid, entry = MAT.new_material(name, pattern=pattern, colors=colors, image=image, drawing=drawing, size_mm=size_mm,
                                  roughness=roughness, metalness=metalness, opacity=opacity, kind=kind,
                                  existing=MAT.library(load_rules()))
    set_rule(f"materials.{mid}", entry)
    if use_for:
        set_finish(use_for, mid, room_type)
    return mid


def _own_texture(name: str | None) -> Path | None:
    """A texture file in the Studio's own folder (not a bundled one)."""
    if not name or Path(name).is_absolute():
        return None
    f = studio_dir() / "textures" / name
    return f if f.exists() else None


def update_material(mid: str, **changes) -> dict:
    """Change a material in the library: its name, size, shine, see-through, what it suits, its colours, or how its
    texture is made (a new pattern, drawing or image). A built-in material keeps its id; the change is saved in the
    library over it (delete_material puts it back). Returns {id, changed, material}."""
    rules = load_rules()
    old = dict(MAT.material(rules, mid))  # raises if unknown
    changes = {k: v for k, v in changes.items() if v is not None}
    if not changes:
        raise ValueError("say what to change: name, pattern, colors, drawing, image, size_mm, roughness, metalness, opacity or kind")
    new = MAT.changed_material(old, mid, **changes)
    builtin = mid in (defaults().get("materials") or {})
    if not builtin:
        new = {k: v for k, v in new.items() if v is not None}
    set_rule(f"materials.{mid}", new)
    gone = _own_texture(old.get("texture"))
    if gone is not None and old.get("texture") != new.get("texture"):
        gone.unlink()  # its old image, replaced
    return {"id": mid, "changed": sorted(changes), "material": MAT.describe(load_rules())["materials"][mid]}


def delete_material(mid: str) -> dict:
    """Take a material out of the library. Whatever used it (in any rules file or project) goes back to the layer
    below. A built-in material can't be deleted, but a change made to it is undone. Returns what was done."""
    from ..rules import materials_overrides

    builtin = mid in (defaults().get("materials") or {})
    entry = (materials_overrides().get("materials") or {}).get(mid)
    if builtin:
        if entry is None:
            raise ValueError("built-in materials cannot be deleted")
        reset_rule(f"materials.{mid}")
        gone = _own_texture(entry.get("texture"))
        if gone is not None and gone.name != (defaults()["materials"][mid].get("texture")):
            gone.unlink()
        return {"id": mid, "deleted": False, "restored": "the built-in version"}
    if entry is None:
        raise KeyError(f"no material {mid!r} of yours")
    reset_rule(f"materials.{mid}")
    used_by: list[str] = []

    def unuse(fin: dict, reset, where: str) -> None:  # anything that used it goes back to the layer below
        for slot, v in list(fin.items()):
            if v == mid:
                reset(f"finishes.{slot}")
                used_by.append(where)
            elif isinstance(v, dict):
                for rt, x in v.items():
                    if x == mid:
                        reset(f"finishes.{slot}.{rt}")
                        used_by.append(where)

    for n in rules_names():
        unuse(rules_overrides(n).get("finishes") or {}, lambda k, n=n: reset_rule(k, rules_name=n), f"rules file {n}")
    for p in PJ.list_projects():
        f = PJ.folder(p["id"])
        d = project_info(f)
        fin = d.get("finishes") or {}
        before = json.dumps(fin, sort_keys=True)
        for slot, v in list(fin.items()):
            if v == mid:
                del fin[slot]
            elif isinstance(v, dict):
                fin[slot] = {rt: x for rt, x in v.items() if x != mid}
        if json.dumps(fin, sort_keys=True) != before:
            used_by.append(f"project {p['name']}")
        d["finishes"] = fin
        save_project_info(d, f)
    gone = _own_texture(entry.get("texture"))
    if gone is not None:
        gone.unlink()
    return {"id": mid, "deleted": True, "was_used_by": sorted(set(used_by))}


def _data_url(s: str) -> bytes:
    m = re.match(r"data:[^;,]*(;base64)?,(.*)$", s or "", re.S)
    if not m:
        raise ValueError("send the file as a data: URL")
    return base64.b64decode(m.group(2)) if m.group(1) else unquote(m.group(2)).encode("utf-8")


class Studio:
    def __init__(self, plan_file: str | None = None):
        self.plan_file = plan_file
        self.lock = threading.Lock()  # the open project, its rules and materials: held briefly
        self.draw = threading.Lock()  # one drawing at a time, apart from the lock above: a drawing takes seconds
        self.project: str | None = None
        self.editing_rules = DEFAULT_RULES_NAME  # the rules file open on the library's Rules files page
        last = settings().get("last_project")
        if last:
            try:
                self.open_project(last, remember=False)
            except (KeyError, ValueError):
                pass

    # ---- projects -----------------------------------------------------------------------------
    def open_project(self, pid: str | None, remember: bool = True) -> None:
        if pid:
            set_project(PJ.folder(pid))
            self.project = pid
            self.plan_file = self._first_plan()
        else:
            set_project(None)
            self.project = None
        if remember:
            save_settings(last_project=pid)

    def project_files(self) -> list[dict]:
        return PJ.files(self.project) if self.project else []

    def restyle(self) -> None:
        """A project's materials changed: its 3D viewers (HTML files) follow."""
        if self.project:
            PJ.restyle_viewers(PJ.folder(self.project), self.rules())

    # ---- state ------------------------------------------------------------------------------
    def rules(self) -> dict:
        return load_rules()

    def _first_plan(self) -> str | None:
        plans = [f for f in (f for g in self.project_files() for f in g["files"]) if f["kind"] == "plan"]
        return str(LIB.root() / plans[0]["path"]) if plans else None

    def plan(self) -> Plan | None:
        if self.project and not (self.plan_file and Path(self.plan_file).exists()):
            self.plan_file = self._first_plan()  # the project was empty when it was opened, and Claude has drawn it since
        if self.plan_file and Path(self.plan_file).exists():
            return Plan.load(self.plan_file)
        return None

    @staticmethod
    def _rel(p: str) -> str:
        try:
            return LIB.rel(Path(p))
        except ValueError:  # a plan outside the plans folder (given on the command line)
            return str(p)

    def stamp(self) -> str:
        f = materials_file()
        return hashlib.sha1(f.read_bytes()).hexdigest()[:10] if f.exists() else "0"

    def texture_url(self, mid: str) -> str:
        return f"/api/texture/{mid}?v={self.stamp()}"

    def look(self, rules: dict | None = None) -> dict:
        from ..viewer import look_json

        return look_json(rules or self.rules(), texture_url=self.texture_url)

    def state(self) -> dict:
        from .. import assistant

        rules = self.rules()
        lib = MAT.describe(rules)
        for mid, m in lib["materials"].items():
            m["thumb"] = self.texture_url(mid) if MAT.image_bytes(rules, mid) else None
        if self.editing_rules not in rules_names():
            self.editing_rules = DEFAULT_RULES_NAME
        shown = load_rules(rules_name=self.editing_rules)  # what the Rules files page edits
        plain = {k: v for k, v in shown.items() if k not in ("materials", "finishes", "units")}
        dflt = {k: v for k, v in defaults().items() if k not in ("materials", "finishes")}
        project = PJ.info(self.project) if self.project else None
        plan = self.plan()
        projects = PJ.list_projects()
        return {
            **lib,
            "rules": plain, "defaults": dflt,
            "changed": _flatten(rules_overrides(self.editing_rules)),
            "editing_rules": self.editing_rules,
            "rules_files": [{"name": n, "used_by": [p["name"] for p in projects if p["rules"] == n],
                             "changes": len(_flatten(rules_overrides(n)))} for n in rules_names()],
            # the project's Rules tab: the rules it is drawn with, what it changes itself, and its rules file's values
            "project_rules": {k: v for k, v in rules.items() if k not in ("materials", "finishes", "units")} if project else None,
            "project_changed": _flatten(project_rule_changes()) if project else [],
            "project_base": {k: v for k, v in load_rules(rules_name=project["rules"]).items()
                             if k not in ("materials", "finishes", "units")} if project else None,
            "style": self.style(),
            "room_types": [t for t in rules["room_types"] if t != "default"],
            "plan_room_types": sorted({r.type for r in plan.rooms}) if plan else [],
            "projects": projects, "project": project,
            "plan": {"file": self.plan_file, "rel": self._rel(self.plan_file) if plan else None,
                     "name": plan.name if plan else None},
            "units": units(), "sidebar": settings().get("sidebar", "open"),
            "chat_width": settings().get("chat_width", 0), "models": assistant.models(),
            "files": {"rules": str(rules_file(self.editing_rules)), "folder": str(studio_dir()), "plans_folder": str(workdir())},
            "claude": claude_status(),
        }

    def style(self) -> dict:
        """The My style page and the project's own notes; a file broken by hand is said there, not a dead app."""
        from .. import style

        out: dict = {"topics": style.TOPICS, "file": str(style.style_file()), "general": [], "project": []}
        try:
            out["general"] = style.notes()
        except ValueError as e:
            out["problem"] = str(e)
        if self.project:
            out["project"] = style.notes(PJ.folder(self.project))
        return out

    def load_rules_file(self, text: str) -> list[str]:
        """Use someone else's rules: a YAML file of changes (or a whole rules file) replaces the rules file being
        edited (materials in it join the library)."""
        import yaml

        try:
            new = yaml.safe_load(text) or {}
        except yaml.YAMLError as e:
            raise ValueError(f"that is not a rules file (YAML): {e}") from e
        if not isinstance(new, dict):
            raise ValueError("a rules file is a set of named settings, like the one 'Download' saves")
        unknown = [k for k in new if k not in defaults()]
        if unknown:
            raise ValueError(f"not rules this program knows: {', '.join(map(str, unknown[:6]))}")
        from ..export import build_dxf
        from ..validate import validate

        try:  # the rules must still draw and check a plan
            merged = _merge(defaults(), new)
            merged["units"] = units()
            sample = Plan.load(SAMPLE)
            validate(sample, merged)
            build_dxf(sample, merged)
        except Exception as e:  # noqa: BLE001
            raise ValueError(f"those rules don't work: {e}") from e
        f = rules_file(self.editing_rules)
        if f.exists():
            f.with_suffix(".yaml.bak").write_bytes(f.read_bytes())
        save_user_overrides(new, self.editing_rules)
        return list(new)

    # ---- actions ----------------------------------------------------------------------------
    def set_finish(self, slot: str, material: str | None, room_type: str | None = None) -> None:
        set_finish(slot, material, room_type)
        self.restyle()

    def add_material(self, body: dict) -> str:
        image = None
        if body.get("image"):
            m = re.match(r"data:image/[\w.+-]+;base64,(.*)$", body["image"], re.S)
            if not m:
                raise ValueError("the image must be a data: URL of a picture")
            image = base64.b64decode(m.group(1))
        mid = add_material(body.get("name", ""), pattern=None if image else body.get("pattern"), colors=body.get("colors"),
                           image=image, size_mm=float(body.get("size_mm") or 1000), roughness=float(body.get("roughness", 0.8)),
                           metalness=float(body.get("metalness", 0.0)), opacity=float(body.get("opacity", 1.0)),
                           kind=body.get("kind") or "any", use_for=body.get("use_for"), room_type=body.get("room_type"))
        if body.get("use_for"):
            self.restyle()
        return mid

    def delete_material(self, mid: str) -> dict:
        out = delete_material(mid)
        self.restyle()
        return out

    def update_material(self, mid: str, changes: dict) -> dict:
        out = update_material(mid, **changes)
        self.restyle()
        return out

    # ---- pages --------------------------------------------------------------------------------
    def viewer(self, plan_rel: str | None = None) -> str:
        """The live 3D page. Takes the locks itself: what to show under one, the slow building under the other."""
        from ..viewer import viewer_page

        with self.lock:
            rules = self.rules()
            plan = Plan.load(LIB.resolve(plan_rel)) if plan_rel else self.plan() or Plan.load(SAMPLE)
            name = PJ.info(self.project)["rules"] if self.project else "Library"
        with self.draw:
            return viewer_page(plan, rules, rules_name=name, texture_url=self.texture_url,
                               extra={"keep_camera": not plan_rel, "embed": True})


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

        def _send(self, code: int, body: bytes, ctype: str, cache: bool = False, save_as: str = "") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if save_as:
                self.send_header("Content-Disposition", f'attachment; filename="{save_as}"')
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
                if url.path == "/viewer" and q.get("dxf"):  # a 3D DXF itself, orbitable like the HTML viewer
                    from ..viewer import dxf_viewer_page

                    with studio.lock:
                        dxf, units_ = LIB.resolve(q["dxf"]), studio.rules().get("units", "m")
                    with studio.draw:
                        page = dxf_viewer_page(dxf, units_, embed=True)
                    if page is None:
                        return self._send(404, b"this DXF has no 3D parts", "text/plain")
                    return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
                if url.path == "/viewer":
                    return self._send(200, studio.viewer(q.get("plan")).encode("utf-8"), "text/html; charset=utf-8")
                if url.path == "/file":
                    return self._send(200, (HERE / "file.html").read_bytes(), "text/html; charset=utf-8")
                if url.path == "/api/files":  # the open project's files; ?scope=other: files in no project
                    with studio.lock:
                        if q.get("scope") == "other":
                            groups = PJ.other_files()
                        elif studio.project:
                            groups = studio.project_files()
                        else:
                            groups = LIB.list_files()
                    return self._json({"folder": str(LIB.root()), "project": studio.project, "groups": groups})
                if url.path == "/api/file":
                    with studio.lock:
                        p, rules = LIB.resolve(q["path"]), studio.rules()
                    return self._json(LIB.describe(p, rules))
                if url.path == "/api/plan/items":  # what can be dragged in the 2D and 3D views
                    from .. import arrange

                    with studio.lock:
                        p, rules = LIB.resolve(q["path"]), studio.rules()
                    return self._json({**arrange.items(Plan.load(p), rules), "undo": arrange.undo_count(p)})
                if url.path == "/api/file/picture":
                    with studio.lock:
                        p, rules = LIB.resolve(q["path"]), studio.rules()
                    with studio.draw:
                        pic = LIB.picture(p, q.get("view", "dollhouse"), vector=q.get("fmt") == "svg", rules=rules)
                    if pic is None:
                        return self._send(404, b"no picture for this file", "text/plain")
                    ctype = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".svg": "image/svg+xml"}.get(pic.suffix.lower(), "image/png")
                    return self._send(200, pic.read_bytes(), ctype)
                if url.path == "/raw":
                    p = LIB.resolve(q["path"])
                    return self._raw(p, download="download" in q)
                if url.path == "/api/file/cad2d":  # the plan's drawing as a DXF, downloaded, not saved
                    from .. import cad3d
                    from ..export import build_dxf_for_export

                    p = LIB.resolve(q["path"])
                    with studio.lock:
                        plan, rules = Plan.load(p), studio.rules()
                    with studio.draw:
                        body = cad3d.dxf_bytes(build_dxf_for_export(plan, rules))
                    return self._send(200, body, "application/dxf", save_as=f"{LIB._slug(plan.name) or 'plan'}.dxf")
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
                    return self._send(200, cad3d.dxf_bytes(doc), "application/dxf", save_as=f"{name}-3d.dxf")
                if url.path == "/api/rules/download":
                    name = q.get("name") or studio.editing_rules
                    if name not in rules_names():
                        raise KeyError(f"no rules file {name!r}")
                    rf = rules_file(name)
                    body = rf.read_bytes() if rf.exists() else b"# no changes from the defaults yet\n"
                    fname = re.sub(r"[^\w.-]+", "-", f"floorplan-rules-{name}").strip("-") + ".yaml"
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-yaml; charset=utf-8")
                    self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return None
                if url.path.startswith("/api/assistant"):  # the Claude panel: never under the plan lock
                    from .. import assistant

                    if url.path == "/api/assistant/status":
                        return self._json(assistant.status(refresh="refresh" in q))
                    if url.path == "/api/assistant":  # waits (up to 20 s) for something new after `since`
                        snap = assistant.chat(q.get("scope", "")).wait(int(q.get("since", -1)))
                        return self._json({**snap, "scope": q.get("scope", ""), "busy": assistant.running_scopes()})
                    if url.path.startswith("/api/assistant/image/"):
                        img = assistant.chat(q.get("scope", "")).image(url.path.rsplit("/", 1)[1])
                        if img is None:
                            return self._send(404, b"no such picture", "text/plain")
                        return self._send(200, img[0], img[1], cache=True)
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
            except Exception as e:  # noqa: BLE001 - a bug answers 500 (logged), not a dropped connection the page waits on
                import traceback
                print(f"[studio] GET {url.path} failed:", file=sys.stderr)
                traceback.print_exc()
                return self._json({"error": f"{type(e).__name__}: {e}"}, 500)

        def _assistant(self, path: str, body: dict):
            """The Claude panel's actions: send a message, stop, start a new chat, sign in."""
            from .. import assistant

            if not assistant.available():
                return self._json({"error": "the Claude panel is off in this copy"}, 400)
            try:
                scope = str(body.get("scope") or "")
                if scope:
                    PJ.folder(scope)  # a project that exists
                c = assistant.chat(scope)
                out: dict = {}
                if path == "/api/assistant/send":
                    if not scope:
                        c.rules_name = studio.editing_rules
                    c.send(str(body.get("text", "")), [(str(f.get("name")), _data_url(f.get("data"))) for f in body.get("files") or []])
                elif path == "/api/assistant/stop":
                    c.stop()
                elif path == "/api/assistant/new":
                    c.reset()
                elif path == "/api/assistant/login":
                    out["message"] = assistant.login()
                else:
                    return self._json({"error": "unknown action"}, 404)
                return self._json({**out, "chat": {**c.snapshot(), "scope": scope}})
            except (KeyError, ValueError, RuntimeError, OSError) as e:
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
                if path.startswith("/api/assistant/"):
                    return self._assistant(path, body)
                with studio.lock:
                    out: dict = {}
                    if path == "/api/plan/change":  # something dragged, turned or put back in a view
                        from .. import arrange, assistant

                        if studio.project and studio.project in assistant.running_scopes():
                            raise ValueError("Claude is working on this plan: move things when it has finished")
                        p = LIB.resolve(body["path"])
                        r = arrange.change(p, studio.rules(), body["do"], body.get("ids"), body.get("dx", 0), body.get("dy", 0))
                        return self._json({**r, "save": LIB.save_mark(p)})
                    if path == "/api/rule":  # rules_file: in that rules file (the library page), else the project
                        set_rule(body["key"], body.get("value"), rules_name=body.get("rules_file"), scope=body.get("scope"))
                        if str(body["key"]).startswith("finishes") and not body.get("rules_file"):
                            studio.restyle()
                    elif path == "/api/rule/reset":
                        reset_rule(body["key"], rules_name=body.get("rules_file"), scope=body.get("scope"))
                        if str(body["key"]).startswith("finishes") and not body.get("rules_file"):
                            studio.restyle()
                    elif path.startswith("/api/style/"):
                        from .. import assistant, style

                        own = None
                        if body.get("project"):  # a note of the open project's, not a general one
                            if not studio.project:
                                raise ValueError("open a project first")
                            own = PJ.folder(studio.project)
                        do = path.rsplit("/", 1)[1]
                        if do == "add":
                            style.add(body.get("text", ""), body.get("topic", "other"), own)
                        elif do == "edit":
                            style.edit(body["id"], body.get("text", ""), body.get("topic", "other"), own)
                        elif do == "delete":
                            style.remove(body["id"], own)
                        elif do == "general" and own:
                            style.make_general(body["id"], own)
                        elif do == "undo":  # what Claude saved in a chat
                            assistant.chat(str(body.get("scope") or "")).undo_style(str(body.get("step")))
                        else:
                            return self._json({"error": "unknown action"}, 404)
                    elif path == "/api/project/new":
                        data = _data_url(body["data"]) if body.get("data") else None
                        p = PJ.create(body.get("name", ""), body.get("source_name"), data)
                        studio.open_project(p["id"])
                        out["created"] = p
                    elif path == "/api/project/open":
                        studio.open_project(body.get("id") or None)
                    elif path == "/api/project/from":  # a file from "other files" becomes a project
                        p = PJ.make_from(body["path"])
                        studio.open_project(p["id"])
                        out["created"] = p
                    elif path == "/api/project/rules":
                        PJ.set_rules(body["id"], body["rules"])
                        if body["id"] == studio.project:
                            studio.open_project(studio.project, remember=False)
                            studio.restyle()
                    elif path == "/api/project/rules/clear":  # drop the open project's own rule changes
                        out["cleared"] = clear_project_rules()
                    elif path == "/api/project/rules/save":  # its rules become a rules file in the library
                        out["saved"] = save_project_rules_as(body.get("name", ""))
                        studio.open_project(studio.project, remember=False)
                    elif path == "/api/project/rename":
                        PJ.rename(body["id"], body["name"])
                    elif path == "/api/rulesfile/new":
                        studio.editing_rules = new_rules_file(body["name"], body.get("copy_from"))
                    elif path == "/api/rulesfile/rename":
                        new = rename_rules_file(body["name"], body["new_name"])
                        studio.editing_rules = new
                    elif path == "/api/rulesfile/delete":
                        delete_rules_file(body["name"])
                        studio.editing_rules = DEFAULT_RULES_NAME
                    elif path == "/api/rulesfile/edit":
                        if body["name"] not in rules_names():
                            raise KeyError(f"no rules file {body['name']!r}")
                        studio.editing_rules = body["name"]
                    elif path == "/api/settings":
                        from .. import assistant

                        changes = {}
                        if "units" in body:
                            if body["units"] not in UNITS:
                                raise ValueError("units are m or ft")
                            changes["units"] = body["units"]
                        if body.get("sidebar") in ("open", "closed"):
                            changes["sidebar"] = body["sidebar"]
                        if "chat_model" in body:  # '' is Claude Code's own default
                            if body["chat_model"] not in ("", *[m[0] for m in assistant.MODELS]):
                                raise ValueError("pick one of the listed models")
                            changes["chat_model"] = body["chat_model"]
                        if "chat_width" in body:  # the Claude panel, in pixels; 0 is the usual width
                            changes["chat_width"] = max(0, min(int(body["chat_width"]), 4000))
                        save_settings(**changes)
                    elif path == "/api/finish":
                        studio.set_finish(body["slot"], body.get("material"), body.get("room_type"))
                    elif path == "/api/material":
                        out["created"] = studio.add_material(body)
                    elif path == "/api/material/delete":
                        out["deleted"] = studio.delete_material(body["id"])
                    elif path == "/api/material/update":
                        out["updated"] = studio.update_material(body["id"], body.get("changes") or {})
                    elif path == "/api/plan":
                        if body["file"] not in {p["file"] for p in find_plans()}:
                            raise ValueError("pick one of the listed plans")
                        studio.plan_file = body["file"]
                    elif path == "/api/reveal":
                        _reveal(studio_dir())
                    elif path == "/api/file/reveal":
                        _reveal_file(LIB.resolve(body["path"]))
                    elif path == "/api/folder/reveal":
                        _reveal(PJ.folder(studio.project) if studio.project else LIB.root())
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


class _Server(ThreadingHTTPServer):
    """Owns its port alone. Python's HTTP server turns on SO_REUSEADDR, which on Windows lets a second program bind
    a port another is already listening on; the two then share it and requests reach either one. Without it (and
    with SO_EXCLUSIVEADDRUSE on Windows) a second copy gets 'address in use' and takes a free port instead."""

    allow_reuse_address = False

    def server_bind(self) -> None:
        import socket

        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def start(plan_file: str | None = None, open_browser: bool = True, page: str = "") -> str:
    """Start the Studio (once per program run) and return its address (with `page`, e.g. '?file=house.json')."""
    if "url" not in _running:
        studio = Studio(plan_file)
        port_ref = [0]
        handler = make_handler(studio, port_ref)
        want = int(os.environ.get("FLOORPLAN_PORT") or PREFERRED_PORT)  # the same port each time: open pages reconnect
        try:
            httpd = _Server(("127.0.0.1", want), handler)
        except OSError:  # taken (another copy running): any free port
            print(f"[studio] port {want} is taken (another copy running?); using a free port",
                  file=sys.stderr, flush=True)
            httpd = _Server(("127.0.0.1", 0), handler)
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
