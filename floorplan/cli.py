"""Command line: validate, preview and export plan JSON files without Claude."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .export import export_dwg, export_dxf, render_png
from .model import Plan
from .rules import load_rules
from .validate import summarize, validate


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="floorplan", description="Check and export floor plan JSON files.")
    ap.add_argument("--rules", help="rules YAML merged over the defaults (or set FLOORPLAN_RULES)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    v = sub.add_parser("validate", help="check a plan against the rules")
    v.add_argument("plan")

    e = sub.add_parser("export", help="write DXF/DWG (and optionally a PNG preview)")
    e.add_argument("plan")
    e.add_argument("-o", "--out", help="output .dxf or .dwg (default: next to the plan)")
    e.add_argument("--png", help="also write a PNG preview here")
    e.add_argument("--force", action="store_true", help="export even with rule errors")

    t = sub.add_parser("export3d", help="write 3D outputs: interactive HTML viewer, GLB, IFC, 3D DXF, PNG")
    t.add_argument("plan")
    t.add_argument("--html", help="interactive viewer (one file, works offline)")
    t.add_argument("--cdn", action="store_true", help="viewer loads three.js from a CDN instead of inlining it")
    t.add_argument("--glb", help="glTF binary for Blender, web viewers, phones")
    t.add_argument("--ifc", help="IFC4 BIM file")
    t.add_argument("--dxf", help="the 3D model as a CAD file (DXF with a MESH per part) for AutoCAD, BricsCAD")
    t.add_argument("--png", help="3D preview image")
    t.add_argument("--view", default="dollhouse", help="preview view: dollhouse, dollhouse_sw, dollhouse_ne, dollhouse_nw, top, south")
    t.add_argument("--cut", type=float, help="preview cut height in mm (dollhouse slice)")
    t.add_argument("--force", action="store_true", help="export even with rule errors")

    sub.add_parser("rules", help="print the rules in force")

    im = sub.add_parser("import", help="make a plan JSON from the rooms in a DXF drawing")
    im.add_argument("dxf")
    im.add_argument("-o", "--out", help="plan JSON to write (default: next to the DXF)")
    im.add_argument("--layer", help="only read outlines on matching layers")
    im.add_argument("--units", choices=["mm", "cm", "m", "inches", "feet"])
    im.add_argument("--walls", choices=["auto", "inner_face", "centreline"], default="auto")
    im.add_argument("--split-storeys", action="store_true", help="floors drawn side by side")
    im.add_argument("--view", action="store_true", help="also write the 3D viewer and open it")

    a = ap.parse_args(argv)
    rules = load_rules(a.rules)

    if a.cmd == "rules":
        import yaml

        print(yaml.safe_dump(rules, sort_keys=False, allow_unicode=True))
        return 0

    if a.cmd == "import":
        import json

        from .importer import import_dxf

        plan, report = import_dxf(a.dxf, rules, layer=a.layer, units=a.units, walls=a.walls, split_storeys=a.split_storeys)
        out = Path(a.out) if a.out else Path(a.dxf).with_suffix(".json")
        plan.save(out)
        print(json.dumps({k: v for k, v in report.items() if k != "rooms"}, indent=1, ensure_ascii=False))
        for r in plan.rooms:
            print(f"  {r.name:24} {r.type:10} storey {r.storey}  {r.w / 1000:.2f} x {r.h / 1000:.2f} m")
        print(f"wrote {out}")
        if a.view:
            import webbrowser

            from .viewer import export_html

            html = export_html(plan, rules, out.with_name(out.stem + "-3d.html"))
            print(f"wrote {html}")
            webbrowser.open(html.resolve().as_uri())
        return 0

    plan = Plan.load(a.plan)
    s = summarize(validate(plan, rules))
    for i in s["errors"] + s["warnings"]:
        print(f"{i['severity'].upper():7} [{i['rule']}] {i['where']}: {i['message']}")
    print(f"{s['error_count']} errors, {s['warning_count']} warnings")

    if a.cmd == "validate":
        return 0 if s["ok"] else 1

    if not s["ok"] and not a.force:
        print("not exported: fix the errors or pass --force", file=sys.stderr)
        return 1

    if a.cmd == "export3d":
        from .ifc_export import export_ifc
        from .model3d import build_model3d
        from .render3d import export_glb
        from .render3d import render_png as render3d
        from .viewer import export_html

        name = Path(a.rules).stem if a.rules else "defaults"
        if not any((a.html, a.glb, a.ifc, a.dxf, a.png)):
            a.html = str(Path(a.plan).with_name(Path(a.plan).stem + "-3d.html"))
        if a.dxf:
            from .cad3d import export_dxf3d

            print(f"wrote {export_dxf3d(build_model3d(plan, rules), a.dxf, plan.name)}")
        if a.html:
            print(f"wrote {export_html(plan, rules, a.html, inline_engine=not a.cdn, rules_name=name)}")
        if a.glb:
            print(f"wrote {export_glb(build_model3d(plan, rules), a.glb, rules)}")
        if a.ifc:
            print(f"wrote {export_ifc(plan, rules, a.ifc)}")
        if a.png:
            print(f"wrote {render3d(build_model3d(plan, rules, cut_height=a.cut), a.png, view=a.view, title=plan.name, rules=rules)}")
        return 0

    out = Path(a.out) if a.out else Path(a.plan).with_suffix(".dxf")
    (export_dwg if out.suffix.lower() == ".dwg" else export_dxf)(plan, rules, out)
    print(f"wrote {out}")
    if a.png:
        print(f"wrote {render_png(plan, rules, a.png)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
