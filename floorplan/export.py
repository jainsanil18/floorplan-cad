"""Turn a plan into a DXF document (and a PNG preview of that same DXF)."""

from __future__ import annotations

import datetime as dt
import math
import os
from pathlib import Path

import ezdxf
from ezdxf import units
from shapely.ops import unary_union

from .geometry2d import _into as door_into
from .geometry2d import door_leaves, polys, sliding_panels, wall_geometry
from .lines import at as line_at
from .roof import roof_geom
from .model import (
    Plan, Window, elevation, level_text, clear_area_m2, clear_rect, clear_size, footprint, label_point, room_type_rules, storey_count, storey_name, storey_plan,
    window_span,
)
from .elements.geom import geoms, joined, placed
from .elements.point import grid_lines
from .dims import inside_chains, level_tags, max_reach, outside_chains, own_chains, reach, slant_chains
from .furniture import plan_lines
from .site import setback_by_side
from .site import summary as site_summary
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


def _dimstyle(doc, rules: dict) -> None:
    """The PLAN dimension style: architectural ticks, text above the line, sizes from the rules at paper size."""
    scale = rules["drawing"]["scale"]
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


def storey_offsets(plan: Plan, rules: dict) -> dict[int, float]:
    """How far right each storey is drawn: several storeys stand side by side on one sheet."""
    n, fp = storey_count(plan), footprint(plan)
    if n == 1 or not fp:
        return {0: 0.0}
    margin = 2 * max_reach(rules) + 2 * 9 * rules["drawing"]["scale"]  # the dimensions on both sides, and the grid's bubbles
    pitch = (fp[2] - fp[0]) + margin + rules["storeys"]["sheet_gap_mm"]
    return {s: s * pitch for s in range(n)}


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

    _dimstyle(doc, rules)

    n = storey_count(plan)
    fp = footprint(plan)
    if n == 1:
        _draw_storey(doc, msp, plan, plan, 0, L, rules, single=True)
        if rules["drawing"].get("schedules") and fp:
            _draw_schedules(msp, plan, rules, L, fp[2] + rules["storeys"]["sheet_gap_mm"], fp[3])
        return doc
    # several storeys: each is a block in its own true coordinates, inserted side by side
    off = storey_offsets(plan, rules)
    for st in range(n):
        sub = storey_plan(plan, st)
        if not sub.rooms:
            continue
        block = doc.blocks.new(f"FLOOR-{st}-{storey_name(plan, st).upper().replace(' ', '-')}")
        _draw_storey(doc, block, sub, plan, st, L, rules, single=False)
        msp.add_blockref(block.name, (off[st], 0))
    if rules["drawing"].get("schedules"):
        _draw_schedules(msp, plan, rules, L, off[n - 1] + fp[2] + rules["storeys"]["sheet_gap_mm"], fp[3])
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
        if g.column is not None and up:  # a spiral's central column
            lay.add_circle(g.centre, g.column.length / (2 * math.pi), dxfattribs={"layer": L["stairs"]})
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
    gs = placed(geoms(whole, rules, storey))  # columns, chajjas, shafts, beams, symbols ... of this storey
    gs += [g for s2 in range(storey) for g in placed(geoms(whole, rules, s2))  # lifts coming up from below
           if g.info.get("mode") == "lift" and g.void_to >= storey]
    cols = joined(gs)  # the columns that join the walls: one outline with them
    grid = grid_lines(whole, rules) if rules["drawing"].get("grid", True) else None
    chains = outside_chains(plan, rules, grid)  # the dimension strings round the building
    # --- room fills: the room's rectangle minus the walls (and any stairwell) --
    for r in plan.rooms:
        if r.w <= 0 or r.h <= 0:
            continue
        hatch = msp.add_hatch(color=256, dxfattribs={"layer": _fill_layer(doc, rules, r.type)})
        area = r.poly().difference(walls)
        if cols is not None:
            area = area.difference(cols)
        if void is not None:
            area = area.difference(void)
        for poly in polys(area):
            hatch.paths.add_polyline_path(list(poly.exterior.coords)[:-1], is_closed=True, flags=1)
            for ring in poly.interiors:
                hatch.paths.add_polyline_path(list(ring.coords)[:-1], is_closed=True, flags=0)

    walls = geo.cut

    wall_fill = rules.get("wall_fill")
    if wall_fill:  # the walls' fill stops at the columns, which get their own
        for poly in polys(walls.difference(cols) if cols is not None else walls):
            rings = [list(poly.exterior.coords)] + [list(i.coords) for i in poly.interiors]
            hatch = msp.add_hatch(color=256, dxfattribs={"layer": L["walls"]})
            if isinstance(wall_fill.get("color"), (list, tuple)):
                hatch.rgb = tuple(wall_fill["color"])
            elif wall_fill.get("color") is not None:
                hatch.dxf.color = int(wall_fill["color"])
            for i, ring in enumerate(rings):
                hatch.paths.add_polyline_path(ring[:-1], is_closed=True, flags=1 if i == 0 else 0)
    for poly in polys(walls.union(cols) if cols is not None else walls):  # one outline round walls and columns
        for ring in [list(poly.exterior.coords)] + [list(i.coords) for i in poly.interiors]:
            msp.add_lwpolyline(ring[:-1], close=True, dxfattribs={"layer": L["walls"]})
    _draw_elements(doc, msp, gs, L, rules, plan, whole)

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
                msp.add_line(line_at(o, a0, f0), line_at(o, a1, f1), dxfattribs=att)
            continue

        if item.kind == "opening":
            for off in (-t / 2, t / 2):
                msp.add_line(line_at(o, o.start, off), line_at(o, o.end, off), dxfattribs={"layer": L["doors"], "linetype": "DASHED"})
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
    rg = roof_geom(whole, rules)
    if rg is not None and storey == rg.storey and L.get("roof"):  # the eaves overhead, dashed
        msp.add_lwpolyline(list(rg.eaves.exterior.coords), close=True, dxfattribs={"layer": L["roof"]})
    if rules["drawing"].get("opening_tags", True):
        _draw_opening_tags(msp, plan, geo, L, rules)
    if whole.sections:
        _draw_section_marks(msp, whole, L, rules, chains)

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

    if rules["drawing"].get("grid", True):
        _draw_grid(doc, msp, plan, whole, L, rules, chains)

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
        mt.set_location(label_point(plan, r, rules), attachment_point=5)

    # --- the plot: outline, setbacks, road, north and its sizes (also when no room is drawn yet) ----
    if plan.plot_w and plan.plot_h:
        _draw_site(msp, plan, L, rules)

    # --- dimensions -------------------------------------------------------------
    fp = footprint(plan)
    if fp:
        dcfg = rules["dimensions"]
        ext = rules["walls"]["exterior_mm"]

        x1, y1, x2, y2 = fp
        for side_chains in chains.values():
            for c in side_chains:
                _draw_chain(msp, c, L, rules)
        for c in inside_chains(plan, rules) + slant_chains(plan, rules):
            _draw_chain(msp, c, L, rules)
        for c in own_chains(whole, rules, storey):
            _draw_chain(msp, c, L, rules)
        for x, y, text in level_tags(plan, whole, rules, storey):
            _level_tag(msp, x, y, text, L, rules)

        # --- title --------------------------------------------------------------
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
            site = site_summary(whole, rules) if storey == 0 else None
            if site:
                lines.append(f"PLOT {site['plot_m2']:.1f} m²   ·   FSI {site['fsi']:.2f}"
                             + (f" (MAX {site['limits']['max_fsi']})" if site.get("limits", {}).get("max_fsi") else "")
                             + f"   ·   COVERAGE {site['coverage_pct']:.0f}%"
                             + (f" (MAX {site['limits']['max_coverage_pct']}%)" if site.get("limits", {}).get("max_coverage_pct") else "")
                             + f"   ·   HEIGHT {site['height_mm'] / 1000:.2f} m")
            th = rules["text"]["title_height_mm"] * scale
            ty = y1 - max_reach(rules) - dcfg["row_gap_mm"] * scale - th  # level with the other storeys' titles
            if plan.plot_w and plan.plot_h:  # keep the title clear of the road and the plot's own dimensions
                ty = min(ty, _site_bottom(rules) - th * 1.5)
            mt = msp.add_mtext(lines[0], dxfattribs={"layer": L["title"], "style": "PLAN", "char_height": th})
            mt.set_location((x1 - reach(rules, chains, "W"), ty), attachment_point=1)
            mt = msp.add_mtext("\\P".join(lines[1:]), dxfattribs={"layer": L["title"], "style": "PLAN", "char_height": th * 0.45})
            mt.set_location((x1 - reach(rules, chains, "W"), ty - th * 1.6), attachment_point=1)


