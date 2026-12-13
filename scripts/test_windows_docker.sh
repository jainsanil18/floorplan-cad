#!/bin/bash
# Run the built FloorplanCAD.exe under Wine (Docker, x86-64): every command-line output, then a full MCP session
# driven by a native client on this machine, the way Claude Desktop drives it.
# FLOORPLAN_ASYNCIO=selector: Rosetta (Docker on Apple Silicon) crashes on the overlapped I/O of Windows' default
# event loop under Wine; real Windows is unaffected.
set -euo pipefail
cd "$(dirname "$0")/.."
P="$PWD"
rm -rf build/wintest; mkdir -p build/wintest/mcp
RUN=(docker run --rm -i --platform linux/amd64 -e FLOORPLAN_ASYNCIO=selector -e FLOORPLAN_NO_BROWSER=1
     -e "FLOORPLAN_WORKDIR=$P/build/wintest/mcp" -v "$P:$P" -w "$P" floorplan-cad-winbuild)
"${RUN[@]}" sh -c '
  set -e; EXE=dist-win/FloorplanCAD.exe
  wine $EXE version
  wine $EXE export3d examples/two-storey-house.json --html build/wintest/h.html --ifc build/wintest/h.ifc --glb build/wintest/h.glb --png build/wintest/h.png --cut 1400
  wine $EXE export examples/two-storey-house.json -o build/wintest/h.dxf --png build/wintest/h2d.png
  wine $EXE import examples/two-storey-house.dxf -o build/wintest/imported.json | tail -2
  wineserver -w' 2> >(grep -vE "XDG_RUNTIME|no fonts available|no default font" >&2)
echo "--- MCP session (native client -> FloorplanCAD.exe under Wine)"
FLOORPLAN_EXE=dist-win/FloorplanCAD.exe FLOORPLAN_SMOKE_WORKDIR="$P/build/wintest/mcp" \
  FLOORPLAN_EXE_PREFIX="${RUN[*]} wine" uv run python scripts/smoke_mcp.py
ls -la build/wintest build/wintest/mcp
