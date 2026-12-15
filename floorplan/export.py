"""Turn a plan into a DXF document (and a PNG preview of that same DXF)."""

from __future__ import annotations

import datetime as dt
import math
from pathlib import Path

import ezdxf
from ezdxf import units
from shapely.ops import unary_union

from .geometry2d import door_leaves, polys, sliding_panels, wall_geometry
from .model import (
    Plan, Window, clear_area_m2, clear_rect, clear_size, footprint, room_type_rules, storey_count, storey_name, storey_plan,
    window_span,
)
from .furniture import plan_lines
from .stairs import openings_above, stair_geoms

DEFAULT_LABEL = "{NAME}\n{AREA:.1f} m²\n{W:.2f} x {D:.2f}"
FEET_LABEL = "{NAME}\n{AREA_SQFT:.0f} sq ft\n{W_FTIN} x {D_FTIN}"
MM_PER_INCH = 25.4


def ftin(mm: float) -> str:
    """A length in feet and inches, the way architects write it: 12'-6\"."""
    inches = round(abs(mm) / MM_PER_INCH)
    ft, inch = divmod(inches, 12)
    return f"{'-' if mm < 0 else ''}{ft}'-{inch}\""


def feet(rules: dict) -> bool:
    return rules.get("units") == "ft"


def _setup_layers(doc, rules: dict) -> dict[str, str]:
    names = {}
    for key, spec in rules["layers"].items():
        if not isinstance(spec, dict):
            continue
        attrs = {"lineweight": int(round(spec.get("lineweight", 0.25) * 100))}
        if spec.get("linetype") and spec["linetype"] in doc.linetypes:
            attrs["linetype"] = spec["linetype"]
        layer = doc.layers.add(spec["name"], **attrs)
        _apply_color(layer, spec.get("color", 7))
        names[key] = spec["name"]
    return names


def _apply_color(layer, color) -> None:
    if isinstance(color, (list, tuple)):
        layer.rgb = tuple(int(c) for c in color)
    else:
        layer.color = int(color)


def _fill_layer(doc, rules: dict, rtype: str) -> str:
    name = f"{rules['layers']['fill_prefix']}{rtype.upper()}"
    if name not in doc.layers:
        layer = doc.layers.add(name, lineweight=13)
        _apply_color(layer, room_type_rules(rules, rtype).get("fill", [230, 230, 230]))
    return name


def _label_text(plan: Plan, room, rules: dict) -> str:
    w, d = clear_size(plan, room, rules)
    area = clear_area_m2(plan, room, rules)
    name = room.name.upper() if rules["labels"].get("uppercase_name", True) else room.name
    fmt = rules["labels"]["format"]
    if feet(rules) and fmt == DEFAULT_LABEL:  # the stock label, in feet and inches
        fmt = FEET_LABEL
    text = fmt.format(
        NAME=name, TYPE=room.type, AREA=area, AREA_SQFT=area * 10.7639, W=w / 1000, D=d / 1000,
        W_FTIN=ftin(w), D_FTIN=ftin(d), W_MM=w, D_MM=d,
    )
    return text