def _draw_opening_tags(msp, plan: Plan, geo, L: dict, rules: dict) -> None:
    """Each door's and window's id (D1, W2) beside it, the key to the schedules: a window's outside the building,
    a door's on the side its leaf doesn't swing into."""
    scale = rules["drawing"]["scale"]
    th = 2.0 * scale
    for o in geo.openings:
        if o.piece != o.pieces // 2:
            continue  # a window round a curve: one tag, by its middle piece
        item, t = o.item, geo.thickness[o.id]
        mid = (o.start + o.end) / 2
        if isinstance(item, Window):
            sign = -o.into  # outside the room
        else:
            if not plan.has_room(item.swing_into or item.room_a):
                continue
            sign = -door_into(plan, o)  # away from the room the leaf swings into
        at = line_at(o, mid, sign * (t / 2 + th * 0.9))
        mt = msp.add_mtext(item.id, dxfattribs={"layer": L["doors"] if not isinstance(item, Window) else L["windows"], "style": "PLAN", "char_height": th})
        mt.set_location(at, attachment_point=5)


def _site_bottom(rules: dict) -> float:
    """The lowest y the site drawing reaches (road on the south side, or the plot's dimensions and north arrow)."""
    scale = rules["drawing"]["scale"]
    cfg = rules.get("site") or {}
    if str(cfg.get("front") or "S").upper() == "S":
        return -float(cfg.get("road_width_mm") or 6000)
    return -22 * scale


