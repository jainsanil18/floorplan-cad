"""Check a plan against the rules. Errors block export; warnings do not."""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass

from shapely.ops import unary_union

from .lines import along, band, same_line
from .roof import check_roof
from .model import (
    EPS,
    OUTSIDE,
    Door,
    Plan,
    Window,
    all_openings,
    clear_area_m2,
    clear_poly,
    DOOR_STYLES,
    WINDOW_STYLES,
    clear_size,
    door_height,
    footprint,
    room_type_rules,
    storey_count,
    storey_name,
    storey_plan,
    wall_segments,
    wall_height,
    wall_thickness,
    window_span,
)
from .elements.checks import element_issues
from .site import site_issues
from .stairs import blocked_areas, stair_geom


@dataclass
class Issue:
    severity: str  # "error" or "warning"
    rule: str
    where: str
    message: str


def door_default_width(plan: Plan, rules: dict, room_a: str, room_b: str) -> float:
    if room_b.lower() == OUTSIDE:
        return rules["doors"]["entrance_width_mm"]
    a = room_type_rules(rules, plan.room(room_a).type)["door_default_mm"]
    b = room_type_rules(rules, plan.room(room_b).type)["door_default_mm"]
    return min(a, b)


def validate(plan: Plan, rules: dict) -> list[Issue]:
    """Every rule: per-storey checks on each floor, then checks across the whole building."""
    if not plan.rooms:
        return [Issue("warning" if plan.plot_w and plan.plot_h else "error", "empty", "plan",
                       "the plan has no rooms yet" if plan.plot_w and plan.plot_h else "the plan has no rooms")]
    issues: list[Issue] = []
    n = storey_count(plan)
    for s in range(n):
        sub = storey_plan(plan, s)
        if not sub.rooms:
            issues.append(Issue("warning", "empty-storey", storey_name(plan, s), "this storey has no rooms"))
            continue
        for i in _storey_issues(sub, rules, s, plan):
            if n > 1:
                i.where = f"{storey_name(plan, s)}: {i.where}"
            issues.append(i)
    issues += _building_issues(plan, rules)
    issues += [Issue(*i) for i in element_issues(plan, rules)]
    issues += [Issue(*i) for i in site_issues(plan, rules)]
    issues += [Issue(sev, rule, "roof", msg) for sev, rule, msg in check_roof(plan, rules)]
    if plan.dimensions:
        from .dims import own_ends

        for d in plan.dimensions:
            try:
                own_ends(plan, rules, d)
            except ValueError as e:
                issues.append(Issue("warning", "dimension-end", d.id, f"left off the drawing: {e}; remove it or add it again"))
    return issues


