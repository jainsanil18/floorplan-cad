"""Dimensions, worked out from the plan as chains: each chain is a row of points measured along one line, drawn as
a string of linked dimensions. The usual set for a working drawing:

- outside each face of the building (dimensions.sides), up to three strings, nearest first: openings (wall, window,
  wall along that face), walls (every wall meeting that face) and overall; and, where columns set out a grid, the
  grid string outermost on the sides with the grid's bubbles (N and E);
- inside: each room's clear width and depth (dimensions.internal_rooms), and where each door sits in an inside
  wall (dimensions.internal_openings), measured from the room's inside faces;
- the plan's own dimensions (add_dimension).

Points are on wall centrelines, as the title block says, except an opening's jambs and a room's inside faces. A
chain is laid out in plan mm; its offset from the building is worked out from paper sizes in the rules, so it
reads the same at any scale."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from shapely.geometry import Point

from .geometry2d import wall_geometry
from .model import OUTSIDE, Door, Plan, clear_rect, elevation, footprint, level_text, plinth, wall_segments, wall_thickness

log = logging.getLogger(__name__)

SIDES = ("S", "W", "N", "E")
STRINGS = ("openings", "walls", "overall")
EPS = 0.5


@dataclass
class Chain:
    """A row of dimensions: points along x (a horizontal chain, angle 0) or y (vertical, angle 90), each with the
    point the extension line starts from, and where the dimension line runs (y for horizontal, x for vertical)."""
    kind: str  # openings, walls, overall, grid, room, door, own
    angle: int  # 0: measures x; 90: measures y
    at: list[float]  # the measured positions along the chain, sorted
    line: float  # where the dimension line runs
    feet: list[float] = field(default_factory=list)  # where each extension line starts (same length as at)
    side: str | None = None
    pts: tuple | None = None  # an aligned dimension's two ends

    @property
    def spans(self) -> list[tuple[float, float]]:
        return [(a, b) for a, b in zip(self.at, self.at[1:]) if b - a > EPS]


def _uniq(vals) -> list[float]:
    out: list[float] = []
    for v in sorted(vals):
        if not out or v - out[-1] > EPS:
            out.append(round(v, 1))
    return out


def _cfg(rules: dict) -> dict:
    d = rules["dimensions"]
    return {
        "sides": [s.upper() for s in d.get("sides", SIDES)],
        "strings": [s for s in d.get("strings", STRINGS) if s in STRINGS],
        "grid": d.get("grid", True),
        "internal_rooms": d.get("internal_rooms", False),
        "internal_openings": d.get("internal_openings", True),
        "first": d["first_offset_mm"],
        "gap": d["row_gap_mm"],
    }


def _faces(plan: Plan, rules: dict):
    """Each outside wall run, with the side it faces: (side, seg, thickness)."""
    out = []
    for seg in wall_segments(plan):
        if not seg.exterior or seg.orient == "A":  # slanting walls get their own dimensions (slant_chains)
            continue
        room = plan.room(seg.rooms[0])
        mid = (seg.start + seg.end) / 2
        if seg.orient == "H":
            side = "N" if room.poly().buffer(0.1).contains(Point(mid, seg.coord - 1)) else "S"
        else:
            side = "E" if room.poly().buffer(0.1).contains(Point(seg.coord - 1, mid)) else "W"
        out.append((side, seg, wall_thickness(seg, rules, plan)))
    return out


def outside_chains(plan: Plan, rules: dict, grid: dict | None = None) -> dict[str, list[Chain]]:
    """The strings outside each face, nearest the building first, laid out at their paper offsets."""
    cfg = _cfg(rules)
    fp = footprint(plan)
    if not fp:
        return {}
    scale = rules["drawing"]["scale"]
    ext = rules["walls"]["exterior_mm"]
    x1, y1, x2, y2 = fp
    faces = _faces(plan, rules)
    segs = wall_segments(plan)
    geo = wall_geometry(plan, rules)
    out: dict[str, list[Chain]] = {}
    for side in cfg["sides"]:
        horiz = side in ("S", "N")
        mine = [(seg, t) for s, seg, t in faces if s == side]
        if not mine:
            continue
        sign = -1 if side in ("S", "W") else 1
        edge = {"S": y1, "N": y2, "W": x1, "E": x2}[side]

        def foot(pos, _mine=mine, _sign=sign, _edge=edge):
            """The outer face of this side's wall at pos, where an extension line starts."""
            for seg, t in _mine:
                if seg.start - EPS <= pos <= seg.end + EPS:
                    return seg.coord + _sign * t / 2
            return _edge + _sign * ext / 2

        walls = set()
        for seg, _ in mine:
            walls |= {seg.start, seg.end}
            for other in segs:  # walls running into this face
                if other.orient not in (seg.orient, "A") and seg.start - EPS <= other.coord <= seg.end + EPS and \
                        (abs(other.start - seg.coord) < EPS or abs(other.end - seg.coord) < EPS):
                    walls.add(other.coord)
        walls_at = _uniq(walls)
        jambs = set()
        for o in geo.openings:
            exterior = not isinstance(o.item, Door) or o.item.room_b.lower() == OUTSIDE
            if exterior and o.orient == ("H" if horiz else "V") and any(abs(o.coord - seg.coord) < EPS and seg.start - EPS <= o.start <= seg.end + EPS for seg, _ in mine):
                jambs |= {o.start, o.end}
        strings = []
        for kind in cfg["strings"]:
            if kind == "openings":
                at = _uniq(walls | jambs) if jambs else []
            elif kind == "walls":
                at = walls_at if len(walls_at) > 2 else []
            else:
                lo, hi = (x1, x2) if horiz else (y1, y2)
                at = [lo, hi]
            if len(at) >= 2 and not any(c.at == at for c in strings):
                strings.append(Chain(kind, 0 if horiz else 90, at, 0.0, [foot(a) for a in at], side))
        if cfg["grid"] and grid and side in ("N", "E"):
            g = _uniq(v for _, v in grid["x" if horiz else "y"])
            if len(g) >= 2:
                strings.append(Chain("grid", 0 if horiz else 90, g, 0.0, [foot(a) for a in g], side))
        for k, c in enumerate(strings):
            off = ext / 2 + (cfg["first"] + k * cfg["gap"]) * scale
            c.line = edge + sign * off
        if strings:
            out[side] = strings
    return out


