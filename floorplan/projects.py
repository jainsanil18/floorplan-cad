"""Projects: one folder per job in the plans folder, made from a DXF drawing, a 3D viewer (HTML) or nothing.

A project folder holds its source file, the plan, every export, and project.json:
    {"name": ..., "source": "house.dxf", "rules": "Default", "finishes": {...}, "created": ...}
`rules` names a rules file in the library (Studio); `finishes` are this project's own material choices, layered
over the rules (see rules.py). Files in the plans folder outside any project are "other files", and any of them
can be turned into a project.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
from pathlib import Path

from . import library as LIB
from .paths import DEFAULT_RULES_NAME, PROJECT_FILE, project_info, rules_file, save_project_info, workdir

VIEWER_MARK = '<script type="application/json" id="model">'
SOURCES = {".dxf": "dxf", ".html": "html", ".htm": "html", ".json": "plan"}


def root() -> Path:
    return workdir()


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "project"


def check_name(name: str) -> str:
    name = " ".join(str(name or "").split())
    if not name or len(name) > 80:
        raise ValueError("give the project a name (up to 80 characters)")
    return name


def is_project(folder: Path) -> bool:
    return (folder / PROJECT_FILE).is_file()


def folder(pid: str) -> Path:
    """A project's folder from its id (the folder's name in the plans folder)."""
    if not pid or "/" in pid or "\\" in pid or pid.startswith("."):
        raise ValueError("no such project")
    f = root() / pid
    if not is_project(f):
        raise KeyError(f"no project {pid!r}")
    return f


def _newest(f: Path) -> float:
    try:
        return max([p.stat().st_mtime for p in f.iterdir() if p.is_file()] + [f.stat().st_mtime])
    except OSError:
        return 0


def info(pid: str) -> dict:
    f = folder(pid)
    d = project_info(f)
    src = d.get("source")
    return {"id": pid, "name": d.get("name") or pid, "source": src,
            "source_kind": SOURCES.get(Path(src).suffix.lower()) if src else None,
            "rules": d.get("rules") if d.get("rules") and (d["rules"] == DEFAULT_RULES_NAME or rules_file(d["rules"]).exists())
            else DEFAULT_RULES_NAME,
            "finishes": d.get("finishes") or {},
            "modified": dt.datetime.fromtimestamp(_newest(f)).isoformat(timespec="seconds")}


def list_projects() -> list[dict]:
    base = root()
    if not base.is_dir():
        return []
    out = [info(p.name) for p in base.iterdir() if p.is_dir() and not p.name.startswith(".") and is_project(p)]
    return sorted(out, key=lambda p: p["modified"], reverse=True)


def files(pid: str) -> list[dict]:
    """A project's files, grouped by plan like the plans folder (paths are relative to the plans folder)."""
    folder(pid)
    pre = pid + "/"
    return [g for g in LIB.list_files() if g["files"] and all(f["path"].startswith(pre) for f in g["files"])]


def other_files() -> list[dict]:
    """Files in the plans folder that are in no project (made before projects, or by Claude Desktop)."""
    ids = {p["id"] + "/" for p in list_projects()}
    out = []
    for g in LIB.list_files():
        fs = [f for f in g["files"] if not any(f["path"].startswith(i) for i in ids)]
        if fs:
            out.append({**g, "files": fs})
    return out


def _new_folder(name: str) -> Path:
    base, slug = root(), _slug(name)
    base.mkdir(parents=True, exist_ok=True)
    f, n = base / slug, 2
    while f.exists():
        f, n = base / f"{slug}-{n}", n + 1
    f.mkdir()
    return f


def is_viewer(text: str) -> bool:
    return VIEWER_MARK in text


def create(name: str, source_name: str | None = None, data: bytes | None = None) -> dict:
    """Make a project. With a source file (its name and bytes): a DXF is imported into a plan, a 3D viewer made by
    this program is kept as it is (its materials can be changed), a plan file is copied in."""
    name = check_name(name)
    kind = None
    if source_name:
        kind = SOURCES.get(Path(source_name).suffix.lower())
        if kind is None:
            raise ValueError("a project starts from a DXF drawing (.dxf) or a 3D viewer made by Floorplan CAD (.html)")
        if data is None or not data:
            raise ValueError("that file is empty")
        if kind == "html" and not is_viewer(data[:400_000].decode("utf-8", "replace")):
            raise ValueError("that HTML file isn't a 3D viewer made by Floorplan CAD, so its materials can't be changed")
    f = _new_folder(name)
    save_project_info({"name": name, "source": Path(source_name).name if source_name else None, "rules": DEFAULT_RULES_NAME,
                       "finishes": {}, "created": dt.datetime.now().isoformat(timespec="seconds")}, f)
    out: dict = {"id": f.name}
    try:
        if source_name:
            src = f / Path(source_name).name
            src.write_bytes(data)
            out.update(_take_in(f, src, name))
    except Exception:
        shutil.rmtree(f, ignore_errors=True)  # no half-made project left behind
        raise
    return {**info(f.name), **out}