def _storey_issues(plan: Plan, rules: dict, storey: int, whole: Plan) -> list[Issue]:
    issues: list[Issue] = []
    err = lambda rule, where, msg: issues.append(Issue("error", rule, where, msg))  # noqa: E731
    warn = lambda rule, where, msg: issues.append(Issue("warning", rule, where, msg))  # noqa: E731

    if not plan.rooms:
        return [Issue("warning" if plan.plot_w and plan.plot_h else "error", "empty", "plan",
                       "the plan has no rooms yet" if plan.plot_w and plan.plot_h else "the plan has no rooms")]

    known = set(rules.get("room_types", {}))
    ext = rules["walls"]["exterior_mm"]

    # --- rooms ---------------------------------------------------------------

    for r in plan.rooms:
        if r.w <= 0 or r.h <= 0:
            err("geometry", r.name, "width and depth must be positive")
            continue
        if r.type not in known:
            warn("room-type", r.name, f"type {r.type!r} is not in the rules, so the default limits apply. Known: {sorted(known - {'default'})}")
        t = room_type_rules(rules, r.type)
        cw, cd = clear_size(plan, r, rules)
        area = clear_area_m2(plan, r, rules)
        if area < t["min_area_m2"] - 1e-6:
            err("min-area", r.name, f"clear area {area:.2f} m² is under the {t['min_area_m2']} m² minimum for a {r.type}")
        short, long_ = min(cw, cd), max(cw, cd)
        if short < t["min_width_mm"] - EPS:
            err("min-width", r.name, f"clear width {short:.0f} mm is under the {t['min_width_mm']} mm minimum for a {r.type}")
        if short > 0 and long_ / short > t["max_aspect"]:
            warn("aspect", r.name, f"{long_ / short:.1f}:1 is longer and thinner than the {t['max_aspect']}:1 guide for a {r.type}")

    for r in plan.rooms:  # a room of several rectangles: each must be real, joined to the rest, and not overlap them
        if not r.parts:
            continue
        cs = r.cells()
        if any(c[2] <= 0 or c[3] <= 0 for c in cs[1:]):
            err("geometry", r.name, "every part of the room needs a positive width and depth")
            continue
        for i, a in enumerate(cs):
            for b in cs[i + 1:]:
                if min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]) > EPS and min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]) > EPS:
                    err("overlap", r.name, "two parts of this room overlap; parts should meet edge to edge")
        if r.poly().buffer(EPS).geom_type != "Polygon":
            err("geometry", r.name, "its parts don't all touch: each part must share an edge with another part of the room")

    for i, a in enumerate(plan.rooms):
        for b in plan.rooms[i + 1:]:
            if a.outline or b.outline:  # slanting or curved: the overlap's own size
                hit = a.poly().intersection(b.poly())
                if hit.area > 1e4:
                    x0, y0, x1, y1 = hit.bounds
                    err("overlap", f"{a.name} / {b.name}", f"these rooms overlap by {hit.area / 1e6:.2f} m² (within {x1 - x0:.0f} x {y1 - y0:.0f} mm)")
                continue
            hits = [(min(p[0] + p[2], q[0] + q[2]) - max(p[0], q[0]), min(p[1] + p[3], q[1] + q[3]) - max(p[1], q[1]))
                    for p in a.cells() for q in b.cells()]
            hits = [(ox, oy) for ox, oy in hits if ox > EPS and oy > EPS]
            if hits:
                ox, oy = max(hits, key=lambda h: h[0] * h[1])
                err("overlap", f"{a.name} / {b.name}", f"these rooms overlap by {ox:.0f} x {oy:.0f} mm")

    fp = footprint(plan)
    if plan.plot_w and plan.plot_h and fp:
        x1, y1, x2, y2 = fp
        if x1 - ext / 2 < -EPS or y1 - ext / 2 < -EPS or x2 + ext / 2 > plan.plot_w + EPS or y2 + ext / 2 > plan.plot_h + EPS:
            err("plot", "plan", f"the outside wall faces ({x1 - ext/2:.0f},{y1 - ext/2:.0f})-({x2 + ext/2:.0f},{y2 + ext/2:.0f}) go past the plot (0,0)-({plan.plot_w:.0f},{plan.plot_h:.0f})")

    # --- doors and windows ---------------------------------------------------
    openings, problems = all_openings(plan)
    for p in problems:
        err("placement", p.split(":")[0], p.split(":", 1)[1].strip())

    segs = wall_segments(plan)
    jamb = rules["doors"]["min_jamb_mm"]

    def covered_by_exterior(o, room_name) -> bool:
        pos = o.start
        for s in sorted((s for s in segs if same_line(s, o) and s.exterior and room_name in s.rooms), key=lambda s: s.start):
            if s.start <= pos + EPS and s.end > pos:
                pos = max(pos, s.end)
        return pos >= o.end - EPS

    for o in openings:
        item = o.item
        width_wanted = item.width
        if o.run_len:  # a window round a curved wall: check it once, along the curve
            if o.piece:
                pass
            else:
                clearance = jamb + ext / 2
                if o.run_len < width_wanted + 2 * clearance - EPS:
                    err("jamb", o.id, f"a {width_wanted:.0f} mm window needs {width_wanted + 2 * clearance:.0f} mm of wall; this curved wall is {o.run_len:.0f} mm round")
                elif o.run_at < clearance - EPS or o.run_len - o.run_at - width_wanted < clearance - EPS:
                    err("jamb", o.id, f"window is too close to the end of its wall; keep {clearance:.0f} mm from each end (move `position` toward 0.5)")
            if plan.has_room(item.room) and not covered_by_exterior(o, plan.room(item.room).name):
                err("window-exterior", o.id, f"window is not on an outside wall of {item.room} (side {item.side})")
            continue
        if o.end - o.start < width_wanted - EPS:
            err("fit", o.id, f"the wall run is {o.span_end - o.span_start:.0f} mm long, too short for a {width_wanted:.0f} mm {o.kind}")
        clearance = jamb + ext / 2
        if o.start - o.span_start < clearance - EPS or o.span_end - o.end < clearance - EPS:
            room_span = o.span_end - o.span_start
            if room_span >= width_wanted + 2 * clearance:
                err("jamb", o.id, f"{o.kind} is too close to the end of its wall; keep {clearance:.0f} mm from each end (move `position` toward 0.5)")
            else:
                err("jamb", o.id, f"a {width_wanted:.0f} mm {o.kind} needs a wall run of {width_wanted + 2 * clearance:.0f} mm; this one is {room_span:.0f} mm")

        if isinstance(item, Window):
            if plan.has_room(item.room) and not covered_by_exterior(o, plan.room(item.room).name):
                err("window-exterior", o.id, f"window is not on an outside wall of {item.room} (side {item.side})")
        elif isinstance(item, Door):
            if item.room_b.lower() == OUTSIDE and plan.has_room(item.room_a) and not covered_by_exterior(o, plan.room(item.room_a).name):
                err("door-exterior", o.id, f"door to outside is not on an outside wall of {item.room_a} (side {item.side})")
            if item.kind == "door" and plan.has_room(item.room_a) and (item.room_b.lower() == OUTSIDE or plan.has_room(item.room_b)):
                if item.room_b.lower() == OUTSIDE:
                    need = rules["doors"]["entrance_width_mm"]
                    if width_wanted < need - EPS:
                        warn("entrance-width", o.id, f"entrance door is {width_wanted:.0f} mm; the rules suggest {need} mm")
                else:
                    need = min(
                        room_type_rules(rules, plan.room(item.room_a).type)["door_min_mm"],
                        room_type_rules(rules, plan.room(item.room_b).type)["door_min_mm"],
                    )
                    if width_wanted < need - EPS:
                        err("door-width", o.id, f"door is {width_wanted:.0f} mm; minimum here is {need} mm")

    # overlapping openings on the same wall line
    for i, a in enumerate(openings):
        for b in openings[i + 1:]:
            if a.id != b.id and same_line(a, b):
                if min(a.end, b.end) - max(a.start, b.start) > -jamb:
                    err("opening-clash", f"{a.id} / {b.id}", f"these openings overlap or are under {jamb} mm apart on the same wall")

    # forbidden adjacencies
    forbidden = {frozenset(p) for p in rules.get("adjacency", {}).get("no_door_between", [])}
    for d in plan.doors:
        if d.room_b.lower() == OUTSIDE or not (plan.has_room(d.room_a) and plan.has_room(d.room_b)):
            continue
        pair = frozenset((plan.room(d.room_a).type, plan.room(d.room_b).type))
        if pair in forbidden:
            err("adjacency", d.id, f"rules forbid a door between a {plan.room(d.room_a).type} and a {plan.room(d.room_b).type}")

    # natural light: each window's own height
    for r in plan.rooms:
        ratio = room_type_rules(rules, r.type).get("window_ratio", 0)
        if not ratio:
            continue
        mine = [w for w in plan.windows if w.room.lower() == r.name.lower()]
        glazed = sum(w.width * (window_span(w, rules)[1] - window_span(w, rules)[0]) for w in mine) / 1e6
        need = ratio * clear_area_m2(plan, r, rules)
        if glazed < need - 1e-6:
            err("light", r.name, f"glazed area {glazed:.2f} m² is under {need:.2f} m² ({ratio:.0%} of floor area); add, widen or heighten a window on an outside wall")

    # door and window sizes and styles: they must fit in the wall's height
    for d in plan.doors:
        if d.style not in DOOR_STYLES:
            err("opening", d.id, f"door style {d.style!r} is not one of {', '.join(DOOR_STYLES)}")
        if d.kind == "door" and plan.has_room(d.room_a):
            H = wall_height(whole, rules, storey)
            if not 1500 <= door_height(d, rules) <= H:
                err("opening", d.id, f"door {door_height(d, rules):.0f} mm tall must be between 1500 mm and the wall height ({H:.0f} mm)")
    for w in plan.windows:
        if w.style not in WINDOW_STYLES:
            err("opening", w.id, f"window style {w.style!r} is not one of {', '.join(WINDOW_STYLES)}")
        if plan.has_room(w.room):
            sill, head = window_span(w, rules)
            H = wall_height(whole, rules, storey)
            if sill < 0 or head - sill < 150 or head > H:
                err("opening", w.id, f"window from {sill:.0f} to {head:.0f} mm above the floor doesn't fit a {H:.0f} mm wall "
                                     "(sill at least 0, at least 150 mm of glass, top at most the wall height)")

    # doors that open onto a stair flight or into a stairwell
    blocked = blocked_areas(whole, rules, storey)
    if blocked:
        zone_d = rules["stairs"]["door_clearance_mm"]
        void = unary_union(blocked)
        for o in openings:
            if isinstance(o.item, Window):
                continue
            zone = band(o, o.start, o.end, -zone_d, zone_d)
            hit = zone.intersection(void).area
            if hit > 0.05 * zone.area:
                err("stairwell", o.id, f"this {o.kind} opens onto a stair flight or stairwell; keep {zone_d} mm clear on both sides (move it along the wall or move the stair)")

    # furniture: inside its room, and clear of doorways (warnings: a drawing's furniture is advice, not structure)
    if plan.furniture:
        from .furniture import footprint_poly

        zones = []
        for o in openings:
            if isinstance(o.item, Window):
                continue
            # a door needs its swing clear (either side: a leaf can be rehung), an opening a walkway through it
            reach = max(600.0, o.end - o.start) if o.item.kind == "door" else 450.0
            zones.append((o.id, o.item.kind, o, o.end - o.start, band(o, o.start, o.end, -reach, reach)))
        for f in plan.furniture:
            if not plan.has_room(f.room):
                warn("furniture-room", f.id, f"stands in {f.room!r}, which is not a room on this floor")
                continue
            try:
                fp = footprint_poly(plan, rules, f)
            except (KeyError, ValueError) as e:
                warn("furniture-room", f.id, str(e))
                continue
            room = clear_poly(plan, plan.room(f.room), rules)
            out = fp.difference(room.buffer(50, join_style="mitre")).area
            if out > 0.1 * fp.area:
                warn("furniture-outside", f.id, f"this {f.kind.replace('_', ' ')} sticks out of {f.room} through a wall; move it or make it smaller")
            for oid, kind, line, width, zone in zones:
                hit = fp.intersection(zone)
                if hit.is_empty or hit.area < 20_000:
                    continue
                blocked = along(line, hit) / max(width, 1)  # share of the opening's width
                if blocked > (0.2 if kind == "door" else 0.5):
                    warn("furniture-door", f"{f.id} / {oid}", f"this {f.kind.replace('_', ' ')} stands in the way of {kind} {oid}; move it clear of the doorway")

    return issues