def _draw_site(msp, plan: Plan, L: dict, rules: dict) -> None:
    """The plot as the site plan shows it: its outline, the setbacks, the road on the front side, a north arrow and the
    plot's two sizes. A plan with no rooms yet is just this, so it must draw without anything built on it."""
    W, H = float(plan.plot_w), float(plan.plot_h)
    scale = rules["drawing"]["scale"]
    th = 2.0 * scale
    plot = {"layer": L["plot"]}
    msp.add_lwpolyline([(0, 0), (W, 0), (W, H), (0, H)], close=True, dxfattribs=plot)
    _draw_setbacks(msp, plan, L, rules)

    cfg = rules.get("site") or {}
    front = str(cfg.get("front") or "S").upper()
    if front not in ("N", "S", "E", "W"):
        front = "S"
    rw = float(cfg.get("road_width_mm") or 6000)
    road, rot, mid = {
        "S": ((0, -rw, W, 0), 0, (W / 2, -rw / 2)), "N": ((0, H, W, H + rw), 0, (W / 2, H + rw / 2)),
        "W": ((-rw, 0, 0, H), 90, (-rw / 2, H / 2)), "E": ((W, 0, W + rw, H), 90, (W + rw / 2, H / 2)),
    }[front]
    x0, y0, x1, y1 = road
    msp.add_lwpolyline([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], close=True, dxfattribs=plot)
    mt = msp.add_mtext("ROAD", dxfattribs={**plot, "style": "PLAN", "char_height": th * 1.5, "rotation": rot})
    mt.set_location(mid, attachment_point=5)

    # the plot's sizes, on the sides away from the road
    off = 8 * scale
    dims = {"layer": L["dims"]}
    hy = H + off if front == "S" else -off
    vx = W + off if front == "W" else -off
    d1 = msp.add_linear_dim(base=(W / 2, hy), p1=(0, 0 if hy < 0 else H), p2=(W, 0 if hy < 0 else H), dimstyle="PLAN", dxfattribs=dims,
                            text=ftin(W) if feet(rules) else "<>")
    d1.render()
    d2 = msp.add_linear_dim(base=(vx, H / 2), p1=(0 if vx < 0 else W, 0), p2=(0 if vx < 0 else W, H), angle=90, dimstyle="PLAN",
                            dxfattribs=dims, text=ftin(H) if feet(rules) else "<>")
    d2.render()

    # north arrow, at the corner away from the road
    nx = (W + 14 * scale) if front != "E" else -14 * scale
    ny = (H + 14 * scale) if front != "N" else -14 * scale
    a = math.radians(float((plan.location or {}).get("north_deg", 0.0)))
    ux, uy = math.sin(a), math.cos(a)
    s = 5 * scale
    msp.add_circle((nx, ny), s, dxfattribs=plot)
    msp.add_line((nx - ux * s, ny - uy * s), (nx + ux * s, ny + uy * s), dxfattribs=plot)
    _arrow(msp, (nx - ux * s, ny - uy * s), (nx + ux * s, ny + uy * s), L["plot"], s * 0.5)
    mt = msp.add_mtext("N", dxfattribs={**plot, "style": "PLAN", "char_height": th * 1.5})
    mt.set_location((nx + ux * s * 1.9, ny + uy * s * 1.9), attachment_point=5)

    if not plan.rooms:  # nothing built yet: the title block still says what this is
        lines = [plan.name.upper(),
                 f"SITE PLAN   ·   SCALE 1:{scale}   ·   PLOT {W / 1000:.1f} x {H / 1000:.1f} m ({W * H / 1e6:.1f} m²)"
                 f"   ·   ROAD ON THE {front} SIDE   ·   {dt.date.today():%d %b %Y}"]
        ty = _site_bottom(rules) - 6 * scale
        t0 = rules["text"]["title_height_mm"] * scale
        msp.add_mtext(lines[0], dxfattribs={"layer": L["title"], "style": "PLAN", "char_height": t0}).set_location((0, ty), attachment_point=1)
        msp.add_mtext(lines[1], dxfattribs={"layer": L["title"], "style": "PLAN", "char_height": t0 * 0.45}).set_location((0, ty - t0 * 1.6), attachment_point=1)


