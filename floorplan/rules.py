"""Load the rules, layer by layer; each layer only holds the keys it changes:

1. the bundled defaults (rules/default.yaml);
2. the materials library (Studio/materials.yaml), shared by every project;
3. a rules file from the library: "Default" (Studio/rules.yaml) or a named one (Studio/rules/<name>.yaml), the one
   the open project picked;
4. the open project's own material choices (`finishes` in its project.json);
5. any rules file named for one run (FLOORPLAN_RULES, or a path given to load_rules).

set_rule and reset_rule write each change to the layer it belongs to: a material to the library, a finish to the
open project (or the rules file when no project is open), anything else to the rules file.
"""

from __future__ import annotations

import copy
import os
import re
import shutil
from pathlib import Path

import yaml

from .paths import (
    DEFAULT_RULES_NAME, active_rules_name, materials_file, project_dir, project_info, rules_file, save_project_info,
    studio_dir, units, user_rules_file,
)

DEFAULT_RULES = Path(__file__).parent / "rules" / "default.yaml"
# where new keys may be added (anywhere else a key must already exist in the defaults)
OPEN_SECTIONS = ("room_types", "materials", "finishes.floors")
RULES_HEAD = ("# Changes to the Floorplan CAD rules, merged over the built-in defaults.\n"
              "# The app and Claude edit this file; you can edit it by hand too.\n")
MATERIALS_HEAD = ("# Your materials library, shared by every project. The app and Claude add to it;\n"
                  "# you can edit it by hand too.\n")


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _read(path: Path) -> dict:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8-sig")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: a rules file must be a mapping of sections")
    return data


def _read_opt(path: Path) -> dict:
    return _read(path) if Path(path).exists() else {}