def build_dxf(plan: Plan, rules: dict):
    doc = ezdxf.new("R2018", setup=True, units=units.MM)
    doc.header["$MEASUREMENT"] = 1
    doc.header["$LWDISPLAY"] = 1
    doc.header["$LTSCALE"] = 5 * rules["drawing"]["scale"]  # dashes ~2.5 mm long on paper
    msp = doc.modelspace()
    L = _setup_layers(doc, rules)
    scale = rules["drawing"]["scale"]

    style = doc.styles.add("PLAN", font=rules["text"]["font"])
    style.dxf.height = 0

    dcfg = rules["dimensions"]
    ds = doc.dimstyles.add("PLAN")
    ds.dxf.dimtxt = dcfg["text_height_mm"] * scale
    ds.dxf.dimasz = dcfg["arrow_mm"] * scale
    ds.dxf.dimexe = 1.5 * scale
    ds.dxf.dimexo = 1.0 * scale
    ds.dxf.dimgap = 0.8 * scale
    ds.dxf.dimtad = 1
    ds.dxf.dimdec = dcfg["decimals"]
    ds.dxf.dimtxsty = "PLAN"
    ds.dxf.dimtih = 0
    ds.dxf.dimtoh = 0
    ds.dxf.dimclrd = ds.dxf.dimclre = ds.dxf.dimclrt = 256
    ds.set_arrows(blk="ARCHTICK")

    n = storey_count(plan)
    if n == 1:
        _draw_storey(doc, msp, plan, plan, 0, L, rules, single=True)
        return doc
    # several storeys: each is a block in its own true coordinates, inserted side by side
    fp = footprint(plan)
    ext = rules["walls"]["exterior_mm"]
    margin = ext + 2 * (dcfg["first_offset_mm"] + dcfg["row_gap_mm"]) * scale
    pitch = (fp[2] - fp[0]) + margin + rules["storeys"]["sheet_gap_mm"]
    for st in range(n):
        sub = storey_plan(plan, st)
        if not sub.rooms:
            continue
        block = doc.blocks.new(f"FLOOR-{st}-{storey_name(plan, st).upper().replace(' ', '-')}")
        _draw_storey(doc, block, sub, plan, st, L, rules, single=False)
        msp.add_blockref(block.name, (st * pitch, 0))
    return doc


