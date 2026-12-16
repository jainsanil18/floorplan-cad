"""Every drawing, picture and file of Villa Solstice, into examples/showcase/. Run build_villa.py first (this runs it)."""

import json
import runpy
import shutil
import time
from pathlib import Path

HERE = Path(__file__).parent
runpy.run_path(str(HERE / "build_villa.py"))

from floorplan import server as sv  # noqa: E402
from floorplan.model3d import build_model3d  # noqa: E402
from floorplan.render3d import render_png  # noqa: E402

OUT = HERE / "out"
OUT.mkdir(exist_ok=True)
S = sv.S
made = {}


def keep(src, name):
    dst = OUT / name
    shutil.copyfile(src, dst)
    made[name] = dst.stat().st_size
    return dst


def img(result):
    return result[0].path if hasattr(result[0], "path") else result[0].data


t0 = time.time()
keep(S.preview(dpi=140), "plans.png")
keep(S.preview(view="roof", dpi=140), "roof-plan.png")
keep(S.preview(view="south", style="render", dpi=180), "south-render.png")
keep(S.preview(view="east,west", style="render", dpi=140), "east-west-render.png")
keep(S.preview(view="north", style="render", dpi=160), "north-render.png")
keep(S.preview(view="A", style="render", dpi=170), "section-a-render.png")
keep(S.preview(view="elevations", dpi=120), "elevations-line.png")

whole = build_model3d(S.plan, S.rules)
for view in ("dollhouse_sw", "dollhouse", "dollhouse_nw"):
    keep(render_png(whole, OUT / "_t.png", view=view, size=(1500, 1100), labels=False), f"3d-{view}.png")
for st, name in ((0, "ground"), (1, "first")):
    keep(Path(sv.preview_3d(view="dollhouse_sw", cut_height_mm=1400, storey=st)[0].path), f"3d-cut-{name}.png")
(OUT / "_t.png").unlink(missing_ok=True)

sun = {}
for label, date in (("winter", "2026-12-21"), ("summer", "2026-06-21")):
    r = S.sun_study(19.07, 72.88, date, ["08:30", "10:30", "12:30", "14:30", "16:30"], utc_offset=5.5)
    keep(r["preview"], f"sun-{label}.png")
    keep(r["file"], f"sun-{label}.dxf")
    sun[label] = r["hours"]

keep(S.export(force=False)["file"], "villa-plans.dxf")
keep(S.export(view="elevations", style="render")["file"], "villa-elevations-render.dxf")
keep(S.export(view="A,roof")["file"], "villa-section-roof.dxf")
for fmt in ("html", "glb", "ifc"):
    keep(json.loads(sv.export_3d(format=fmt))["file"], f"villa.{fmt}")
saved = json.loads(sv.save_plan())
keep(saved["saved_to"], "villa.json")

plan = json.loads(sv.get_plan())
summary = {"seconds": round(time.time() - t0, 1), "files": made, "sun": sun,
           "rooms": [(r["name"], r.get("storey", 0), r.get("clear_area_m2") or r.get("area_m2")) for r in plan["rooms"]],
           "roof": plan.get("roof"), "site": plan.get("site"), "check": json.loads(sv.validate())["error_count"]}
(OUT / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
print(json.dumps({k: v for k, v in summary.items() if k != "files"}, indent=1))
print(len(made), "files,", sum(made.values()) // 1024, "KB")