def _take_in(f: Path, src: Path, name: str) -> dict:
    """Do what a new source file needs: import a DXF, check a plan."""
    from .paths import set_project
    from .session import PlanSession

    kind = SOURCES.get(src.suffix.lower())
    if kind == "dxf":
        set_project(f)  # the import uses this project's rules
        s = PlanSession(workdir=f)
        rep = s.import_dxf(str(src), name=name)
        return {"plan": LIB.rel(s.path), "import": {k: rep.get(k) for k in ("rooms", "check", "method", "size_check") if k in rep}}
    if kind == "plan":
        from .model import Plan

        if not Plan.load(src).rooms:
            raise ValueError("that JSON file isn't a floor plan")
        return {"plan": LIB.rel(src)}
    return {}


def make_from(rel_path: str) -> dict:
    """Turn a file from "other files" into a project: it and the files made from the same plan move into a new
    project folder (nothing is deleted)."""
    p = LIB.resolve(rel_path)
    group = next((g for g in other_files() if any(x["path"] == LIB.rel(p) for x in g["files"])), None)
    if group is None:
        raise ValueError("that file is in a project already")
    name = group.get("plan") or p.stem.replace("-", " ").replace("_", " ").strip().capitalize()
    plan = next((x for x in group["files"] if x["kind"] == "plan"), None)
    source = p if p.suffix.lower() in SOURCES else (LIB.root() / plan["path"] if plan else p)
    f = _new_folder(name)
    save_project_info({"name": name, "source": source.name, "rules": DEFAULT_RULES_NAME, "finishes": {},
                       "created": dt.datetime.now().isoformat(timespec="seconds")}, f)
    for x in group["files"]:
        q = LIB.root() / x["path"]
        dest = f / q.name
        if dest.exists():
            dest = f / f"{q.stem}-{q.parent.name}{q.suffix}"
        shutil.move(str(q), str(dest))
    return info(f.name)


def set_rules(pid: str, name: str) -> dict:
    f = folder(pid)
    if name != DEFAULT_RULES_NAME and not rules_file(name).exists():
        raise KeyError(f"no rules file {name!r}")
    d = project_info(f)
    d["rules"] = name
    save_project_info(d, f)
    return info(pid)


def rename(pid: str, name: str) -> dict:
    f = folder(pid)
    d = project_info(f)
    d["name"] = check_name(name)
    save_project_info(d, f)
    return info(pid)


def rules_renamed(old: str, new: str | None) -> None:
    """A rules file was renamed (or deleted: new=None, back to Default): the projects that used it follow."""
    for p in list_projects():
        f = folder(p["id"])
        d = project_info(f)
        if d.get("rules") == old:
            d["rules"] = new or DEFAULT_RULES_NAME
            save_project_info(d, f)


def users_of(rules_name: str) -> list[str]:
    return [p["name"] for p in list_projects() if p["rules"] == rules_name]


# ---- 3D viewers keep up with the project's materials ------------------------------------------------
def restyle_viewers(f: Path, rules: dict) -> list[str]:
    """Write the project's current materials into every 3D viewer (HTML) in it, so a viewer opened on its own
    (sent to a client, say) looks like the app does."""
    from .viewer import look_json

    done = []
    for p in sorted(f.glob("*.htm*")):
        try:
            text = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        i = text.find(VIEWER_MARK)
        if i < 0:
            continue
        a = i + len(VIEWER_MARK)
        b = text.find("</script>", a)
        try:
            data = json.loads(text[a:b])
        except ValueError:
            continue
        fin = rules.get("finishes") or {}
        used = {v for v in fin.values() if isinstance(v, str)} | {
            v for d in fin.values() if isinstance(d, dict) for v in d.values() if isinstance(v, str)}
        look = look_json(rules, sorted(used | set(data.get("materials") or {})))
        data["materials"], data["finishes"] = look["materials"], look["finishes"]
        new = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
        p.write_text(text[:a] + new + text[b:], encoding="utf-8")
        done.append(p.name)
    return done
