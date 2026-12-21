"""The one program: FloorplanCAD.exe (or `floorplan-cad`, or `python -m floorplan`).

  FloorplanCAD                     double-clicked: a small menu (add to Claude Desktop, open a plan in 3D)
  FloorplanCAD mcp                 the MCP server Claude Desktop / Claude Code launches (stdio)
  FloorplanCAD install-claude      add it to Claude Desktop's config (--remove takes it out again)
  FloorplanCAD studio [plan.json]  the Studio in your browser: rules, materials and textures, live 3D
  FloorplanCAD import plan.dxf     and every other command-line tool: validate, export, export3d, rules
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

VERSION = "0.3.7"
SERVER_KEY = "floorplan-cad"


def in_app_bundle() -> bool:
    """Running as the desktop app (FloorplanCAD.app on macOS, Floorplan CAD.exe on Windows), not as the
    command-line program. The app build carries a marker file."""
    if not getattr(sys, "frozen", False):
        return False
    return ".app/Contents/MacOS/" in sys.executable or Path(getattr(sys, "_MEIPASS", ""), "app-mode.txt").exists()


def _launch_command() -> list[str]:
    """How Claude should start this program."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "mcp"]
    return [sys.executable, "-m", "floorplan", "mcp"]


def claude_config_path() -> Path:
    from .paths import claude_dir

    if os.environ.get("FLOORPLAN_CLAUDE_CONFIG"):
        return Path(os.environ["FLOORPLAN_CLAUDE_CONFIG"])
    return claude_dir() / "claude_desktop_config.json"


def install_claude(remove: bool = False, workdir: str | None = None) -> str:
    """Add (or remove) this program in Claude Desktop's MCP servers. Keeps a .bak of the old config."""
    from .session import default_workdir

    cfg_path = claude_config_path()
    cfg = {}
    if cfg_path.exists():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8") or "{}")
        except json.JSONDecodeError as e:
            raise RuntimeError(f"{cfg_path} is not valid JSON ({e}); fix it by hand or move it aside, then try again") from e
        shutil.copy2(cfg_path, cfg_path.with_suffix(".json.bak"))
    servers = cfg.setdefault("mcpServers", {})
    if remove:
        if servers.pop(SERVER_KEY, None) is None:
            return f"Floorplan CAD was not in {cfg_path}; nothing changed."
        msg = f"Removed Floorplan CAD from {cfg_path}."
    else:
        cmd = _launch_command()
        folder = Path(workdir) if workdir else default_workdir() if getattr(sys, "frozen", False) else Path.home() / "Documents" / "Floorplans"
        folder.mkdir(parents=True, exist_ok=True)
        servers[SERVER_KEY] = {"command": cmd[0], "args": cmd[1:], "env": {"FLOORPLAN_WORKDIR": str(folder)}}
        msg = (f"Added Floorplan CAD to {cfg_path}.\nPlans and drawings will be saved in {folder}.\n"
               "Quit Claude Desktop completely and open it again; the floor plan tools then appear under the tools menu.")
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return msg


def claude_code_command() -> str:
    cmd = _launch_command()
    quoted = " ".join(f'"{c}"' if " " in c else c for c in cmd)
    return f"claude mcp add {SERVER_KEY} -- {quoted}"


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return "q"


def open_in_3d(path: str) -> str:
    import webbrowser

    from .model import Plan
    from .rules import load_rules
    from .session import default_workdir
    from .viewer import export_html

    p = Path(path.strip().strip('"').strip("'"))
    if not p.exists():
        raise ValueError(f"no file at {p}")
    if p.suffix.lower() in (".html", ".htm"):  # a viewer we wrote earlier: just open it
        if not os.environ.get("FLOORPLAN_NO_BROWSER"):
            webbrowser.open(p.resolve().as_uri())
        return f"Opened {p}"
    if p.suffix.lower() not in (".dxf", ".json"):
        raise ValueError(f"{p.name}: open a plan (.json), an AutoCAD drawing (.dxf) or a 3D viewer (.html)")
    rules = load_rules()
    if p.suffix.lower() == ".dxf":
        from .importer import import_dxf

        plan, report = import_dxf(p, rules)
        print(f"Read {len(plan.rooms)} rooms from {p.name} ({report['units']}; {report['wall_lines']}).")
        for s in report["skipped"]:
            print(f"  skipped {s['what']} on layer {s['layer']}: {s['reason']}")
    else:
        plan = Plan.load(p)
    out_dir = Path(os.environ.get("FLOORPLAN_WORKDIR") or default_workdir())
    out_dir.mkdir(parents=True, exist_ok=True)
    html = export_html(plan, rules, out_dir / f"{p.stem}-3d.html")
    if not os.environ.get("FLOORPLAN_NO_BROWSER"):
        webbrowser.open(html.resolve().as_uri())
    return f"3D viewer written to {html}"


