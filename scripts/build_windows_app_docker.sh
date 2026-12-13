#!/bin/bash
# Build the Windows app and its installer on macOS or Linux, using Docker + Wine (see packaging/wine/Dockerfile):
#   dist-win-app/FloorplanCAD/Floorplan CAD.exe  (the app: its own window, no console)
#   dist-win-app/FloorplanCAD-<version>-Setup.exe  (installs it for the current user, no admin rights needed)
# The app carries the Claude extension, so run scripts/build_windows_docker.sh and pack_mcpb.py first.
set -euo pipefail
cd "$(dirname "$0")/.."
V=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' floorplan/app.py)
[ -f "dist-win/FloorplanCAD-$V-win32.mcpb" ] || { echo "missing dist-win/FloorplanCAD-$V-win32.mcpb: build the extension first"; exit 1; }
uv export --format requirements-txt --no-hashes --no-dev --group build --no-emit-project -q > packaging/wine/requirements-win.txt
docker build --platform linux/amd64 -t floorplan-cad-winbuild packaging/wine
docker run --rm --platform linux/amd64 -e FLOORPLAN_WIN_APP=1 -v "$PWD":/src floorplan-cad-winbuild sh -c "
  set -e; rm -rf build/winapp dist-win-app && mkdir -p build/winapp dist-win-app
  wine 'C:\\Python\\python.exe' -m PyInstaller packaging/floorplan-cad.spec --noconfirm --distpath 'Z:\\src\\dist-win-app' --workpath 'Z:\\src\\build\\winapp' --log-level WARN
  wineserver -w
  makensis -V2 -DVERSION=$V -DSRC=/src/dist-win-app/FloorplanCAD -DOUT=/src/dist-win-app/FloorplanCAD-$V-Setup.exe packaging/windows-installer.nsi"
ls -la dist-win-app
