#!/bin/bash
# Build dist-win/FloorplanCAD.exe on macOS or Linux, using Docker + Wine (see packaging/wine/Dockerfile).
set -euo pipefail
cd "$(dirname "$0")/.."
uv export --format requirements-txt --no-hashes --no-dev --group build --no-emit-project -q > packaging/wine/requirements-win.txt
docker build --platform linux/amd64 -t floorplan-cad-winbuild packaging/wine
docker run --rm --platform linux/amd64 -v "$PWD":/src floorplan-cad-winbuild sh -c '
  rm -rf build/win && mkdir -p build/win dist-win &&
  wine "C:\\Python\\python.exe" -m PyInstaller packaging/floorplan-cad.spec --noconfirm --distpath "Z:\\src\\dist-win" --workpath "Z:\\src\\build\\win" --log-level WARN &&
  wineserver -w'
ls -la dist-win