def _draw_setbacks(msp, plan: Plan, L: dict, rules: dict) -> None:
    """The buildable area inside the setbacks, dashed, with each setback's size written in it."""
    sb = setback_by_side(rules)
    if not any(sb.values()):
        return
    W, H = plan.plot_w, plan.plot_h
    scale = rules["drawing"]["scale"]
    th = 2.0 * scale
    pts = [(sb["W"], sb["S"]), (W - sb["E"], sb["S"]), (W - sb["E"], H - sb["N"]), (sb["W"], H - sb["N"])]
    msp.add_lwpolyline(pts, close=True, dxfattribs={"layer": L["plot"]})
    for side, v in sb.items():
        if not v:
            continue
        at, rot = {"S": ((W / 2, v / 2), 0), "N": ((W / 2, H - v / 2), 0), "W": ((v / 2, H / 2), 90), "E": ((W - v / 2, H / 2), 90)}[side]
        mt = msp.add_mtext(f"SETBACK {v:.0f}", dxfattribs={"layer": L["plot"], "style": "PLAN", "char_height": th, "rotation": rot})
        mt.set_location(at, attachment_point=5)


def _level_tag(msp, x: float, y: float, text: str, L: dict, rules: dict) -> None:
    """A level mark: a small circle, its quarters filled opposite, and the level beside it."""
    scale = rules["drawing"]["scale"]
    r = 1.4 * scale
    lay = L["dims"]
    msp.add_circle((x, y), r, dxfattribs={"layer": lay})
    for a0 in (0, 180):
        h = msp.add_hatch(color=256, dxfattribs={"layer": lay})
        pts = [(x, y)] + [(x + r * math.cos(math.radians(a)), y + r * math.sin(math.radians(a))) for a in range(a0, a0 + 91, 15)]
        h.paths.add_polyline_path(pts, is_closed=True)
    mt = msp.add_mtext(text, dxfattribs={"layer": lay, "style": "PLAN", "char_height": rules["dimensions"]["text_height_mm"] * scale})
    mt.set_location((x + r * 1.6, y), attachment_point=4)


