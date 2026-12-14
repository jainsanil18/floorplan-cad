#!/bin/bash
# Build everything for Windows on macOS or Linux, in one PyInstaller run under Docker + Wine (packaging/wine/Dockerfile):
#   dist-win/FloorplanCAD.exe                       the command-line program (what the Claude extension runs)
#   dist-win/FloorplanCAD-<version>-win32.mcpb      the Claude Desktop extension
#   dist-win-app/FloorplanCAD/Floorplan CAD.exe     the app (its own window) and floorplan-cad.exe, which build the extension
#   dist-win-app/FloorplanCAD-<version>-Setup.exe   the installer for the app
# Then it tests the program and the app under Wine, side by side.
#   FAST=1     quick installer compression (a bigger file; for test builds)
#   NOTEST=1   skip the Wine tests
# The installer is compressed by the Mac's own makensis when installed (brew install makensis: much faster than
# under emulation), else by the one in the build container.
set -euo pipefail
cd "$(dirname "$0")/.."
T0=$(date +%s)
step() { echo "[$(( $(date +%s) - T0 ))s] $*"; }
V=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' floorplan/app.py)

step "build container"
uv export --format requirements-txt --no-hashes --no-dev --group build --no-emit-project -q > packaging/wine/requirements-win.txt
docker build -q --platform linux/amd64 -t floorplan-cad-winbuild packaging/wine >/dev/null

step "PyInstaller under Wine: the program and the app, one analysis"
docker run --rm --platform linux/amd64 -e FLOORPLAN_WIN_APP=1 -v "$PWD":/src floorplan-cad-winbuild sh -c '
  set -e; rm -rf build/win dist-win/FloorplanCAD dist-win/FloorplanCAD.exe && mkdir -p build/win dist-win
  wine "C:\\Python\\python.exe" -m PyInstaller packaging/floorplan-cad.spec --noconfirm --distpath "Z:\\src\\dist-win" --workpath "Z:\\src\\build\\win" --log-level ERROR 2>&1 | grep -v networkx || true
  wineserver -w'
[ -f dist-win/FloorplanCAD.exe ] && [ -f "dist-win/FloorplanCAD/Floorplan CAD.exe" ] || { echo "PyInstaller failed"; exit 1; }

step "Claude extension"
uv run python scripts/pack_mcpb.py dist-win/FloorplanCAD.exe | tail -1

step "app: add the extension, then the installer"
rm -rf dist-win-app && mkdir -p dist-win-app
mv dist-win/FloorplanCAD dist-win-app/FloorplanCAD
mkdir -p dist-win-app/FloorplanCAD/_internal/extension
# only the manifest and icon: the app builds the .mcpb from its own files (floorplan/claude_ext.py)
uv run python scripts/pack_mcpb.py --template dist-win-app/FloorplanCAD/_internal/extension | tail -1
cp packaging/app-mode.txt dist-win-app/FloorplanCAD/_internal/
cp LICENSE NOTICE THIRD-PARTY-NOTICES.txt dist-win-app/FloorplanCAD/  # next to the app, where people look for them
NSIS_ARGS=(-V2 "-DVERSION=$V" ${FAST:+-DFAST=1})
if command -v makensis >/dev/null; then
  makensis "${NSIS_ARGS[@]}" "-DSRC=$PWD/dist-win-app/FloorplanCAD" "-DOUT=$PWD/dist-win-app/FloorplanCAD-$V-Setup.exe" packaging/windows-installer.nsi
else
  docker run --rm --platform linux/amd64 -v "$PWD":/src floorplan-cad-winbuild makensis "${NSIS_ARGS[@]}" \
    -DSRC=/src/dist-win-app/FloorplanCAD "-DOUT=/src/dist-win-app/FloorplanCAD-$V-Setup.exe" packaging/windows-installer.nsi
fi
ls -la dist-win-app/*.exe

if [ -z "${NOTEST:-}" ]; then
  step "Wine tests: the program and the app, side by side"
  scripts/test_windows_docker.sh > build/wintest.log 2>&1 & P1=$!
  scripts/test_windows_app_docker.sh > build/winapptest.log 2>&1 & P2=$!
  F=0; wait $P1 || F=1; wait $P2 || F=1
  grep -E "tools|FAIL|Traceback" build/wintest.log | grep -v XDG | cut -c1-160 | tail -4
  grep -vE "XDG_RUNTIME" build/winapptest.log | cut -c1-200 | tail -12
  [ $F = 0 ] || { echo "a test failed: build/wintest.log, build/winapptest.log"; exit 1; }
fi
step "done"
