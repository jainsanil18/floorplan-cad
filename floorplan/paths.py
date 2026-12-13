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
    """The user's own settings: Studio/rules.yaml (their changes to the rules, materials and finishes)
    and Studio/textures (uploaded images). Shared by the Studio page, Claude's tools and the command line."""
    return Path(os.environ.get("FLOORPLAN_STUDIO") or workdir() / "Studio")


def user_rules_file() -> Path:
    return studio_dir() / "rules.yaml"