def slant_chains(plan: Plan, rules: dict) -> list[Chain]:
    """Outside walls that aren't square to the grid: an aligned dimension along each slanting wall, outside it,
    and the radius of each curved one (kind 'radius': pts = (centre, (radius, angle of the leader)))."""
    import math

    from shapely.ops import unary_union


    out: list[Chain] = []
    scale = rules["drawing"]["scale"]
    ext = rules["walls"]["exterior_mm"]
    first = _cfg(rules)["first"] * scale
    for r in plan.rooms:
        if not r.outline:
            continue
        others = unary_union([o.poly() for o in plan.rooms if o is not r and o.storey == r.storey])
        for k, facets in r.walls().items():
            (p, _), (_, q) = facets[0], facets[-1]
            mx, my = (facets[len(facets) // 2][0][0] + facets[len(facets) // 2][1][0]) / 2, (facets[len(facets) // 2][0][1] + facets[len(facets) // 2][1][1]) / 2
            fx, fy = facets[len(facets) // 2][1][0] - facets[len(facets) // 2][0][0], facets[len(facets) // 2][1][1] - facets[len(facets) // 2][0][1]
            fl = math.hypot(fx, fy) or 1.0
            ox, oy = fy / fl, -fx / fl  # outward: right of anticlockwise travel
            if not others.is_empty and others.buffer(EPS).contains(Point(mx + ox * 50, my + oy * 50)):
                continue  # an inside wall
            if len(facets) == 1:
                if abs(fx) < EPS or abs(fy) < EPS:
                    continue  # square to the grid: the strings round the building have it
                out.append(Chain("slant", -1, [0.0, fl], -(ext / 2 + first), [], None, (p, q)))
            else:
                b = float(r.outline[k][2])
                theta = 4 * math.atan(b)
                chord = math.dist(p, q)
                rad = chord / (2 * abs(math.sin(theta / 2)))
                cx, cy = mx - ox * rad, my - oy * rad  # the centre is inward of the arc's middle by its radius
                out.append(Chain("radius", -2, [0.0, rad], 0.0, [], None, ((cx, cy), (rad, math.degrees(math.atan2(oy, ox))))))
    return out


def reach(rules: dict, chains: dict[str, list[Chain]], side: str) -> float:
    """How far past the building's centreline edge on a side its dimensions go, mm, text included."""
    scale = rules["drawing"]["scale"]
    ext = rules["walls"]["exterior_mm"]
    n = len(chains.get(side, []))
    if not n:
        return ext / 2
    cfg = _cfg(rules)
    return ext / 2 + (cfg["first"] + (n - 1) * cfg["gap"] + rules["dimensions"]["text_height_mm"] * 1.8) * scale


def max_reach(rules: dict) -> float:
    """The most any side's dimensions can reach: every string plus the grid."""
    scale = rules["drawing"]["scale"]
    cfg = _cfg(rules)
    n = len(cfg["strings"]) + (1 if cfg["grid"] else 0)
    return rules["walls"]["exterior_mm"] / 2 + (cfg["first"] + max(n - 1, 0) * cfg["gap"] + rules["dimensions"]["text_height_mm"] * 1.8) * scale


def inside_chains(plan: Plan, rules: dict) -> list[Chain]:
    """Room clear sizes and door positions, inside the rooms."""
    cfg = _cfg(rules)
    scale = rules["drawing"]["scale"]
    inset = 6 * scale
    out: list[Chain] = []
    if cfg["internal_rooms"]:
        for r in plan.rooms:
            if r.parts:
                continue  # an L or T room's clear sizes are on its label
            cx1, cy1, cx2, cy2 = clear_rect(plan, r, rules)
            if min(cx2 - cx1, cy2 - cy1) < 2 * inset + 600:
                continue
            out.append(Chain("room", 0, [cx1, cx2], cy2 - inset, [cy2, cy2]))
            out.append(Chain("room", 90, [cy1, cy2], cx1 + inset, [cx1, cx1]))
    if cfg["internal_openings"]:  # each door set out from the nearer inside face of its room (its width is in the schedule)
        geo = wall_geometry(plan, rules)
        near = 3 * scale
        for o in geo.openings:
            d = o.item
            if not isinstance(d, Door) or d.room_b.lower() == OUTSIDE or not plan.has_room(d.room_a) or not plan.has_room(d.room_b):
                continue
            swing = (d.swing_into or d.room_a).lower()
            room = plan.room(d.room_b if swing == d.room_a.lower() else d.room_a)  # the side the leaf doesn't swing into
            if room.parts:
                continue
            cx1, cy1, cx2, cy2 = clear_rect(plan, room, rules)
            t = geo.thickness[o.id]
            lo, hi = (cx1, cx2) if o.orient == "H" else (cy1, cy2)
            mid = (cy1 + cy2) / 2 if o.orient == "H" else (cx1 + cx2) / 2
            into = 1 if mid > o.coord else -1
            face = o.coord + into * t / 2
            a, b = (lo, o.start) if o.start - lo <= hi - o.end else (o.end, hi)
            if b - a < EPS or not (lo - EPS <= o.start and o.end <= hi + EPS):
                continue
            out.append(Chain("door", 0 if o.orient == "H" else 90, [a, b], face + into * near, [face, face]))
    return out


def resolve(plan: Plan, rules: dict, ref, storey: int = 0) -> tuple[float | None, float | None]:
    """A dimension's end as (x, y): a point, or what a reference names now. A grid line fixes one coordinate only
    (None for the other)."""
    if isinstance(ref, (list, tuple)):
        if len(ref) != 2:
            raise ValueError("a point is [x, y] in plan mm")
        return float(ref[0]), float(ref[1])
    name = str(ref).strip()
    if name.lower().startswith("grid:"):
        from .elements.point import grid_lines

        label = name[5:].strip().upper()
        grid = grid_lines(plan, rules)
        for lab, x in grid["x"]:
            if lab == label:
                return x, None
        for lab, y in grid["y"]:
            if lab == label:
                return None, y
        raise ValueError(f"no grid line {label!r}; the grid has {[g[0] for g in grid['x'] + grid['y']] or 'no lines (place columns first)'}")
    item, _, end = name.partition(".")
    for e in plan.elements:
        if e.id.lower() == item.lower():
            return e.x, e.y
    from .model import storey_plan

    geo = wall_geometry(storey_plan(plan, storey), rules)
    for o in geo.openings:
        if o.id.lower() == item.lower():
            pos = {"start": o.start, "end": o.end, "": (o.start + o.end) / 2}.get(end.lower())
            if pos is None:
                raise ValueError(f"{name}: an opening's end is .start or .end")
            return (pos, o.coord) if o.orient == "H" else (o.coord, pos)
    raise ValueError(f"{name!r} is not a point [x, y], an element, a door or window on this storey, or grid:<label>")


def own_ends(plan: Plan, rules: dict, d) -> tuple[tuple[float, float], tuple[float, float]]:
    (ax, ay), (bx, by) = resolve(plan, rules, d.a, d.storey), resolve(plan, rules, d.b, d.storey)
    ax = bx if ax is None else ax  # a grid line meets the other end's line
    ay = by if ay is None else ay
    bx = ax if bx is None else bx
    by = ay if by is None else by
    if ax is None or ay is None:
        raise ValueError("two grid lines of the same direction: give one end as a point or an item")
    return (ax, ay), (bx, by)


def own_chains(plan: Plan, rules: dict, storey: int) -> list[Chain]:
    """The plan's own dimensions (add_dimension) on this storey; one whose ends no longer exist is skipped (the
    check reports it)."""
    out = []
    for d in getattr(plan, "dimensions", []):
        if d.storey != storey:
            continue
        try:
            (ax, ay), (bx, by) = own_ends(plan, rules, d)
        except ValueError:
            continue
        if d.along == "x":
            lo, hi = sorted([(ax, ay), (bx, by)])
            out.append(Chain("own", 0, [lo[0], hi[0]], ay + d.offset, [lo[1], hi[1]], "N" if d.offset >= 0 else "S"))
        elif d.along == "y":
            lo, hi = sorted([(ay, ax), (by, bx)])
            out.append(Chain("own", 90, [lo[0], hi[0]], ax + d.offset, [lo[1], hi[1]], "E" if d.offset >= 0 else "W"))
        else:
            c = Chain("own", -1, [0.0, 1.0], d.offset, [], None)
            c.pts = ((ax, ay), (bx, by))
            out.append(c)
    return out


def level_tags(plan: Plan, whole: Plan, rules: dict, storey: int) -> list[tuple[float, float, str]]:
    """Where to write the levels on a storey's plan: (x, y, text). The floor's level in the room with the entrance
    (else the largest room), at its south-west inside corner; and on the ground floor with a plinth, the ground's
    level just outside the entrance."""
    if not plan.rooms:
        return []
    scale = rules["drawing"]["scale"]
    E = elevation(whole, rules, storey)
    entrance = next((d for d in plan.doors if d.room_b.lower() == OUTSIDE and plan.has_room(d.room_a)), None)
    room = plan.room(entrance.room_a) if entrance else max(plan.rooms, key=lambda r: r.w * r.h)
    cx1, cy1, _, _ = clear_rect(plan, room, rules) if not room.parts else (*room.bounds()[:2], 0, 0)
    out = [(cx1 + 4 * scale, cy1 + 4 * scale, f"FFL {level_text(E)}")]
    gl = plinth(rules)
    if storey == 0 and gl and entrance is not None:
        geo = wall_geometry(plan, rules)
        o = next((o for o in geo.openings if o.id == entrance.id), None)
        if o is not None:
            mid = (o.start + o.end) / 2
            t = geo.thickness[o.id]
            r = room.poly()
            if o.orient == "H":
                sign = -1 if r.buffer(0.1).contains(Point(mid, o.coord + 1)) else 1
                out.append((mid + (o.end - o.start) / 2 + 6 * scale, o.coord + sign * (t / 2 + 5 * scale), f"GL {level_text(-gl)}"))
            else:
                sign = -1 if r.buffer(0.1).contains(Point(o.coord + 1, mid)) else 1
                out.append((o.coord + sign * (t / 2 + 9 * scale), mid + (o.end - o.start) / 2 + 3 * scale, f"GL {level_text(-gl)}"))
    return out