def menu() -> int:
    print(f"\n  Floorplan CAD {VERSION}  ·  floor plans, DXF/DWG and 3D, driven by Claude\n")
    try:  # opening the program opens the app: your files, rules and materials, in the browser
        from .studio import start

        print(f"  The app is open in your browser at {start()}\n  It runs while this window is open.\n")
    except OSError as e:
        print(f"  Could not open the app: {e}\n")
    while True:
        print("  1  Add to Claude Desktop")
        print("  2  Open the app again: your files, rules and materials")
        print("  3  Open a plan (.json) or AutoCAD drawing (.dxf) in the 3D viewer")
        print("  4  Use it with Claude Code or the command line")
        print("  5  Remove from Claude Desktop")
        print("  q  Quit\n")
        c = _ask("  Choose: ").lower()
        try:
            if c == "1":
                print("\n" + install_claude() + "\n")
            elif c == "2":
                from .studio import start

                print(f"\n  The app is open in your browser at {start()}\n  It runs while this window is open.\n")
            elif c == "3":
                f = _ask("  Drag the file here (or type its path) and press Enter: ")
                if f and f.lower() != "q":
                    print("\n  " + open_in_3d(f) + "\n")
            elif c == "4":
                exe = Path(sys.executable).name if getattr(sys, "frozen", False) else "floorplan-cad"
                print(f"\n  Claude Code:\n    {claude_code_command()}\n")
                print(f"  Command line:\n    {exe} import plan.dxf --view\n    {exe} export3d plan.json --html plan.html --ifc plan.ifc"
                      f"\n    {exe} export plan.json -o plan.dxf\n    {exe} --help\n")
            elif c == "5":
                print("\n" + install_claude(remove=True) + "\n")
            elif c in ("q", "quit", "exit", ""):
                return 0
        except (OSError, ValueError, KeyError, RuntimeError) as e:
            print(f"\n  Could not do that: {e}\n")


def main(argv: list[str] | None = None) -> int:
    import matplotlib

    matplotlib.use("Agg")  # no GUI toolkit: every picture is written to a file
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and stream is not None:
            try:
                stream.reconfigure(encoding="utf-8")
            except (ValueError, OSError):
                pass
    args = [a for a in (sys.argv[1:] if argv is None else argv) if not a.startswith("-psn_")]  # old macOS Finder adds -psn_

    if not args and in_app_bundle():  # FloorplanCAD.app opened from Finder or the Dock: the app window
        from .desktop import run

        return run()
    if not args:
        if sys.stdin is not None and sys.stdin.isatty():
            return menu()
        args = ["mcp"]  # started by an MCP client with no arguments
    cmd = args[0].lower()
    try:
        return _run(cmd, args)
    except (ValueError, KeyError, RuntimeError, OSError) as e:
        print(f"error: {e.args[0] if e.args else e}", file=sys.stderr)
        return 1


def _run(cmd: str, args: list[str]) -> int:
    if cmd in ("mcp", "serve", "server"):
        from .server import main as serve

        os.environ["FLOORPLAN_UNDER_MCP"] = "1"  # the app shows that Claude is using this copy
        if sys.platform == "win32" and os.environ.get("FLOORPLAN_ASYNCIO") == "selector":
            # Under Wine on Apple Silicon (Rosetta), the default Windows event loop's overlapped I/O crashes the
            # emulator; the selector loop does not use it. Real Windows never needs this.
            import asyncio

            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        serve()
        return 0
    if cmd == "install-claude":
        workdir = args[args.index("--folder") + 1] if "--folder" in args else None
        print(install_claude(remove="--remove" in args, workdir=workdir))
        print(f"\nFor Claude Code instead:\n  {claude_code_command()}")
        return 0
    if cmd in ("--version", "version"):
        print(f"Floorplan CAD {VERSION}")
        return 0
    if cmd == "open":
        print(open_in_3d(args[1]))
        return 0
    if cmd == "studio":
        from .studio import serve_forever

        serve_forever(args[1] if len(args) > 1 else None, open_browser="--no-browser" not in args)
        return 0
    from .cli import main as cli

    if cmd in ("-h", "--help", "help"):
        print(__doc__)
        return cli_help(cli)
    return cli(args)


def cli_help(cli) -> int:
    try:
        cli(["--help"])
    except SystemExit:
        pass
    print("\nAlso: mcp (run the MCP server), studio [PLAN] (rules, materials, live 3D), install-claude [--remove] [--folder DIR],"
          " open FILE (3D viewer), version")
    return 0


if __name__ == "__main__":
    sys.exit(main())
