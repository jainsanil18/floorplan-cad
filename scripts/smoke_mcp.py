"""Start the built program as an MCP server (like Claude Desktop does) and drive a 2D -> 3D round trip.
    FLOORPLAN_EXE=dist/FloorplanCAD python scripts/smoke_mcp.py
(scripts/test_windows_docker.sh runs it against the Windows .exe under Wine.)"""

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def main() -> int:
    exe = os.environ.get("FLOORPLAN_EXE", "dist/FloorplanCAD")
    work = os.environ.get("FLOORPLAN_SMOKE_WORKDIR") or tempfile.mkdtemp()
    Path(work).mkdir(parents=True, exist_ok=True)
    # FLOORPLAN_EXE_PREFIX runs the program through something else, e.g. "docker run -i ... wine" for the .exe
    prefix = os.environ.get("FLOORPLAN_EXE_PREFIX", "").split()
    cmd, args = (prefix[0], prefix[1:] + [str(Path(exe).resolve()), "mcp"]) if prefix else (str(Path(exe).resolve()), ["mcp"])
    params = StdioServerParameters(command=cmd, args=args,
                                   env={**os.environ, "FLOORPLAN_WORKDIR": work, "FLOORPLAN_NO_BROWSER": "1"})
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        init = await s.initialize()
        names = [t.name for t in (await s.list_tools()).tools]
        print(f"server {init.server_info.name}: {len(names)} tools")
        for tool, args in [("import_dxf", {"path": str(ROOT / "examples" / "two-storey-house.dxf")}),
                           ("add_stair", {"room": "Stair", "direction": "N"}),
                           ("add_furniture", {"room": "Bed 1", "kind": "bed", "against": "N"}),
                           ("add_furniture", {"room": "Living", "kind": "sofa", "against": "S"}),
                           ("update_furniture", {"furniture_id": "F2", "facing": "E", "against": "W"}),
                           ("export_3d", {"format": "ifc", "force": True}),
                           ("open_3d", {}),
                           ("preview_3d", {"cut_height_mm": 1400, "storey": 1}),
                           ("list_files", {}),
                           ("view_file", {"path": "two-storey-house.json"}),
                           ("view_file", {"path": "two-storey-house.ifc"}),
                           ("set_finish", {"part": "floors", "material": "oak_planks"}),
                           ("add_material", {"name": "Smoke slate", "pattern": "tiles", "colors": ["#5f6b73", "#2f363b"],
                                             "size_mm": 800, "use_for": "floors", "room_type": "bathroom"}),
                           ("set_rule", {"key": "walls.exterior_mm", "value": 250}),
                           ("list_materials", {}),
                           ("open_studio", {})]:
            res = await s.call_tool(tool, args)
            text = next((c.text for c in res.content if getattr(c, "type", "") == "text"), "")
            images = sum(getattr(c, "type", "") == "image" for c in res.content)
            if res.is_error:
                print(f"FAIL {tool}: {text}")
                return 1
            summary = json.loads(text) if text.startswith("{") else text
            if isinstance(summary, dict):
                summary = {k: summary[k] for k in list(summary)[:4]}
            print(f"ok   {tool}: {summary}{f' (+{images} image)' if images else ''}")
            if tool == "open_studio":  # the Studio runs inside the MCP server process: check it answers
                import urllib.request
                url = json.loads(text)["studio"]
                try:
                    req = urllib.request.Request(url + "api/state", headers={"Host": url.split("/")[2]})
                    st = json.load(urllib.request.urlopen(req, timeout=60))
                    print(f"ok   studio answers: {len(st['materials'])} materials, walls {st['rules']['walls']['exterior_mm']} mm,"
                          f" bathroom floors {st['finishes']['floors'].get('bathroom')}")
                    host = {"Host": url.split("/")[2]}
                    fl = json.load(urllib.request.urlopen(urllib.request.Request(url + "api/files", headers=host), timeout=60))
                    page = urllib.request.urlopen(urllib.request.Request(url + "file?path=two-storey-house.json", headers=host), timeout=60).read()
                    assert b"/api/file?path=" in page, "the file page is missing from the build"
                    print(f"ok   app files: {sum(len(g['files']) for g in fl['groups'])} files in {len(fl['groups'])} groups, file page served")
                except OSError as e:
                    print(f"note studio not reachable from this machine ({e}); it runs where the server runs")
    print("files:", sorted(p.name for p in Path(work).iterdir()))
    return 0


sys.exit(asyncio.run(main()))
