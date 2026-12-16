"""Schedules and quantities, worked out from the plan: a door schedule, a window schedule, an element schedule (every
column, chajja, beam, shaft ... with its size and where it is) and a bill of quantities (areas, wall lengths and
volumes, openings, and each element kind's count, length, area and volume). Each table is {columns, rows}; they go
back to the caller as data, to CSV files, and (drawing.schedules) onto the DXF beside the plans."""

from __future__ import annotations

import csv
from pathlib import Path

from shapely.ops import unary_union

from .elements.geom import geoms, placed
from .elements.point import grid_lines, grid_ref, size
from .geometry2d import polys, wall_geometry
from .model import (
    OUTSIDE, Door, Plan, clear_area_m2, door_height, storey_count, storey_name, storey_plan, wall_height,
    wall_segments, wall_thickness, window_span,
)

TABLES = ("doors", "windows", "elements", "quantities")


def _r(v: float, n: int = 2) -> float:
    return round(float(v), n)


def door_table(plan: Plan, rules: dict) -> dict:
    rows = []
    for d in plan.doors:
        s = plan.room(d.room_a).storey if plan.has_room(d.room_a) else 0
        what = "opening" if d.kind == "opening" else d.style
        between = f"{d.room_a} - {'outside' if d.room_b.lower() == OUTSIDE else d.room_b}"
        h = door_height(d, rules)
        rows.append([d.id, storey_name(plan, s), between, what, round(d.width), round(h), _r(d.width * h / 1e6)])
    return {"title": "Door schedule", "columns": ["id", "storey", "between", "type", "width_mm", "height_mm", "area_m2"], "rows": rows}


def window_table(plan: Plan, rules: dict) -> dict:
    rows = []
    for w in plan.windows:
        s = plan.room(w.room).storey if plan.has_room(w.room) else 0
        sill, head = window_span(w, rules)
        rows.append([w.id, storey_name(plan, s), w.room, w.side, w.style, round(w.width), round(head - sill), round(sill),
                     _r(w.width * (head - sill) / 1e6)])
    return {"title": "Window schedule", "columns": ["id", "storey", "room", "side", "style", "width_mm", "height_mm", "sill_mm", "glazed_m2"],
            "rows": rows}


def _volume(g) -> float:
    return sum(p.area * (z1 - z0) for p, z0, z1 in g.solids) / 1e9


def element_table(plan: Plan, rules: dict) -> dict:
    grid = grid_lines(plan, rules)
    rows = []
    for s in range(storey_count(plan)):
        for g in geoms(plan, rules, s):
            el, info = g.el, g.info
            b = info["bucket"]
            if b == "point":
                w, d = size(el, info)
                where, dims = grid_ref(el, grid) or f"{el.x:.0f}, {el.y:.0f}", (f"{w:.0f} x {d:.0f}" if info["shape"] == "rect" else f"dia {w:.0f}")
            elif b == "wall":
                where, dims = el.over or f"{el.room} {el.side}", f"{g.length:.0f} long"
            elif b == "area":
                where = el.room if el.room and el.room != "*" else ("whole storey" if el.room == "*" else "rect")
                dims = f"{g.poly.area / 1e6:.2f} m2" if g.poly is not None else ""
            elif b == "line":
                where, dims = "-".join(el.ends) if el.ends else f"{len(el.path or [])} points", f"{g.length:.0f} long"
            else:
                where, dims = f"{el.x:.0f}, {el.y:.0f}", ""
            rows.append([el.id, info["label"], b, storey_name(plan, s), where, dims, _r(_volume(g), 3) if g.solids else "",
                         g.problem or el.label or ""])
    return {"title": "Element schedule", "columns": ["id", "kind", "bucket", "storey", "where", "size", "volume_m3", "note"], "rows": rows}


