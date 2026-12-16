"""The checks an element kind can ask for (kinds.CHECKS), for every bucket. Each returns (severity, rule, where,
message); the validator turns them into Issues. Rule names start with 'element-' so they are easy to find."""

from __future__ import annotations

from shapely.geometry import Point
from shapely.ops import unary_union

from ..geometry2d import wall_geometry
from ..model import Plan, clear_poly, storey_count, storey_name, storey_plan
from ..stairs import stair_geoms
from .geom import geoms, line_path, placed
from .kinds import kind_info
from .point import GRID_TOL

MIN_OVERLAP = 1.0  # mm²: touching is fine, overlapping is not
NEAR = 5.0  # mm: a beam's end this close to a column or wall sits on it


def element_issues(plan: Plan, rules: dict) -> list[tuple[str, str, str, str]]:
    out: list[tuple[str, str, str, str]] = []
    err = lambda rule, where, msg: out.append(("error", rule, where, msg))  # noqa: E731
    warn = lambda rule, where, msg: out.append(("warning", rule, where, msg))  # noqa: E731
    n = storey_count(plan)
    seen: set[str] = set()
    for el in plan.elements:
        if el.id.lower() in seen:
            err("element-ids", el.id, "two elements share this id")
        seen.add(el.id.lower())
        try:
            kind_info(el.kind, rules)
        except ValueError:
            warn("element-kind", el.id, f"its kind {el.kind!r} no longer exists, so it is left out of the drawings; "
                                        "define the kind again or remove the element")
        if not 0 <= el.storey < n:
            err("element-storey", el.id, f"storey {el.storey} does not exist (the plan has {n})")
        if el.to_storey is not None and not el.storey <= el.to_storey < n:
            err("element-storey", el.id, f"to_storey {el.to_storey} must be between its own storey ({el.storey}) and {n - 1}")
    stairs = stair_geoms(plan, rules)
    ext = rules["walls"]["exterior_mm"]
    buildings = {}
    for s in range(n):
        sub = storey_plan(plan, s)
        buildings[s] = unary_union([r.poly() for r in sub.rooms]).buffer(ext / 2, join_style="mitre") if sub.rooms else None

    for s in range(n):
        sub = storey_plan(plan, s)
        all_gs = geoms(plan, rules, s)
        if not all_gs or not sub.rooms:
            continue
        where = (lambda i, _s=s: f"{storey_name(plan, _s)}: {i}") if n > 1 else (lambda i: i)
        for g in all_gs:
            if g.problem:
                err("element-host", where(g.el.id), f"this {g.info['label'].lower()} can't be placed: {g.problem}")
            elif g.slope is not None:  # a ramp: no steeper than the rules allow, and wide enough
                rc = rules.get("ramps") or {}
                one_in = float(rc.get("slope_1_in", 12))
                if 1 / g.slope < one_in - 0.01:
                    err("element-ramp-slope", where(g.el.id), f"it climbs 1 in {1 / g.slope:.1f}, steeper than 1 in {one_in:g}; make it longer")
                x1, y1, x2, y2 = g.poly.bounds
                wide = min(x2 - x1, y2 - y1)
                if wide < float(rc.get("min_width_mm", 1200)) - 0.5:
                    err("element-ramp-width", where(g.el.id), f"it is {wide:.0f} mm wide, under the {rc.get('min_width_mm', 1200)} mm minimum")
        gs = placed(all_gs)
        building = buildings[s]
        geo = wall_geometry(sub, rules)
        gaps = [(o.id, geo.opening_box(o)) for o in geo.openings if o.piece == 0]
        wells = [g.footprint for g in stairs if g.storey in (s, s - 1)]
        below = [g.poly for g in placed(geoms(plan, rules, s - 1)) if g.info["bucket"] == "point" and g.info["checks"]["stacked"]] if s else []
        supports = unary_union([geo.solid] + [g.poly for g in gs if g.info["bucket"] == "point"])
        rooms = [(r, clear_poly(sub, r, rules)) for r in sub.rooms]
        furn = []
        if any(g.info["checks"]["clear_of_furniture"] and g.info["bucket"] == "point" for g in gs):
            from ..furniture import footprint_poly
            for f in sub.furniture:
                try:
                    furn.append((f.id, footprint_poly(sub, rules, f)))
                except (KeyError, ValueError):
                    continue

        for i, g in enumerate(gs):
            el, info, poly, c = g.el, g.info, g.poly, g.info["checks"]
            b = info["bucket"]
            name = info["label"].lower()
            # --- inside the building
            if c["inside_building"]:
                if b in ("point", "symbol") and not building.buffer(1).contains(Point(el.x, el.y)):
                    err("element-placement", where(el.id), f"this {name}'s centre ({el.x:.0f}, {el.y:.0f}) is outside the building")
                elif b in ("area", "line") and poly is not None and poly.difference(building.buffer(1)).area > MIN_OVERLAP * 100:
                    err("element-placement", where(el.id), f"this {name} goes outside the building")
            # --- points
            if b == "point":
                if c["clear_of_openings"]:
                    for oid, gap in gaps:
                        if poly.intersection(gap).area > MIN_OVERLAP:
                            err("element-opening", where(el.id), f"this {name} stands in {oid}; move one of them")
                if c["stacked"] and s > 0 and not any(poly.intersection(q).area > MIN_OVERLAP for q in below):
                    warn("element-stacked", where(el.id), f"no column under this {name} on {storey_name(plan, s - 1)}: "
                                                          "a floating column needs a transfer beam")
                for fid, fp in furn if c["clear_of_furniture"] else []:
                    if poly.intersection(fp).area > MIN_OVERLAP:
                        warn("element-furniture", where(el.id), f"{fid} stands in this {name}; move the piece")
            # --- on a stair
            if c["clear_of_stair"] and b in ("point", "area") and info.get("mode") != "void":
                if any(poly.intersection(w).area > MIN_OVERLAP for w in wells):
                    err("element-stair", where(el.id), f"this {name} stands on a stair flight or in the stairwell")
            # --- overlaps within a bucket (not symbols)
            if c["no_overlap"] and b != "symbol":
                for o in gs[i + 1:]:
                    if o.info["bucket"] != b or (b == "area" and o.info["mode"] != info["mode"]):
                        continue  # a shaft through a sunken toilet's floor is fine
                    lap = poly.intersection(o.poly).area
                    if b == "line":  # lines crossing or meeting (a beam grid) share a square; only running along each other counts
                        lap -= float(el.w or info["w"]) * float(o.el.w or o.info["w"]) * 1.05
                    if lap > MIN_OVERLAP:
                        err("element-overlap", where(el.id), f"overlaps {o.el.id} ({o.info['label'].lower()})")
            # --- areas: inside their room; shafts: inside the building on every floor they pass
            if b == "area":
                if c["inside_room"] and info["mode"] != "void" and el.room != "*":
                    host = [r for r, cp in rooms if poly.difference(cp.buffer(1)).area <= MIN_OVERLAP * 100]
                    if not host:
                        err("element-room", where(el.id), f"this {name} is not inside one room; keep it to one room's floor")
                if info["mode"] == "void":
                    for up in range(s + 1, min(g.void_to, n - 1) + 1):
                        if buildings.get(up) is None or poly.difference(buildings[up].buffer(1)).area > MIN_OVERLAP * 100:
                            err("element-shaft", where(el.id), f"this {name} goes up to {storey_name(plan, up)} but is not inside the building there")
                            break
            # --- lines: supported at both ends, spans
            if b == "line":
                path = line_path(plan, el)
                if c["supported"]:
                    for end in (path[0], path[-1]):
                        if supports.distance(Point(end)) > NEAR:
                            warn("element-support", where(el.id), f"this {name}'s end at ({end[0]:.0f}, {end[1]:.0f}) sits on no column or wall")
                if c["max_span_mm"]:
                    for a, z in zip(path, path[1:]):
                        span = Point(a).distance(Point(z))
                        if span > c["max_span_mm"] + 1:
                            warn("element-span", where(el.id), f"spans {span:.0f} mm, more than {c['max_span_mm']:.0f} mm; add a column or deepen it")

        # --- spacing along each grid line, per point kind that limits it
        for kind in {g.el.kind for g in gs if g.info["bucket"] == "point" and g.info["checks"]["max_spacing_mm"]}:
            info = kind_info(kind, rules)
            limit = info["checks"]["max_spacing_mm"]
            mine = [g.el for g in gs if g.el.kind == kind]
            for axis, other in (("x", "y"), ("y", "x")):  # columns on one line of y, sorted by x; then the reverse
                lines: dict[float, list] = {}
                for el in mine:
                    key = next((k for k in lines if abs(k - getattr(el, other)) <= GRID_TOL), getattr(el, other))
                    lines.setdefault(key, []).append(el)
                for row in lines.values():
                    row.sort(key=lambda e: getattr(e, axis))
                    for a, z in zip(row, row[1:]):
                        gap = getattr(z, axis) - getattr(a, axis)
                        if gap > limit + 1:
                            warn("element-spacing", where(f"{a.id}-{z.id}"),
                                 f"{gap:.0f} mm apart, more than {info['label'].lower()} spacing "
                                 f"{limit:.0f} mm allows: add one between them or check the span")
    return out
