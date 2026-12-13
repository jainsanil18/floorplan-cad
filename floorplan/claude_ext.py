"""Installing the Claude Desktop extension from the app. The Mac app carries the extension (.mcpb) inside it;
installing hands it to Claude Desktop, which shows its own install box with the plans folder already filled in
(the app's folder), so Claude and the app always share one folder. Updating the app and pressing the button again
updates the extension."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from .paths import extension_info


def bundled() -> Path | None:
    """The extension file shipped inside this app, if this is the app."""
    if os.environ.get("FLOORPLAN_EXTENSION"):
        p = Path(os.environ["FLOORPLAN_EXTENSION"])
        return p if p.exists() else None
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        return None
    found = sorted(Path(base, "extension").glob("*.mcpb"))
    return found[-1] if found else None


def status() -> dict:
    from .app import VERSION

    info = extension_info()
    can = bundled() is not None
    return {
        "installed": info is not None,
        "version": info and info.get("version"),
        "folder": info and info.get("folder"),
        "enabled": bool(info and info.get("enabled")),
        "app_version": VERSION,
        "can_install": can,
        "needs_update": bool(info and can and info.get("version") != VERSION),
    }


def prepared_path() -> Path | None:
    """Where prepare() writes the copy that is handed to Claude Desktop (None when this copy carries no extension)."""
    src = bundled()
    return Path(tempfile.gettempdir()) / "FloorplanCAD-install" / src.name if src else None


def has_handler(ext: str = ".mcpb") -> bool:
    """Whether Windows knows an app that opens `ext` files. Claude Desktop does not always register .mcpb; without a
    handler, opening the file only brings up Windows' 'How do you want to open this file?' box."""
    if sys.platform != "win32":
        return True
    import ctypes

    ASSOCF_INIT_IGNOREUNKNOWN, ASSOCSTR_EXECUTABLE = 0x400, 2
    size = ctypes.c_ulong(0)
    hr = ctypes.windll.shlwapi.AssocQueryStringW(ASSOCF_INIT_IGNOREUNKNOWN, ASSOCSTR_EXECUTABLE, ext, "open", None,
                                                 ctypes.byref(size))
    return hr in (0, 1) and size.value > 1  # S_OK / S_FALSE with a path: something opens it


def prepare(folder: str | Path) -> Path:
    """A copy of the bundled extension whose 'Output folder' starts as `folder`."""
    import json

    src = bundled()
    if src is None:
        raise RuntimeError("this copy of the program does not carry the Claude extension; install the .mcpb file instead")
    out = prepared_path()
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(out, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "manifest.json":
                m = json.loads(data)
                m["user_config"]["output_folder"]["default"] = str(folder)
                zout.writestr(item, json.dumps(m, indent=2), compress_type=zipfile.ZIP_DEFLATED)
            else:  # the program itself is already compressed: store it as it is, which is quick
                zout.writestr(item, data, compress_type=zipfile.ZIP_STORED)
    return out


BY_HAND = "In Claude Desktop open Settings, then Extensions, then Advanced settings, click Install Extension and pick this file"


def install(folder: str | Path) -> dict:
    """Open Claude Desktop's install box for the extension, saving plans in `folder`.

    Returns {"message", "file", "opened"}: `file` is the prepared .mcpb, which the app shows with Copy path and
    Show in folder, so it can be installed by hand when Claude Desktop does not open it (opened is False)."""
    Path(folder).mkdir(parents=True, exist_ok=True)
    f = prepare(folder)
    st = status()
    verb = "update" if st["installed"] else "install"
    opened = True
    if sys.platform == "darwin":
        r = subprocess.run(["open", "-a", "Claude", str(f)], capture_output=True, text=True)  # noqa: S603, S607
        if r.returncode != 0:
            raise RuntimeError("Claude Desktop isn't installed on this Mac. Get it from https://claude.ai/download, "
                               "open it once, then try again.")
    elif sys.platform == "win32":
        opened = has_handler(".mcpb")
        if opened:
            try:
                os.startfile(str(f))  # noqa: S606  (.mcpb files open with Claude Desktop)
            except OSError:
                opened = False
    else:
        subprocess.Popen(["xdg-open", str(f)])  # noqa: S603, S607
    if not opened:
        message = (f"Windows doesn't know which app opens Claude extensions (.mcpb), so {verb} it by hand. {BY_HAND}. "
                   "No Claude Desktop yet? Get it from https://claude.ai/download.")
    else:
        message = (f"Claude Desktop is showing the box to {verb} Floorplan CAD. Click {verb.capitalize()}"
                   f"{'' if st['installed'] else f'; the plans folder is already set to {folder}'}.")
    return {"message": message, "file": str(f), "opened": opened}
