"""Load the rules: the bundled defaults, then the user's own changes (Studio/rules.yaml, which the Studio page
and Claude's set_rule edit), then any rules file named for one plan. Each layer only holds the keys it changes."""

from __future__ import annotations

import copy
import os
from pathlib import Path

import yaml

from .paths import user_rules_file

DEFAULT_RULES = Path(__file__).parent / "rules" / "default.yaml"
# where new keys may be added (anywhere else a key must already exist in the defaults)
OPEN_SECTIONS = ("room_types", "materials", "finishes.floors")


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


def defaults() -> dict:
    return _read(DEFAULT_RULES)


def user_overrides() -> dict:
    f = user_rules_file()
    return _read(f) if f.exists() else {}


def load_rules(path: str | Path | None = None, user: bool = True) -> dict:
    rules = defaults()
    if user:
        rules = _merge(rules, user_overrides())
    path = path or os.environ.get("FLOORPLAN_RULES")
    if path:
        rules = _merge(rules, _read(Path(path)))
    return rules


def save_user_overrides(over: dict) -> Path:
    f = user_rules_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    head = ("# Your changes to the Floorplan CAD rules, merged over the built-in defaults.\n"
            "# The Studio page and Claude edit this file; you can edit it by hand too.\n")
    f.write_text(head + yaml.safe_dump(over, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return f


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


def set_rule(key: str, value) -> dict:
    """Change one rule in the user's rules file. Returns {key, old, new, file}."""
    parts = _keys(key)
    key = ".".join(parts)
    try:
        old = get_rule(load_rules(), key)
    except KeyError:
        if not any(".".join(parts[:i]) in OPEN_SECTIONS for i in range(1, len(parts))):
            raise KeyError(f"no rule {key!r}. New entries can only be added under: {', '.join(OPEN_SECTIONS)}") from None
        old = None
    _same_kind(old, value, key)
    over = user_overrides()
    node = over
    for p in parts[:-1]:
        if not isinstance(node.get(p), dict):
            node[p] = {}
        node = node[p]
    node[parts[-1]] = copy.deepcopy(value)
    f = save_user_overrides(over)
    return {"key": key, "old": old, "new": value, "file": str(f)}


def reset_rule(key: str) -> dict:
    """Undo the user's change to a rule (or a whole section): back to the built-in default."""
    parts = _keys(key)
    over = user_overrides()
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
    save_user_overrides(over)
    return {"key": ".".join(parts), "reset": True}
