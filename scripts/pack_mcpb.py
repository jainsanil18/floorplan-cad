"""Make FloorplanCAD-<version>-<platform>.mcpb: a Claude Desktop extension (MCP Bundle).

A .mcpb is a zip with manifest.json at the root; Claude Desktop installs it with a double-click
(or Settings > Extensions > Install Extension). This one carries the self-contained PyInstaller
program, so the user needs no Python.

    python scripts/pack_mcpb.py dist/FloorplanCAD.exe     (Windows)
    python scripts/pack_mcpb.py dist/FloorplanCAD         (macOS)
    python scripts/pack_mcpb.py --template <app>/_internal/extension   (the Windows app: manifest and icon only)
"""

from __future__ import annotations

import asyncio
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def tools() -> list[dict]:
    from floorplan.server import mcp

    listed = asyncio.run(mcp.list_tools())
    return [{"name": t.name, "description": _first_sentence(t.description or "")} for t in listed]


def _first_sentence(text: str) -> str:
    """The description's first sentence, on one line: Claude Desktop lists it beside the tool's name.
    (Claude itself gets the whole description from the running server.)"""
    flat = " ".join(text.split())
    end = flat.find(". ")
    return flat if end < 0 else flat[: end + 1]


def prompts() -> list[dict]:
    """The ready-made prompts, as the manifest lists them: their text with ${arguments.x} where the user's answers go."""
    from floorplan.server import mcp

    out = []
    for p in asyncio.run(mcp.list_prompts()):
        args = [a.name for a in (p.arguments or [])]
        msg = asyncio.run(mcp.get_prompt(p.name, {a: "${arguments." + a + "}" for a in args}))
        out.append({"name": p.name, "description": p.description or p.title or "", "arguments": args,
                    "text": msg.messages[0].content.text})
    return out


def manifest(version: str, platform: str) -> dict:
    exe = "server/FloorplanCAD" + (".exe" if platform == "win32" else "")
    return {
        "manifest_version": "0.3",
        "name": "floorplan-cad",
        "display_name": "Floorplan CAD",
        "version": version,
        "description": "Draw rule-checked floor plans, export AutoCAD DXF/DWG, and turn 2D plans into 3D models (viewer, GLB, IFC).",
        "long_description": (
            "Claude builds floor plans room by room, checks them against your rules (room sizes, light, door widths, "
            "stairs), and exports AutoCAD-compatible DXF (DWG with the ODA File Converter). Import an existing DXF "
            "plan, or share a plan image, and get a 3D model: an interactive viewer that opens in your browser, glTF "
            "for Blender, and IFC for Revit and ArchiCAD. Multi-storey buildings with U, L and straight stairs."),
        "author": {"name": "Floorplan CAD"},
        "icon": "icon.png",
        "server": {
            "type": "binary",
            "entry_point": exe,
            "mcp_config": {
                "command": "${__dirname}/" + exe,
                "args": ["mcp"],
                "env": {"FLOORPLAN_WORKDIR": "${user_config.output_folder}"},
            },
        },
        "tools": tools(),
        "prompts": prompts(),
        "compatibility": {"platforms": [platform]},
        "user_config": {
            "output_folder": {
                "type": "directory",
                "title": "Output folder",
                "description": "Where plans, drawings and 3D models are saved.",
                "required": True,
                "default": "${DOCUMENTS}",
            }
        },
        "keywords": ["floor plan", "cad", "dxf", "autocad", "3d", "ifc", "architecture"],
        "license": "Apache-2.0",
    }


def write_template(folder: Path, exe_name: str = "floorplan-cad.exe") -> Path:
    """For the Windows app: only manifest.json and icon.png, in `folder` (the app's _internal/extension). The app
    builds the .mcpb from them and its own files when the user installs it (floorplan.claude_ext.prepare), so the
    installer does not carry a second copy of the whole program."""
    from floorplan.app import VERSION

    m = manifest(VERSION, "win32")
    exe = "server/" + exe_name
    m["server"]["entry_point"] = exe
    m["server"]["mcp_config"]["command"] = "${__dirname}/" + exe
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "manifest.json").write_text(json.dumps(m, indent=2), encoding="utf-8")
    (folder / "icon.png").write_bytes((ROOT / "packaging" / "mcpb" / "icon.png").read_bytes())
    print(f"wrote the extension template in {folder} ({len(m['tools'])} tools)")
    return folder / "manifest.json"


def main() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == "--template":  # pack_mcpb.py --template <app>/_internal/extension
        write_template(Path(sys.argv[2]))
        return 0
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    binary = Path(sys.argv[1])
    platform = "win32" if binary.suffix.lower() == ".exe" else sys.platform
    from floorplan.app import VERSION

    m = manifest(VERSION, platform)
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else binary.parent / f"FloorplanCAD-{VERSION}-{platform}.mcpb"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        z.writestr("manifest.json", json.dumps(m, indent=2))
        z.write(ROOT / "packaging" / "mcpb" / "icon.png", "icon.png")
        info = zipfile.ZipInfo.from_file(binary, m["server"]["entry_point"])
        info.external_attr = 0o100755 << 16  # keep it executable on macOS
        info.compress_type = zipfile.ZIP_DEFLATED
        with open(binary, "rb") as f:
            z.writestr(info, f.read(), compresslevel=9)
    print(f"wrote {out} ({out.stat().st_size / 1e6:.0f} MB, {len(m['tools'])} tools)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