def quantities(plan: Plan, rules: dict) -> dict:
    """A bill of quantities, roughly as a quantity surveyor starts one: lengths on wall centrelines, wall volumes
    net of door and window openings, slabs over each storey's built-up area less any holes."""
    rows = []
    add = lambda item, unit, qty, note="": rows.append([item, unit, _r(qty), note])  # noqa: E731
    ext_t = rules["walls"]["exterior_mm"]
    slab = rules["model3d"]["slab_mm"]
    tot_carpet = tot_built = 0.0
    kinds: dict[str, list] = {}
    for s in range(storey_count(plan)):
        sub = storey_plan(plan, s)
        if not sub.rooms:
            continue
        name = storey_name(plan, s)
        H = wall_height(plan, rules, s)
        carpet = sum(clear_area_m2(sub, r, rules) for r in sub.rooms)
        built = unary_union([r.poly() for r in sub.rooms]).buffer(ext_t / 2, join_style="mitre")
        tot_carpet += carpet
        tot_built += built.area / 1e6
        add(f"{name}: carpet area", "m2", carpet)
        add(f"{name}: built-up area", "m2", built.area / 1e6)
        ext_len = int_len = 0.0
        vol = 0.0
        for seg in wall_segments(sub):
            t = wall_thickness(seg, rules, sub)
            length = seg.end - seg.start
            vol += length * t * H
            if seg.exterior:
                ext_len += length
            else:
                int_len += length
        geo = wall_geometry(sub, rules)
        gaps = 0.0
        for o in geo.openings:
            t = geo.thickness[o.id]
            if isinstance(o.item, Door):
                gaps += (o.end - o.start) * t * door_height(o.item, rules)
            else:
                sill, head = window_span(o.item, rules)
                gaps += (o.end - o.start) * t * (head - sill)
        add(f"{name}: outside walls", "m", ext_len / 1000, "centreline length")
        add(f"{name}: inside walls", "m", int_len / 1000, "centreline length")
        add(f"{name}: walling", "m3", max(vol - gaps, 0) / 1e9, f"{H:.0f} mm high, less openings")
        if s > 0:
            from .stairs import openings_above
            holes = openings_above(plan, rules, s)
            floor = built.difference(unary_union(holes)) if holes else built
            add(f"{name}: floor slab", "m3", sum(p.area for p in polys(floor)) * slab / 1e9, f"{slab:.0f} mm, less stair and shaft holes")
        for g in placed(geoms(plan, rules, s)):
            k = kinds.setdefault(g.info["label"], [g.info["bucket"], 0, 0.0, 0.0, 0.0])
            k[1] += 1
            k[2] += g.length or 0.0
            k[3] += g.poly.area if g.info["bucket"] == "area" and g.poly is not None else 0.0
            k[4] += _volume(g)
    add("Total carpet area", "m2", tot_carpet)
    add("Total built-up area", "m2", tot_built)
    add("Doors", "no.", len(plan.doors))
    add("Windows", "no.", len(plan.windows))
    add("Glazing", "m2", sum(r[-1] for r in window_table(plan, rules)["rows"]))
    for label, (b, n, length, area, vol) in sorted(kinds.items()):
        add(f"{label}", "no.", n)
        if b in ("wall", "line"):
            add(f"{label}: length", "m", length / 1000)
        if b == "area":
            add(f"{label}: area", "m2", area / 1e6)
        if vol:
            add(f"{label}: volume", "m3", vol)
    return {"title": "Quantities", "columns": ["item", "unit", "quantity", "note"], "rows": rows}


def schedules(plan: Plan, rules: dict, which: list[str] | None = None) -> dict[str, dict]:
    which = which or list(TABLES)
    bad = [w for w in which if w not in TABLES]
    if bad:
        raise ValueError(f"no schedule {bad[0]!r}; they are {', '.join(TABLES)}")
    make = {"doors": door_table, "windows": window_table, "elements": element_table, "quantities": quantities}
    return {w: make[w](plan, rules) for w in which}


def write_csv(tables: dict[str, dict], folder: Path, stem: str) -> list[str]:
    out = []
    for name, t in tables.items():
        p = Path(folder) / f"{stem}-{name}.csv"
        with open(p, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(t["columns"])
            w.writerows(t["rows"])
        out.append(str(p))
    return out