def _draw_chain(msp, c, L: dict, rules: dict) -> None:
    """One chain of linked dimensions. Text too long for its span moves out past the dimension line, alternating
    sides of the span's middle, so neighbouring short spans don't overprint."""
    scale = rules["drawing"]["scale"]
    th = rules["dimensions"]["text_height_mm"] * scale
    if c.angle == -2:  # the radius of a curved wall, from its centre out through the wall's middle
        (cx, cy), (rad, ang) = c.pts
        scale = rules["drawing"]["scale"]
        a = math.radians(ang)
        ux, uy = math.cos(a), math.sin(a)
        p0 = (cx + ux * (rad + rules["walls"]["exterior_mm"] / 2 + 1.5 * scale), cy + uy * (rad + rules["walls"]["exterior_mm"] / 2 + 1.5 * scale))
        p1 = (p0[0] + ux * 6 * scale, p0[1] + uy * 6 * scale)
        msp.add_line(p0, p1, dxfattribs={"layer": L["dims"]})  # a leader out from the curve's middle, square to it
        txt = "R " + (ftin(rad) if feet(rules) else f"{rad:.0f}")
        mt = msp.add_mtext(txt, dxfattribs={"layer": L["dims"], "style": "PLAN", "char_height": rules["dimensions"]["text_height_mm"] * scale})
        mt.set_location((p1[0] + ux * th * 0.6, p1[1] + uy * th * 0.6), attachment_point=5)
        return
    if c.angle == -1:  # an aligned dimension: the straight distance between two points
        (ax, ay), (bx, by) = c.pts
        d = msp.add_aligned_dim(p1=(ax, ay), p2=(bx, by), distance=c.line, dimstyle="PLAN", dxfattribs={"layer": L["dims"]},
                                text=ftin(math.hypot(bx - ax, by - ay)) if feet(rules) else "<>")
        d.render()
        return
    out = -1 if c.side in ("S", "W") else 1
    short = 0
    for k, (a, b) in enumerate(c.spans):
        fa, fb = c.feet[c.at.index(a)], c.feet[c.at.index(b)]
        text = ftin(b - a) if feet(rules) else "<>"
        if c.angle == 0:
            d = msp.add_linear_dim(base=(a, c.line), p1=(a, fa), p2=(b, fb), text=text, dimstyle="PLAN",
                                   dxfattribs={"layer": L["dims"]})
        else:
            d = msp.add_linear_dim(base=(c.line, a), p1=(fa, a), p2=(fb, b), angle=90, text=text, dimstyle="PLAN",
                                   dxfattribs={"layer": L["dims"]})
        width = len(ftin(b - a) if feet(rules) else f"{b - a:.0f}") * th * 0.75
        if b - a < width + th:
            short += 1
            lift = th * (1.4 if short % 2 else 2.8) * out
            mid = (a + b) / 2
            d.set_location((mid, c.line + lift) if c.angle == 0 else (c.line + lift, mid), leader=False)
        else:
            short = 0
        d.render()


def _draw_section_marks(msp, whole: Plan, L: dict, rules: dict, chains: dict | None = None) -> None:
    """Each section's cut line across the building, with a bubble at each end holding its letter and an arrow
    showing which way it looks (section A-A)."""
    fp = footprint(whole)
    if not fp:
        return
    scale = rules["drawing"]["scale"]
    layer = L.get("section") or L["labels"]
    r = 4.0 * scale
    out = max(reach(rules, chains or {}, s) for s in ("S", "W", "N", "E"))
    reach_ = out + 12 * scale  # past the dimensions and the grid's bubbles
    look = {"N": (0, 1), "S": (0, -1), "E": (1, 0), "W": (-1, 0)}
    for sec in whole.sections:
        dx, dy = look[sec.look]
        if sec.y is not None:
            a, b = (fp[0] - reach_, sec.y), (fp[2] + reach_, sec.y)
        else:
            a, b = (sec.x, fp[1] - reach_), (sec.x, fp[3] + reach_)
        msp.add_line(a, b, dxfattribs={"layer": layer})
        for end, out in ((a, -1), (b, 1)):
            c = (end[0] + (out * r if sec.y is not None else 0), end[1] + (out * r if sec.x is not None else 0))
            msp.add_circle(c, r, dxfattribs={"layer": layer})
            mt = msp.add_mtext(sec.label, dxfattribs={"layer": layer, "style": "PLAN", "char_height": r * 0.9})
            mt.set_location(c, attachment_point=5)
            tip = (c[0] + dx * r * 2.1, c[1] + dy * r * 2.1)
            base = (c[0] + dx * r, c[1] + dy * r)
            msp.add_solid([tip, (base[0] - dy * r * 0.6, base[1] - dx * r * 0.6), (base[0] + dy * r * 0.6, base[1] + dx * r * 0.6)],
                          dxfattribs={"layer": layer})


