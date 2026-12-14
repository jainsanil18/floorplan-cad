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
    """The extension shipped inside this app, if this is the app: a ready .mcpb (the Mac app), or the manifest.json
    of a template (the Windows app), from which prepare() builds the .mcpb out of the app's own folder."""
    if os.environ.get("FLOORPLAN_EXTENSION"):
        p = Path(os.environ["FLOORPLAN_EXTENSION"])
        return p if p.exists() else None
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        return None
    found = sorted(Path(base, "extension").glob("*.mcpb"))
    if found:
        return found[-1]
    t = Path(base, "extension", "manifest.json")
    return t if t.is_file() and _template_program(t).is_file() else None


def _template_program(manifest: Path) -> Path:
    """The command-line program a template's extension runs: it sits beside the app's own .exe, next to _internal."""
    import json

    entry = json.loads(manifest.read_text(encoding="utf-8"))["server"]["entry_point"]
    return manifest.parent.parent.parent / Path(entry).name


# what the extension leaves out of the app's _internal folder: the template itself, and the marker that makes a
# program with no arguments open the app window
_SKIP = ("extension/", "app-mode.txt")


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
    if not src:
        return None
    if src.suffix != ".mcpb":
        from .app import VERSION

        name = f"FloorplanCAD-{VERSION}-win32.mcpb"
    else:
        name = src.name
    return Path(tempfile.gettempdir()) / "FloorplanCAD-install" / name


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
    if src.suffix != ".mcpb":
        return _build_from_template(src, folder, out)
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


def _build_from_template(manifest: Path, folder: str | Path, out: Path) -> Path:
    """The Windows app's extension: the template's manifest (with `folder` as the output folder) and icon, plus the
    command-line program and the app's _internal folder under server/. Stored, not compressed: quick, and Claude
    Desktop unpacks it anyway."""
    import json

    m = json.loads(manifest.read_text(encoding="utf-8"))
    m["user_config"]["output_folder"]["default"] = str(folder)
    entry = m["server"]["entry_point"]  # server/floorplan-cad.exe
    program = _template_program(manifest)
    internal = manifest.parent.parent  # <app>/_internal
    server = entry.rsplit("/", 1)[0]
    tmp = out.with_suffix(".part")
    n = 0
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as z:
        z.writestr("manifest.json", json.dumps(m, indent=2), compress_type=zipfile.ZIP_DEFLATED)
        icon = manifest.parent / "icon.png"
        if icon.is_file():
            z.write(icon, "icon.png")
        z.write(program, entry)
        for f in sorted(internal.rglob("*")):
            rel = f.relative_to(internal).as_posix()
            if f.is_file() and not rel.startswith(_SKIP):
                z.write(f, f"{server}/_internal/{rel}")
                n += 1
    os.replace(tmp, out)
    print(f"[claude_ext] built {out} from the app's files: {n + 1} files, {out.stat().st_size / 1e6:.0f} MB",
          file=sys.stderr, flush=True)
    return out


def claude_launcher() -> Path | None:
    """Claude Desktop's program on Windows, which takes an extension file on its command line and shows its install
    box (also when Claude is already running: the running copy gets the file). The Microsoft Store version registers
    no handler for .mcpb files, only this launcher alias; the older installer puts Claude under AnthropicClaude."""
    if sys.platform != "win32":
        return None
    local = os.environ.get("LOCALAPPDATA", "")
    for p in (Path(local, "Microsoft", "WindowsApps", "claude-desktop.exe"), Path(local, "AnthropicClaude", "claude.exe")):
        if local and p.exists():
            return p
    return None


def _open_with_claude(f: Path) -> bool:
    """Hand `f` to Claude Desktop on Windows. True when something took it."""
    exe = claude_launcher()
    if exe is not None:
        try:
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen([str(exe), str(f)], creationflags=flags, close_fds=True,  # noqa: S603
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            print(f"[claude_ext] handed {f.name} to {exe}", file=sys.stderr, flush=True)
            return True
        except OSError as e:
            print(f"[claude_ext] could not start {exe}: {e}", file=sys.stderr, flush=True)
    if has_handler(".mcpb"):
        try:
            os.startfile(str(f))  # noqa: S606  (.mcpb files open with Claude Desktop)
            print(f"[claude_ext] opened {f.name} with its file handler", file=sys.stderr, flush=True)
            return True
        except OSError as e:
            print(f"[claude_ext] the .mcpb handler failed: {e}", file=sys.stderr, flush=True)
    print("[claude_ext] no Claude Desktop launcher or .mcpb handler found", file=sys.stderr, flush=True)
    return False


BY_HAND = "In Claude Desktop open Settings, then Extensions, and drag this file onto that page (or use the Extensions menu, Install Extension, and pick it)"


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
        opened = _open_with_claude(f)
    else:
        subprocess.Popen(["xdg-open", str(f)])  # noqa: S603, S607
    if not opened:
        message = (f"Couldn't find Claude Desktop on this PC, so {verb} the extension by hand. {BY_HAND}. "
                   "No Claude Desktop yet? Get it from https://claude.ai/download, open it once, then press this again.")
    else:
        message = (f"Claude Desktop is showing the box to {verb} Floorplan CAD. Click {verb.capitalize()}"
                   f"{'' if st['installed'] else f'; the plans folder is already set to {folder}'}.")
    return {"message": message, "file": str(f), "opened": opened}