def _arrow(lay, a, b, layer, size):
    """Filled arrowhead at b, pointing from a to b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    d = math.hypot(dx, dy) or 1
    ux, uy = dx / d, dy / d
    base = (b[0] - ux * size * 1.6, b[1] - uy * size * 1.6)
    lay.add_solid([b, (base[0] - uy * size / 2, base[1] + ux * size / 2), (base[0] + uy * size / 2, base[1] - ux * size / 2)],
                  dxfattribs={"layer": layer})


def _draw_stairs(lay, whole: Plan, storey: int, L: dict, rules: dict) -> None:
    cfg = rules["stairs"]
    th = rules["text"]["label_height_mm"] * rules["drawing"]["scale"] * 0.8
    for g in stair_geoms(whole, rules):
        if g.storey not in (storey, storey - 1):
            continue
        up = g.storey == storey
        cut_i = next((i for i, st in enumerate(g.steps) if st.z > cfg["cut_mm"]), None) if up else None
        for i, st in enumerate(g.steps):
            hidden = up and cut_i is not None and i >= cut_i
            attrs = {"layer": L["stairs"], **({"linetype": "DASHED"} if hidden else {})}
            lay.add_lwpolyline(list(st.poly.exterior.coords)[:-1], close=True, dxfattribs=attrs)
        if up and cut_i is not None:  # break line across the first step above the plan cut
            c = list(g.steps[cut_i].poly.exterior.coords)
            lay.add_line(c[0], c[2], dxfattribs={"layer": L["stairs"]})
        for (x1, y1, _), (x2, y2, _) in g.rails:
            lay.add_line((x1, y1), (x2, y2), dxfattribs={"layer": L["stairs"]})
        if not up:  # guard rail round the stairwell: a double line, like a balustrade on plan
            for (ax, ay), (bx, by) in g.guard():
                for off in (-25, 25):
                    if abs(ax - bx) < 1:
                        lay.add_line((ax + off, ay), (bx + off, by), dxfattribs={"layer": L["stairs"]})
                    else:
                        lay.add_line((ax, ay + off), (bx, by + off), dxfattribs={"layer": L["stairs"]})
            for ring in [g.footprint.exterior] if g.footprint.geom_type == "Polygon" else [p.exterior for p in g.footprint.geoms]:
                lay.add_lwpolyline(list(ring.coords)[:-1], close=True, dxfattribs={"layer": L["stairs"]})
        walk = g.walk if up else g.walk[::-1]
        lay.add_lwpolyline(walk, dxfattribs={"layer": L["stairs"]})
        _arrow(lay, walk[-2], walk[-1], L["stairs"], th * 0.8)
        mt = lay.add_mtext("UP" if up else "DN", dxfattribs={"layer": L["stairs"], "style": "PLAN", "char_height": th})
        (ax, ay), (bx, by) = walk[0], walk[1]
        d = math.hypot(bx - ax, by - ay) or 1
        mt.set_location((ax - (bx - ax) / d * th * 1.2, ay - (by - ay) / d * th * 1.2), attachment_point=5)


def _draw_storey(doc, msp, plan: Plan, whole: Plan, storey: int, L: dict, rules: dict, single: bool) -> None:
    scale = rules["drawing"]["scale"]
    geo = wall_geometry(plan, rules)
    walls = geo.solid
    holes = openings_above(whole, rules, storey)
    void = unary_union(holes) if holes else None
    # --- room fills: the room's rectangle minus the walls (and any stairwell) --
    for r in plan.rooms:
        if r.w <= 0 or r.h <= 0:
            continue
        hatch = msp.add_hatch(color=256, dxfattribs={"layer": _fill_layer(doc, rules, r.type)})
        area = r.poly().difference(walls)
        if void is not None:
            area = area.difference(void)
        for poly in polys(area):
            hatch.paths.add_polyline_path(list(poly.exterior.coords)[:-1], is_closed=True, flags=1)
            for ring in poly.interiors:
                hatch.paths.add_polyline_path(list(ring.coords)[:-1], is_closed=True, flags=0)

    walls = geo.cut

    wall_fill = rules.get("wall_fill")
    for poly in polys(walls):
        rings = [list(poly.exterior.coords)] + [list(i.coords) for i in poly.interiors]
        if wall_fill:
            hatch = msp.add_hatch(color=256, dxfattribs={"layer": L["walls"]})
            if isinstance(wall_fill.get("color"), (list, tuple)):
                hatch.rgb = tuple(wall_fill["color"])
            elif wall_fill.get("color") is not None:
                hatch.dxf.color = int(wall_fill["color"])
            for i, ring in enumerate(rings):
                hatch.paths.add_polyline_path(ring[:-1], is_closed=True, flags=1 if i == 0 else 0)
        for ring in rings:
            msp.add_lwpolyline(ring[:-1], close=True, dxfattribs={"layer": L["walls"]})

    # --- doors and windows -------------------------------------------------------
    plan_cut = float(rules.get("stairs", {}).get("cut_mm", 1200))
    for o in geo.openings:
        t = geo.thickness[o.id]
        item = o.item
        if isinstance(item, Window):
            sill, _ = window_span(item, rules)
            att = {"layer": L["windows"]}
            if sill >= plan_cut:
                att["linetype"] = "DASHED"  # above the plan cut (a ventilator): seen from below, so dashed
            mid = (o.start + o.end) / 2
            if item.style == "sliding":  # the frame's two faces, and two panes side by side, overlapping
                lines = [((o.start, -t / 2), (o.end, -t / 2)), ((o.start, t / 2), (o.end, t / 2)),
                         ((o.start, -t / 8), (mid + 40, -t / 8)), ((mid - 40, t / 8), (o.end, t / 8))]
            else:  # casement, fixed, ventilator, french: frame faces and the glass line
                lines = [((o.start, off), (o.end, off)) for off in (-t / 2, 0, t / 2)]
                if item.style in ("casement", "french") and o.end - o.start > 900:
                    lines.append(((mid, -t / 2), (mid, t / 2)))  # a mullion between two sashes
            for (a0, f0), (a1, f1) in lines:
                if o.orient == "H":
                    msp.add_line((a0, o.coord + f0), (a1, o.coord + f1), dxfattribs=att)
                else:
                    msp.add_line((o.coord + f0, a0), (o.coord + f1, a1), dxfattribs=att)
            continue

        if item.kind == "opening":
            for off in (-t / 2, t / 2):
                if o.orient == "H":
                    msp.add_line((o.start, o.coord + off), (o.end, o.coord + off), dxfattribs={"layer": L["doors"], "linetype": "DASHED"})
                else:
                    msp.add_line((o.coord + off, o.start), (o.coord + off, o.end), dxfattribs={"layer": L["doors"], "linetype": "DASHED"})
            continue

        if item.style == "sliding":
            for a, b in sliding_panels(o, t):
                msp.add_line(a, b, dxfattribs={"layer": L["doors"]})
            continue
        for P, Q, R in door_leaves(plan, o, t):
            leaf = math.hypot(Q[0] - P[0], Q[1] - P[1])
            msp.add_line(P, Q, dxfattribs={"layer": L["doors"]})
            a1 = math.degrees(math.atan2(Q[1] - P[1], Q[0] - P[0])) % 360
            a2 = math.degrees(math.atan2(R[1] - P[1], R[0] - P[0])) % 360
            start, end = (a1, a2) if (a2 - a1) % 360 <= 180 else (a2, a1)
            msp.add_arc(P, leaf, start, end, dxfattribs={"layer": L["doors"]})

    _draw_stairs(msp, whole, storey, L, rules)

    # --- furniture and fixtures: thin grey lines, under the room labels
    flayer = L.get("furniture") or L["labels"]
    for f in plan.furniture:
        if not plan.has_room(f.room):
            continue
        for ln in plan_lines(plan, rules, f):
            closed = len(ln) > 2 and abs(ln[0][0] - ln[-1][0]) < 0.5 and abs(ln[0][1] - ln[-1][1]) < 0.5
            pts = ln[:-1] if closed else ln
            if len(pts) >= 2:
                msp.add_lwpolyline(pts, close=closed, dxfattribs={"layer": flayer})

    # --- room labels ------------------------------------------------------------
    base_h = rules["text"]["label_height_mm"] * scale
    for r in plan.rooms:
        x1, y1, x2, y2 = clear_rect(plan, r, rules)
        text = _label_text(plan, r, rules)
        lines = text.split("\n")
        longest = max(len(s) for s in lines)
        h = base_h
        fit_w = (x2 - x1) * 0.9 / max(longest * 0.6, 1)
        fit_h = (y2 - y1) * 0.8 / max(len(lines) * 1.4, 1)
        h = max(min(h, fit_w, fit_h), base_h * 0.5)
        mt = msp.add_mtext(text.replace("\n", "\\P"), dxfattribs={"layer": L["labels"], "style": "PLAN", "char_height": h})
        mt.set_location(((x1 + x2) / 2, (y1 + y2) / 2), attachment_point=5)

    # --- dimensions -------------------------------------------------------------
    fp = footprint(plan)
    if fp:
        dcfg = rules["dimensions"]
        ext = rules["walls"]["exterior_mm"]

        x1, y1, x2, y2 = fp
        first = ext / 2 + dcfg["first_offset_mm"] * scale
        gap = dcfg["row_gap_mm"] * scale
        xs = sorted({round(v, 1) for r in plan.rooms for c in r.cells() for v in (c[0], c[0] + c[2])})
        ys = sorted({round(v, 1) for r in plan.rooms for c in r.cells() for v in (c[1], c[1] + c[3])})

        text = (lambda a, b: ftin(b - a)) if feet(rules) else (lambda a, b: "<>")

        def hdim(xa, xb, y_line):
            d = msp.add_linear_dim(base=(xa, y_line), p1=(xa, y1 - ext / 2), p2=(xb, y1 - ext / 2), text=text(xa, xb),
                                   dimstyle="PLAN", dxfattribs={"layer": L["dims"]})
            d.render()

        def vdim(ya, yb, x_line):
            d = msp.add_linear_dim(base=(x_line, ya), p1=(x1 - ext / 2, ya), p2=(x1 - ext / 2, yb), angle=90, text=text(ya, yb),
                                   dimstyle="PLAN", dxfattribs={"layer": L["dims"]})
            d.render()

        for a, b in zip(xs, xs[1:]):
            hdim(a, b, y1 - first)
        hdim(xs[0], xs[-1], y1 - first - gap)
        for a, b in zip(ys, ys[1:]):
            vdim(a, b, x1 - first)
        vdim(ys[0], ys[-1], x1 - first - gap)

        # --- plot line and title --------------------------------------------------
        if plan.plot_w and plan.plot_h:
            msp.add_lwpolyline([(0, 0), (plan.plot_w, 0), (plan.plot_w, plan.plot_h), (0, plan.plot_h)], close=True, dxfattribs={"layer": L["plot"]})

        if rules["drawing"].get("title_block", True):
            carpet = sum(clear_area_m2(plan, r, rules) for r in plan.rooms)
            built = sum(p.area for p in polys(unary_union([r.poly() for r in plan.rooms]).buffer(ext / 2, join_style="mitre"))) / 1e6
            lines = [
                plan.name.upper() if single else f"{plan.name.upper()} · {storey_name(whole, storey).upper()}",
                f"SCALE 1:{scale}   ·   DIMENSIONS IN {'FT-IN' if feet(rules) else 'MM'} TO WALL CENTRELINES   ·   AREAS ARE CLEAR (CARPET) AREAS",
                (f"CARPET AREA {carpet * 10.7639:.0f} sq ft ({carpet:.1f} m²)   ·   BUILT-UP AREA {built * 10.7639:.0f} sq ft ({built:.1f} m²)"
                 if feet(rules) else
                 f"CARPET AREA {carpet:.1f} m² ({carpet * 10.7639:.0f} sq ft)   ·   BUILT-UP AREA {built:.1f} m² ({built * 10.7639:.0f} sq ft)")
                + f"   ·   {dt.date.today():%d %b %Y}",
            ]
            th = rules["text"]["title_height_mm"] * scale
            ty = y1 - first - 2 * gap - th
            mt = msp.add_mtext(lines[0], dxfattribs={"layer": L["title"], "style": "PLAN", "char_height": th})
            mt.set_location((x1 - first - gap, ty), attachment_point=1)
            mt = msp.add_mtext("\\P".join(lines[1:]), dxfattribs={"layer": L["title"], "style": "PLAN", "char_height": th * 0.45})
            mt.set_location((x1 - first - gap, ty - th * 1.6), attachment_point=1)


def to_inches(doc) -> None:
    """Make a millimetre drawing an inch one, for people who work in feet: everything in model space is scaled by
    1/25.4 and the header says inches with architectural units (so AutoCAD measures 12'-6"). Dimensions are turned
    into plain lines and text first, because their own style is in millimetres."""
    from ezdxf.math import Matrix44

    msp = doc.modelspace()
    for d in list(msp.query("DIMENSION")):
        d.explode()
    m = Matrix44.scale(1 / MM_PER_INCH)
    for e in list(msp):
        e.transform(m)
    doc.units = units.IN
    doc.header["$INSUNITS"] = 1
    doc.header["$MEASUREMENT"] = 0
    doc.header["$LUNITS"] = 4  # architectural: feet and inches
    doc.header["$LTSCALE"] = doc.header.get("$LTSCALE", 1) / MM_PER_INCH


def build_dxf_for_export(plan: Plan, rules: dict):
    doc = build_dxf(plan, rules)
    if feet(rules):
        to_inches(doc)
    return doc


def export_dxf(plan: Plan, rules: dict, path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    build_dxf_for_export(plan, rules).saveas(p)
    return p


def export_dwg(plan: Plan, rules: dict, path: str | Path) -> Path:
    """Needs the free ODA File Converter installed (https://www.opendesign.com/guestfiles/oda_file_converter)."""
    from ezdxf.addons import odafc

    if not odafc.is_installed():
        raise RuntimeError("DWG export needs the free ODA File Converter installed; DXF export works without it")
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    odafc.export_dwg(build_dxf_for_export(plan, rules), str(p), version="R2018", replace=True)
    return p


def _ensure_fonts() -> None:
    """ezdxf draws text with the system's fonts; where it finds none (a bare Windows install under Wine, a slim
    container) every label would come out as an empty box. Fall back to the DejaVu fonts matplotlib ships."""
    from ezdxf.fonts import fonts

    if len(fonts.font_manager._font_cache):
        return
    import matplotlib

    fonts.font_manager.scan_all([str(Path(matplotlib.get_data_path()) / "fonts" / "ttf")])


def render_png(plan: Plan, rules: dict, path: str | Path, dpi: int = 110) -> Path:
    """Render the DXF itself, so the preview shows what AutoCAD will show."""
    import matplotlib

    matplotlib.use("Agg")
    from ezdxf.addons.drawing import matplotlib as mpl_draw

    _ensure_fonts()
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    doc = build_dxf(plan, rules)
    mpl_draw.qsave(doc.modelspace(), str(p), bg="#FFFFFF", dpi=dpi, size_inches=(14, 11))
    return p
