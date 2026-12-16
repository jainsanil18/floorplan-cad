"""Quick: build the villa, give it its site (a sun study), write the 3D viewer to examples/showcase/out/villa.html."""
import json
import runpy
import shutil
from pathlib import Path

HERE = Path(__file__).parent
runpy.run_path(str(HERE / "build_villa.py"))
from floorplan import server as sv  # noqa: E402

sv.S.sun_study(19.07, 72.88, "2026-12-21", ["12:00"], utc_offset=5.5)
(HERE / "out").mkdir(exist_ok=True)
shutil.copyfile(json.loads(sv.export_3d(format="html"))["file"], HERE / "out" / "villa.html")
print("ok", (HERE / "out" / "villa.html").stat().st_size // 1024, "KB")
