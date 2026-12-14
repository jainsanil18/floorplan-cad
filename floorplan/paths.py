"""Where the program keeps things."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

EXTENSION_ID = "local.mcpb.floorplan-cad.floorplan-cad"  # how Claude Desktop names the installed extension


def claude_dir() -> Path:
    """Claude Desktop's own settings folder."""
    if os.environ.get("FLOORPLAN_CLAUDE_CONFIG"):
        return Path(os.environ["FLOORPLAN_CLAUDE_CONFIG"]).parent
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "Claude"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Claude"
    return Path.home() / ".config" / "Claude"


def extension_info() -> dict | None:
    """The Floorplan CAD extension installed in Claude Desktop, if any: its version and the folder it saves to."""
    ext = claude_dir() / "Claude Extensions" / EXTENSION_ID
    if not (ext / "manifest.json").exists():
        return None
    info: dict = {"version": None, "folder": None, "enabled": True}
    try:
        info["version"] = json.loads((ext / "manifest.json").read_text(encoding="utf-8")).get("version")
        s = json.loads((claude_dir() / "Claude Extensions Settings" / f"{EXTENSION_ID}.json").read_text(encoding="utf-8"))
        info["folder"] = (s.get("userConfig") or {}).get("output_folder")
        info["enabled"] = s.get("isEnabled", True)
    except (OSError, ValueError):
        pass
    return info


def default_workdir() -> Path:
    """Documents/Floorplans for the packaged app (Claude Desktop starts it in a folder it can't write to),
    ./output when run from a source checkout."""
    if getattr(sys, "frozen", False) or not os.access(Path.cwd(), os.W_OK) or Path.cwd() == Path(Path.cwd().anchor):
        return Path.home() / "Documents" / "Floorplans"
    return Path.cwd() / "output"


def workdir() -> Path:
    """Where plans are saved. Claude's extension sets FLOORPLAN_WORKDIR to the folder chosen when installing it;
    the installed app uses that same folder, so the app shows what Claude made and Claude sees the app's changes."""
    if os.environ.get("FLOORPLAN_WORKDIR"):
        return Path(os.environ["FLOORPLAN_WORKDIR"])
    if getattr(sys, "frozen", False):
        ext = extension_info()
        if ext and ext.get("folder") and Path(ext["folder"]).is_dir():
            return Path(ext["folder"])
    return default_workdir()


def studio_dir() -> Path:
    """The master library, shared by every project: Studio/materials.yaml (the materials), Studio/rules.yaml (the
    "Default" rules file) and Studio/rules/*.yaml (other named rules files), Studio/textures (uploaded images) and
    Studio/settings.json (units, the last project). Shared by the app, Claude's tools and the command line."""
    return Path(os.environ.get("FLOORPLAN_STUDIO") or workdir() / "Studio")


# ---- the open project ------------------------------------------------------------------------------
# A project is a folder in the plans folder with a project.json: its source drawing, its plan and exports, the
# rules file it uses and its own material choices. The app sets the open one with set_project(); Claude's tool
# server for a project's chat gets it as FLOORPLAN_PROJECT.
PROJECT_FILE = "project.json"
_project: Path | None = None


def set_project(folder: Path | None) -> None:
    global _project
    _project = Path(folder) if folder else None


def project_dir() -> Path | None:
    p = os.environ.get("FLOORPLAN_PROJECT")
    p = Path(p) if p else _project
    return p if p is not None and (p / PROJECT_FILE).exists() else None


def project_info(folder: Path | None = None) -> dict:
    folder = folder or project_dir()
    if folder is None:
        return {}
    try:
        d = json.loads((Path(folder) / PROJECT_FILE).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def save_project_info(info: dict, folder: Path | None = None) -> Path:
    folder = Path(folder or project_dir())
    f = folder / PROJECT_FILE
    f.write_text(json.dumps(info, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return f


# ---- rules files -------------------------------------------------------------------------------------
DEFAULT_RULES_NAME = "Default"


def rules_file(name: str | None = None) -> Path:
    """A named rules file in the library: "Default" is Studio/rules.yaml, the others Studio/rules/<name>.yaml."""
    if not name or name == DEFAULT_RULES_NAME:
        return studio_dir() / "rules.yaml"
    return studio_dir() / "rules" / f"{name}.yaml"


def active_rules_name() -> str:
    """The rules file the open project uses (Default without a project, or when its file is gone)."""
    name = project_info().get("rules") if project_dir() else os.environ.get("FLOORPLAN_RULES_NAME")
    name = name or DEFAULT_RULES_NAME
    return name if name == DEFAULT_RULES_NAME or rules_file(name).exists() else DEFAULT_RULES_NAME


def user_rules_file() -> Path:
    return rules_file(active_rules_name())


def materials_file() -> Path:
    return studio_dir() / "materials.yaml"


# ---- settings ----------------------------------------------------------------------------------------
UNITS = ("m", "ft")


def settings() -> dict:
    try:
        d = json.loads((studio_dir() / "settings.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(**changes) -> dict:
    d = {**settings(), **changes}
    f = studio_dir() / "settings.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(d, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return d


def units() -> str:
    """'m' (metres and millimetres) or 'ft' (feet and inches): how sizes are shown and typed, and the DXF's units."""
    u = os.environ.get("FLOORPLAN_UNITS") or settings().get("units")
    return u if u in UNITS else "m"