def _draw_schedules(msp, plan: Plan, rules: dict, L: dict, x0: float, y0: float) -> None:
    """The door and window schedules as tables, starting at (x0, y0) (their top left) and going down."""
    from .schedule import schedules

    scale = rules["drawing"]["scale"]
    th = 2.2 * scale
    row = th * 2.0
    lay = L["labels"]
    y = y0
    for name in ("doors", "windows"):
        t = schedules(plan, rules, [name])[name]
        if not t["rows"]:
            continue
        cols = t["columns"]
        cells = [cols] + [[str(v) for v in r] for r in t["rows"]]
        widths = [max(len(str(c[i])) for c in cells) * th * 0.75 + th * 1.5 for i in range(len(cols))]
        mt = msp.add_mtext(t["title"].upper(), dxfattribs={"layer": L["title"], "style": "PLAN", "char_height": th * 1.4})
        mt.set_location((x0, y + th * 2.2), attachment_point=7)
        total = sum(widths)
        for k, c in enumerate(cells):
            yy = y - k * row
            msp.add_line((x0, yy), (x0 + total, yy), dxfattribs={"layer": lay})
            x = x0
            for i, v in enumerate(c):
                mt = msp.add_mtext(str(v).replace("_mm", "").replace("_m2", " m²").upper() if k == 0 else str(v),
                                   dxfattribs={"layer": lay, "style": "PLAN", "char_height": th})
                mt.set_location((x + th * 0.6, yy - row / 2), attachment_point=4)
                x += widths[i]
        yb = y - len(cells) * row
        msp.add_line((x0, yb), (x0 + total, yb), dxfattribs={"layer": lay})
        x = x0
        for w in [0] + widths:
            x += w
            msp.add_line((x, y), (x, yb), dxfattribs={"layer": lay})
        y = yb - th * 6


def _element_layer(doc, name: str) -> str:
    if name not in doc.layers:
        doc.layers.add(name, color=7, lineweight=35)
    return name


def _draw_elements(doc, msp, gs, L: dict, rules: dict, plan: Plan | None = None, whole: Plan | None = None) -> None:
    """Every element of the storey, on its kind's layer: its outline (a column's is part of the walls' outline),
    filled as its kind says (solid, hatch, outline, or dashed when it is above the plan's cut), a sunken or
    raised floor's level, a shaft's cross, a symbol's strokes, and each element's tag beside it."""
    scale = rules["drawing"]["scale"]
    th = 1.8 * scale
    centre = None
    if plan is not None and plan.rooms:
        c = unary_union([r.poly() for r in plan.rooms]).centroid
        centre = (c.x, c.y)
    for g in gs:
        info, el = g.info, g.el
        layer = _element_layer(doc, info["layer"])
        polys_ = [g.poly] if g.poly is not None and g.poly.geom_type == "Polygon" else list(getattr(g.poly, "geoms", []))
        for poly in polys_:
            rings = [list(poly.exterior.coords)[:-1]] + [list(r.coords)[:-1] for r in poly.interiors]  # a closed run has a hole
            if info["plan"] in ("solid", "hatch") and info["bucket"] != "symbol":
                hatch = msp.add_hatch(color=256, dxfattribs={"layer": layer})
                if info["plan"] == "hatch":
                    hatch.set_pattern_fill("ANSI31", scale=0.5 * scale)  # lines ~1.6 mm apart on paper
                for k, ring in enumerate(rings):
                    hatch.paths.add_polyline_path(ring, is_closed=True, flags=1 if k == 0 else 0)
            if not (info["bucket"] == "point" and info.get("joins_walls")) or info["plan"] == "dashed":
                att = {"layer": layer}
                if g.dashed:
                    att["linetype"] = "DASHED"
                for ring in rings:
                    msp.add_lwpolyline(ring, close=True, dxfattribs=att)
        for ln in g.lines:
            msp.add_lwpolyline(ln, close=False, dxfattribs={"layer": layer})
        for x, y, text, h in g.texts:
            mt = msp.add_mtext(text, dxfattribs={"layer": layer, "style": "PLAN", "char_height": h})
            mt.set_location((x, y), attachment_point=5)
        if g.level is not None:  # a sunken or raised floor: its level, as on drawings
            off = g.level[1]
            cx, cy = g.level[0].representative_point().coords[0]
            lv = elevation(whole, rules, g.el.storey) + off if whole is not None else off
            mt = msp.add_mtext(f"FFL {level_text(lv)}", dxfattribs={"layer": layer, "style": "PLAN", "char_height": th})
            mt.set_location((cx, cy - th * 1.5), attachment_point=5)
        if info["bucket"] == "symbol" or g.poly is None:
            continue
        x1, y1, x2, y2 = g.poly.bounds
        if info["bucket"] == "point":
            at, att = (x2 + th * 0.3, y2 + th * 0.3), 7
        elif info["bucket"] == "wall" and centre is not None:  # past its free edge, clear of the opening's own tag
            cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
            spots = [(cx, y2 + th), (cx, y1 - th), (x2 + th * 1.5, cy), (x1 - th * 1.5, cy)]
            d = lambda q: (q[0] - centre[0]) ** 2 + (q[1] - centre[1]) ** 2  # noqa: E731
            at, att = (max if info.get("face") == "outside" else min)(spots, key=d), 5
        else:
            c = g.poly.representative_point()
            at, att = (c.x, c.y), 5
        mt = msp.add_mtext(el.label or el.id, dxfattribs={"layer": L["labels"], "style": "PLAN", "char_height": th})
        mt.set_location(at, attachment_point=att)


