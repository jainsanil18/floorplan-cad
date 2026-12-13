#!/bin/bash
# Start the Windows app ("Floorplan CAD.exe", no arguments, the way its shortcut does) under Wine and check what
# Wine can: it starts in app mode, serves its pages, lists the plans folder and offers the Claude extension it
# carries. Wine has no Edge WebView2, so the app takes its fallback path (open in the browser); the window itself
# can only be seen on real Windows.
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf build/winapptest; mkdir -p build/winapptest/plans
cp examples/two-storey-house.json build/winapptest/plans/
docker run --rm --platform linux/amd64 -e FLOORPLAN_ASYNCIO=selector -e FLOORPLAN_WORKDIR='Z:\src\build\winapptest\plans' \
  -v "$PWD":/src floorplan-cad-winbuild sh -c '
  wine "dist-win-app/FloorplanCAD/Floorplan CAD.exe" > build/winapptest/app.log 2>&1 &
  up=""; for i in $(seq 1 150); do curl -sf -o /dev/null http://127.0.0.1:8723/api/state && { up=1; break; }; sleep 2; done
  [ -n "$up" ] || { echo "FAIL: the app did not start its pages within 5 minutes"; wineserver -k; exit 1; }
  get() { curl -sf -H "Host: 127.0.0.1:8723" "http://127.0.0.1:8723$1"; }
  echo "--- app started after ~$((i*2))s"
  get "/?app=1" | grep -o "<title>[^<]*" | head -1
  get /api/files > build/winapptest/files.json
  get /api/state > build/winapptest/state.json
  get "/file?path=two-storey-house.json" | grep -o "<title>[^<]*" | head -1
  get "/api/file/picture?path=two-storey-house.json" | head -c 4 | od -c | head -1
  get /api/rules/download | head -2
  wineserver -k' 2> >(grep -vE "XDG_RUNTIME|fixme|err:|wine: " >&2 || true)
uv run python - <<'PY'
import json
d = json.load(open("build/winapptest/files.json"))
print("files:", [f["name"] for g in d["groups"] for f in g["files"]])
c = json.load(open("build/winapptest/state.json"))["claude"]
print("claude:", {k: c.get(k) for k in ("app_version", "can_install", "installed", "needs_update")})
names = [f["name"] for g in d["groups"] for f in g["files"]]
assert "two-storey-house.json" in names, "FAIL: the plans folder isn't listed"
assert c.get("can_install"), "FAIL: the app doesn't offer the Claude extension it carries"
print("ok   the app starts, lists the plans folder and offers its Claude extension")
PY
echo "--- app log (last lines)"; tail -5 build/winapptest/app.log