def _building_issues(plan: Plan, rules: dict) -> list[Issue]:
    issues: list[Issue] = []
    err = lambda rule, where, msg: issues.append(Issue("error", rule, where, msg))  # noqa: E731
    warn = lambda rule, where, msg: issues.append(Issue("warning", rule, where, msg))  # noqa: E731

    names = [r.name.lower() for r in plan.rooms]
    for n in {n for n in names if names.count(n) > 1}:
        err("unique-names", n, "two rooms share this name (names must be unique across all storeys)")
    n_storeys = storey_count(plan)
    for r in plan.rooms:
        if r.storey < 0 or (plan.storeys and r.storey >= len(plan.storeys)):
            err("storey", r.name, f"storey {r.storey} does not exist; add it with add_storey")
    for d in plan.doors:
        for n in (d.room_a, d.room_b):
            if n.lower() != OUTSIDE and not plan.has_room(n):
                err("door-rooms", d.id, f"room {n!r} does not exist")
        if plan.has_room(d.room_a) and d.room_b.lower() != OUTSIDE and plan.has_room(d.room_b):
            if plan.room(d.room_a).storey != plan.room(d.room_b).storey:
                err("door-storeys", d.id, f"{d.room_a} and {d.room_b} are on different storeys; use a stair to join floors")
    for w in plan.windows:
        if not plan.has_room(w.room):
            err("window-room", w.id, f"room {w.room!r} does not exist")

    # --- stairs ----------------------------------------------------------------
    cfg = rules["stairs"]
    stair_links: list[tuple[str, str]] = []
    for st in plan.stairs:
        if not plan.has_room(st.room):
            err("stair-room", st.id, f"room {st.room!r} does not exist")
            continue
        try:
            g = stair_geom(plan, st, rules)
        except ValueError as e:
            err("stair", st.id, str(e))
            continue
        room = plan.room(st.room)
        if room.type != "staircase":
            warn("stair-room-type", st.id, f"{room.name} is a {room.type}; staircase rooms should have type 'staircase'")
        if g.storey + 1 >= n_storeys and n_storeys == 1:  # a ground floor drawn on its own: the stair is real
            warn("stair-top", st.id, f"the floor above is not in this plan yet; the stair climbs {g.floor_to_floor:.0f} mm "
                                     "to where it would be (add_storey to draw it)")
        elif g.storey + 1 >= n_storeys:
            err("stair-top", st.id, f"{room.name} is on the top storey, so the stair leads nowhere; add the storey above first")
        if g.tread < cfg["min_tread_mm"] - EPS:
            err("stair-tread", st.id, f"tread {g.tread:.0f} mm is under the {cfg['min_tread_mm']} mm minimum")
        if not cfg["comfort_min_mm"] <= g.comfort <= cfg["comfort_max_mm"]:
            err("stair-comfort", st.id, f"2 x riser + tread = {g.comfort:.0f} mm, outside the comfortable {cfg['comfort_min_mm']}-{cfg['comfort_max_mm']} mm range")
        if g.width < cfg["min_width_mm"] - EPS:
            err("stair-width", st.id, f"width {g.width:.0f} mm is under the {cfg['min_width_mm']} mm minimum")
        if g.headroom is not None and g.headroom < cfg.get("min_headroom_mm", 2000):
            err("stair-headroom", st.id, f"a full turn of the spiral leaves {g.headroom:.0f} mm headroom, under the {cfg.get('min_headroom_mm', 2000)} mm minimum; use a longer tread or a wider stair")
        if g.solid != "treads" and max(g.flights) > cfg["max_risers_per_flight"]:
            err("stair-flight", st.id, f"a flight of {max(g.flights)} risers is over the {cfg['max_risers_per_flight']} maximum; use an 'L' or 'U' stair to add a landing")
        if g.fits and room.outline:  # a slanting or curved room: the flights must clear its walls, not just its bounding box
            poking = g.footprint.union(g.bottom).difference(clear_poly(plan, room, rules).buffer(1)).area
            if poking > 0.01 * g.footprint.area:
                err("stair-fit", st.id, f"the stair runs through a wall of {room.name} ({poking / 1e6:.2f} m² outside the room); change its direction, side or width, or reshape the room")
        if not g.fits:
            err("stair-fit", st.id, f"a {g.stair.shape} stair of {g.risers} risers needs {g.need[0]:.0f} x {g.need[1]:.0f} mm clear (length x width) and {room.name} has {g.have[0]:.0f} x {g.have[1]:.0f}; enlarge the room or change shape, direction or width")
        if g.storey + 1 < n_storeys:
            upper = [r for r in plan.rooms if r.storey == g.storey + 1]
            floor = unary_union([r.poly() for r in upper]) if upper else None
            if floor is None or g.arrival.difference(floor).area > 0.02 * g.arrival.area:
                err("stair-arrival", st.id, f"the top of the stair arrives where {storey_name(plan, g.storey + 1)} has no floor; put a room (e.g. a landing) over {room.name}")
            else:
                inside = [r for r in upper if clear_poly(plan, r, rules).buffer(0.5).contains(g.arrival)]
                if inside:
                    stair_links.append((room.name.lower(), inside[0].name.lower()))
                else:
                    err("stair-arrival", st.id, f"the top of the stair runs into a wall on {storey_name(plan, g.storey + 1)}; the room above {room.name} must cover the whole stair")
            others = unary_union([g2.footprint for st2 in plan.stairs if st2 is not st and plan.has_room(st2.room)
                                  for g2 in [stair_geom(plan, st2, rules)] if g2.storey == g.storey + 1]) if len(plan.stairs) > 1 else None
            if others is not None and not others.is_empty and g.arrival.intersects(others):
                err("stair-arrival", st.id, "the top of this stair lands on the next stair's flight")

    # --- circulation ---------------------------------------------------------
    entrances = [d for d in plan.doors if d.room_b.lower() == OUTSIDE and d.kind == "door"]
    if not entrances:
        err("entrance", "plan", "no door to outside; add one with room_b='outside' and a side")
    allowed_from = set(rules.get("adjacency", {}).get("entrance_from", []))
    for d in entrances:
        if allowed_from and plan.has_room(d.room_a) and plan.room(d.room_a).type not in allowed_from and plan.room(d.room_a).type != "balcony":
            warn("entrance-room", d.id, f"the entrance opens from a {plan.room(d.room_a).type}; the rules prefer {sorted(allowed_from)}")

    graph: dict[str, set[str]] = {}
    for d in plan.doors:
        a, b = d.room_a.lower(), d.room_b.lower()
        graph.setdefault(a, set()).add(b)
        graph.setdefault(b, set()).add(a)
    for a, b in stair_links:
        graph.setdefault(a, set()).add(b)
        graph.setdefault(b, set()).add(a)
    seen, q = {OUTSIDE}, deque([OUTSIDE])
    while q:
        for n in graph.get(q.popleft(), ()):
            if n not in seen:
                seen.add(n)
                q.append(n)
    for r in plan.rooms:
        if r.name.lower() not in seen and entrances:
            err("reachable", r.name, "no route of doors, openings or stairs reaches this room from the entrance")

    return issues


def summarize(issues: list[Issue]) -> dict:
    errors = [asdict(i) for i in issues if i.severity == "error"]
    warnings = [asdict(i) for i in issues if i.severity == "warning"]
    return {
        "ok": not errors,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }


def wall_report(plan: Plan, rules: dict) -> list[dict]:
    return [
        {"orient": s.orient, "at": s.coord, "from": s.start, "to": s.end, "rooms": list(s.rooms), "thickness": wall_thickness(s, rules, plan)}
        for s in wall_segments(plan)
    ]