def _draw_grid(doc, msp, plan: Plan, whole: Plan, L: dict, rules: dict, chains: dict | None = None) -> None:
    """The structural grid: a chain line through each row of columns, with a numbered or lettered bubble at
    the top (1, 2, 3 ...) and on the right (A, B, C ...), clear of the dimensions on the other two sides."""
    grid = grid_lines(whole, rules)
    fp = footprint(plan)
    if not fp or not (grid["x"] or grid["y"]):
        return
    scale = rules["drawing"]["scale"]
    layer = L.get("grid") or L["dims"]
    ext = rules["walls"]["exterior_mm"]
    r = 4.5 * scale  # a 9 mm bubble on paper
    gap = 2 * scale
    x1, y1 = fp[0] - ext / 2 - 6 * scale, fp[1] - ext / 2 - 6 * scale  # the lines stop short on the dimensioned sides
    x2 = fp[2] + max(reach(rules, chains or {}, "E"), ext / 2 + 4 * scale) + gap
    y2 = fp[3] + max(reach(rules, chains or {}, "N"), ext / 2 + 4 * scale) + gap
    th = 3.5 * scale

    def bubble(cx, cy, text):
        msp.add_circle((cx, cy), r, dxfattribs={"layer": layer, "linetype": "CONTINUOUS"})
        mt = msp.add_mtext(text, dxfattribs={"layer": layer, "style": "PLAN", "char_height": th})
        mt.set_location((cx, cy), attachment_point=5)

    for name, x in grid["x"]:
        msp.add_line((x, y1), (x, y2), dxfattribs={"layer": layer})
        bubble(x, y2 + r, name)
    for name, y in grid["y"]:
        msp.add_line((x1, y), (x2, y), dxfattribs={"layer": layer})
        bubble(x2 + r, y, name)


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


def render_svg(plan: Plan, rules: dict, path: str | Path) -> Path:
    """The same drawing as an SVG, for the app's page: ezdxf writes it itself, several times faster than through
    matplotlib and a third of the size, so the page can follow along while Claude builds."""
    return svg_of(build_dxf(plan, rules), path)


def svg_of(doc, path: str | Path, black: bool = False) -> Path:
    """Any DXF drawing as an SVG on white, in its own colours or in black (light fills, such as room colours, left out)."""
    from ezdxf.addons.drawing import Frontend, RenderContext, layout, svg
    from ezdxf.addons.drawing.config import BackgroundPolicy, ColorPolicy, Configuration

    _ensure_fonts()
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    back = svg.SVGBackend()
    # thin lines at least 0.3 mm wide on an A3 page (the setting is in 1/300 inch): thinner ones fade away on a screen
    # the colour policy reaches colours written inside texts too, which a change to the object doesn't
    cfg = Configuration(background_policy=BackgroundPolicy.WHITE, min_lineweight=0.3 * 300 / 25.4,
                        color_policy=ColorPolicy.BLACK if black else ColorPolicy.COLOR)
    front = Frontend(RenderContext(doc), back, config=cfg)
    if black:
        from .importer import _black_and_white

        front.push_property_override_function(_black_and_white)
    front.draw_layout(doc.modelspace())
    text = back.get_string(layout.Page(0, 0, layout.Units.mm, margins=layout.Margins.all(4), max_width=420, max_height=297))
    m = back.transformation_matrix
    if m is not None:  # where the drawing's millimetres are in the picture: x' = a x + e, y' = d y + f
        (ox, oy, _), (ax, _, _), (_, dy, _) = m.transform((0, 0, 0)), m.transform((1000, 0, 0)), m.transform((0, 1000, 0))
        text = text.replace("<svg ", f'<svg data-mm="{(ax - ox) / 1000:.6f} {(dy - oy) / 1000:.6f} {ox:.1f} {oy:.1f}" ', 1)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")  # whole or not at all: a half-written picture would stay in the cache
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(p)
    return p