def _write(path: Path, data: dict, head: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(head + yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return path


def defaults() -> dict:
    return _read(DEFAULT_RULES)


# ---- the materials library -------------------------------------------------------------------------
_migrated: set[str] = set()


def migrate_materials() -> None:
    """Before 0.4 the user's materials lived in Studio/rules.yaml. Move them to the library file once
    (rules.yaml is kept as rules.yaml.bak first)."""
    key = str(studio_dir())
    if key in _migrated:
        return
    mf, rf = materials_file(), rules_file(DEFAULT_RULES_NAME)
    if not mf.exists() and rf.exists():
        try:
            over = _read(rf)
        except (OSError, ValueError):
            over = {}
        mats = over.pop("materials", None)
        if mats:
            shutil.copy2(rf, rf.with_suffix(".yaml.bak"))
            _write(mf, {"materials": mats}, MATERIALS_HEAD)
            _write(rf, over, RULES_HEAD)
    _migrated.add(key)


def materials_overrides() -> dict:
    migrate_materials()
    return _read_opt(materials_file())


# ---- rules files ---------------------------------------------------------------------------------
def rules_names() -> list[str]:
    folder = studio_dir() / "rules"
    others = sorted((p.stem for p in folder.glob("*.yaml")), key=str.lower) if folder.is_dir() else []
    return [DEFAULT_RULES_NAME, *[n for n in others if n != DEFAULT_RULES_NAME]]


def check_rules_name(name: str) -> str:
    name = " ".join(str(name or "").split())
    if not re.fullmatch(r"[\w][\w .,'()&+-]{0,39}", name):
        raise ValueError("give the rules file a name of up to 40 letters, numbers, spaces or - _")
    if name.lower() in (n.lower() for n in rules_names()):
        raise ValueError(f"there is a rules file called {name!r} already")
    return name


def rules_overrides(name: str | None = None) -> dict:
    """What one rules file changes (the active one by default)."""
    migrate_materials()
    return _read_opt(rules_file(name or active_rules_name()))


def new_rules_file(name: str, copy_from: str | None = None) -> str:
    name = check_rules_name(name)
    src = rules_file(copy_from) if copy_from else None
    data = _read_opt(src) if src else {}
    data.pop("materials", None)
    _write(rules_file(name), data, RULES_HEAD)
    return name


def rename_rules_file(old: str, new: str) -> str:
    if old == DEFAULT_RULES_NAME:
        raise ValueError("the Default rules file keeps its name")
    if not rules_file(old).exists():
        raise KeyError(f"no rules file {old!r}")
    new = check_rules_name(new)
    rules_file(old).rename(rules_file(new))
    _projects_follow(old, new)
    return new


def delete_rules_file(name: str) -> None:
    if name == DEFAULT_RULES_NAME:
        raise ValueError("the Default rules file can't be deleted")
    f = rules_file(name)
    if not f.exists():
        raise KeyError(f"no rules file {name!r}")
    f.unlink()
    _projects_follow(name, None)


def _projects_follow(old: str, new: str | None) -> None:
    """Projects that used a renamed rules file use it under its new name; after a delete they use Default."""
    from .projects import rules_renamed  # projects imports this module

    rules_renamed(old, new)


def user_overrides(rules_name: str | None = None) -> dict:
    """Everything the user changed, in the layers that apply: the materials library, the rules file and (for the
    open project) its own finishes."""
    over = _merge(materials_overrides(), rules_overrides(rules_name))
    if rules_name is None and project_dir() is not None:
        fin = project_info().get("finishes")
        if fin:
            over = _merge(over, {"finishes": fin})
    return over


def load_rules(path: str | Path | None = None, user: bool = True, rules_name: str | None = None) -> dict:
    """The rules to work with. rules_name picks a rules file from the library instead of the open project's
    (and then leaves the project's own finishes out)."""
    rules = defaults()
    if user:
        rules = _merge(rules, user_overrides(rules_name))
    path = path or os.environ.get("FLOORPLAN_RULES")
    if path:
        rules = _merge(rules, _read(Path(path)))
    rules["units"] = units()
    return rules


def stamp() -> tuple:
    """Changes when any layer of the rules changes (to know when to load them again)."""
    files = [materials_file(), user_rules_file()]
    if project_dir() is not None:
        files.append(project_dir() / "project.json")
    return tuple((str(f), f.stat().st_mtime_ns if f.exists() else 0) for f in files)


def save_user_overrides(over: dict, rules_name: str | None = None) -> Path:
    """Replace what a rules file changes (materials in it go to the library)."""
    over = dict(over)
    mats = over.pop("materials", None)
    if mats:
        lib = materials_overrides()
        lib["materials"] = {**(lib.get("materials") or {}), **mats}
        _write(materials_file(), lib, MATERIALS_HEAD)
    return _write(rules_file(rules_name or active_rules_name()), over, RULES_HEAD)


# ---- one rule at a time ------------------------------------------------------------------------------
def _keys(key: str) -> list[str]:
    parts = [p for p in str(key).strip().split(".") if p]
    if not parts:
        raise ValueError("give a rule key such as 'walls.exterior_mm' or 'room_types.bedroom.min_area_m2'")
    return parts


def get_rule(rules: dict, key: str):
    node = rules
    for p in _keys(key):
        if not isinstance(node, dict) or p not in node:
            raise KeyError(f"no rule {key!r}")
        node = node[p]
    return node


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _same_kind(old, new, key: str) -> None:
    if old is None or new is None:
        return
    if _num(old) and not _num(new):
        raise ValueError(f"{key} is a number; got {new!r}")
    if isinstance(old, bool) and not isinstance(new, bool):
        raise ValueError(f"{key} is true or false; got {new!r}")
    if isinstance(old, str) and not isinstance(new, str):
        raise ValueError(f"{key} is text; got {new!r}")
    if isinstance(old, list) and not isinstance(new, list):
        raise ValueError(f"{key} is a list; got {new!r}")
    if isinstance(old, dict) and not isinstance(new, dict):
        raise ValueError(f"{key} is a group of settings; set its keys one by one, e.g. {key}.<name>")
    if _num(old) and new < 0:
        raise ValueError(f"{key} cannot be negative")


def _layer(parts: list[str], rules_name: str | None):
    """(what the layer holds now, how to save it, where) for a key."""
    migrate_materials()
    if parts[0] == "materials":
        f = materials_file()
        return _read_opt(f), lambda d: _write(f, d, MATERIALS_HEAD), f
    if parts[0] == "finishes" and rules_name is None and project_dir() is not None:
        def save(d: dict) -> Path:
            info = project_info()
            info["finishes"] = d.get("finishes") or {}
            return save_project_info(info)

        return {"finishes": copy.deepcopy(project_info().get("finishes") or {})}, save, project_dir() / "project.json"
    f = rules_file(rules_name or active_rules_name())
    return _read_opt(f), lambda d: _write(f, d, RULES_HEAD), f


def set_rule(key: str, value, rules_name: str | None = None) -> dict:
    """Change one rule. Returns {key, old, new, file}. rules_name: in that rules file, not the open project's."""
    if str(key).strip() == "units":
        raise ValueError("units is a setting of the app, not a rule: switch m / ft at the top of the app")
    parts = _keys(key)
    key = ".".join(parts)
    try:
        old = get_rule(load_rules(rules_name=rules_name), key)
    except KeyError:
        if not any(".".join(parts[:i]) in OPEN_SECTIONS for i in range(1, len(parts))):
            raise KeyError(f"no rule {key!r}. New entries can only be added under: {', '.join(OPEN_SECTIONS)}") from None
        old = None
    _same_kind(old, value, key)
    over, save, _ = _layer(parts, rules_name)
    node = over
    for p in parts[:-1]:
        if not isinstance(node.get(p), dict):
            node[p] = {}
        node = node[p]
    node[parts[-1]] = copy.deepcopy(value)
    f = save(over)
    return {"key": key, "old": old, "new": value, "file": str(f)}


def reset_rule(key: str, rules_name: str | None = None) -> dict:
    """Undo a change to a rule (or a whole section): back to what the layer below says."""
    parts = _keys(key)
    over, save, _ = _layer(parts, rules_name)
    chain, node = [], over
    for p in parts[:-1]:
        if not isinstance(node.get(p), dict):
            return {"key": ".".join(parts), "reset": False, "reason": "not changed"}
        chain.append((node, p))
        node = node[p]
    if parts[-1] not in node:
        return {"key": ".".join(parts), "reset": False, "reason": "not changed"}
    del node[parts[-1]]
    for parent, p in reversed(chain):  # drop sections left empty
        if parent[p] == {}:
            del parent[p]
    save(over)
    return {"key": ".".join(parts), "reset": True}
