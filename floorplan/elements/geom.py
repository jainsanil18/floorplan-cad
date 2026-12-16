"""Where every element is and what it is made of, worked out once for the drawings, the 3D model, IFC and the checks.

geoms(plan, rules, storey) gives one ElementGeom per element of that storey whose kind is known:
- poly:   its outline on plan (None for symbols), in plan mm;
- lines:  extra plan strokes (a symbol's, a shaft's cross), each [(x, y), ...];
- solids: what it is built of in 3D, (shape, z0, z1) with z in mm above the storey's floor;
- level:  an area that drops or raises the floor: (shape, offset);
- void:   an area that cuts the floors and slabs above it (a shaft), up to storey void_to.
A wall element whose door or window is gone, or a line whose end columns are gone, gives no geometry: the checks
report it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

import numpy as np

from ..lines import band, frame
from ..model import (
    INSIDE, Element, Plan, Window, all_openings, clear_poly, door_height, elevation, floor_to_floor, plinth, side_thickness,
    storey_count, storey_plan, wall_height, window_span,
)
from .kinds import kind_info

OUTWARD = {"N": (0, 1), "S": (0, -1), "E": (1, 0), "W": (-1, 0)}  # from a room's side, pointing away from the room
RAIL_POST_MM = 1200  # railing posts at most this far apart


@dataclass
class ElementGeom:
    el: Element
    info: dict
    poly: Polygon | None = None
    lines: list = field(default_factory=list)
    solids: list = field(default_factory=list)
    level: tuple | None = None
    void: Polygon | None = None
    void_to: int = 0
    texts: list = field(default_factory=list)  # (x, y, text, height mm)
    meshes: list = field(default_factory=list)  # solids that aren't upright prisms (a ramp), z above the storey floor
    slope: float | None = None  # a ramp: rise over run
    length: float = 0.0  # a wall or line element's run, mm
    problem: str | None = None  # why it could not be placed

    @property
    def dashed(self) -> bool:
        return self.info["plan"] == "dashed"


def heights(plan: Plan, rules: dict, s: int) -> tuple[float, float]:
    """(wall height, height up to the floor above) of a storey; the top storey has no floor above, so both are
    its wall height."""
    h = wall_height(plan, rules, s)
    return h, (floor_to_floor(plan, rules, s) if s + 1 < storey_count(plan) else h)


def element_at(plan: Plan, eid: str) -> Element | None:
    return next((e for e in plan.elements if e.id.lower() == str(eid).lower()), None)


# ---- per bucket -----------------------------------------------------------------------------------------------

def _point(g: ElementGeom, H: float, up: float) -> None:
    from .point import footprint

    el, info = g.el, g.info
    g.poly = footprint(el, info)
    z0 = float(info["z"])
    h = el.h or info["h"]
    g.solids.append((g.poly, z0, z0 + float(h) if h else up))


class _Line:
    """A wall line for an element on a room's side (lines.py: orient, coord, angle)."""

    def __init__(self, orient: str, coord: float, angle: float = 0.0):
        self.orient, self.coord, self.angle = orient, coord, angle


def _wall_host(sub: Plan, rules: dict, el: Element, info: dict):
    """(wall line, start, end along it, outward: +1 or -1 along the line's n, wall thickness, z of the reference)
    for a wall element: a chajja or a sill over a door or window, or one along a room's side."""
    if el.over:
        ops, _ = all_openings(sub)
        pcs = [o for o in ops if o.id.lower() == el.over.lower()]
        if not pcs:
            raise ValueError(f"no door or window {el.over!r} on this storey")
        o = pcs[len(pcs) // 2]  # round a curve: on its middle pane
        item = o.item
        room = sub.room(item.room if isinstance(item, Window) else item.room_a)
        sd = item.side if item.side and item.side.upper() in OUTWARD and not room.outline else "N"
        t = side_thickness(sub, room, sd, rules) or rules["walls"]["exterior_mm"]
        over = float(info["overhang"])
        mid = (o.start + o.end) / 2
        length = float(el.length) if el.length else sum(p.end - p.start for p in pcs) + 2 * over
        if isinstance(item, Window):
            sill, head = window_span(item, rules)
        else:
            sill, head = 0.0, door_height(item, rules)
        ref = {"floor": 0.0, "head": head, "sill": sill}[info["z_ref"]]
        return o, mid - length / 2, mid + length / 2, -o.into, t, ref  # outward: away from the room
    if not el.room or not el.side:
        raise ValueError("a wall element needs over (a door or window id) or room and side")
    room = sub.room(el.room)
    side = el.side.upper()
    if room.outline:
        from ..lines import classify
        from ..model import _outline_wall

        facets = _outline_wall(room, side)
        p, q = facets[len(facets) // 2]
        o, ang, c, sp, sq = classify(p, q)
        line, a, b = _Line(o, c, ang), min(sp, sq), max(sp, sq)
        (_, _), (nx, ny) = frame(o, ang)
        out = -1 if (-(q[1] - p[1])) * nx + (q[0] - p[0]) * ny > 0 else 1  # the room is on the left of p -> q
    else:
        o, c, a, b = room.edge(side, el.part)
        line, out = _Line(o, c), -INSIDE[side]
    t = side_thickness(sub, room, side if side in OUTWARD else "N", rules) or rules["walls"]["exterior_mm"]
    full = b - a
    length = min(float(el.length), full) if el.length else full
    mid = a + full * float(el.position)
    mid = min(max(mid, a + length / 2), b - length / 2)
    ref = {"floor": 0.0, "head": float(rules["model3d"]["door_height_mm"]),  # no opening: the usual door head and sill
           "sill": float(rules["model3d"]["window_sill_mm"])}[info["z_ref"]]
    return line, mid - length / 2, mid + length / 2, out, t, ref


def _wall(g: ElementGeom, sub: Plan, rules: dict) -> None:
    el, info = g.el, g.info
    line, a, b, out, t, ref = _wall_host(sub, rules, el, info)
    sign = 1 if info["face"] == "outside" else -1
    near = sign * out * t / 2
    far = near + sign * out * float(el.d or info["d"])
    g.poly = band(line, a, b, near, far)
    z0 = ref + float(info["z"])
    g.solids.append((g.poly, z0, z0 + float(el.h or info["h"])))
    g.length = b - a


def _area_region(sub: Plan, rules: dict, el: Element, info: dict | None = None):
    if not el.rect and not el.room and info and (el.w or info.get("w")) and (el.d or info.get("d")):
        w, d = float(el.w or info["w"]), float(el.d or info["d"])  # placed by its centre, at its usual size
        return box(el.x - w / 2, el.y - d / 2, el.x + w / 2, el.y + d / 2)
    if el.rect:
        x, y, w, h = (float(v) for v in el.rect)
        if w <= 0 or h <= 0:
            raise ValueError("rect is [x, y, width, depth] with width and depth above 0")
        return box(x, y, x + w, y + h)
    if el.room == "*":
        ext = rules["walls"]["exterior_mm"]
        return unary_union([r.poly() for r in sub.rooms]).buffer(ext / 2, join_style="mitre")
    if el.room:
        return clear_poly(sub, sub.room(el.room), rules)
    raise ValueError("an area element needs room (a room's name, or '*' for the whole storey) or rect [x, y, w, h]")


def _area(g: ElementGeom, sub: Plan, rules: dict, H: float, n: int, plan: Plan | None = None) -> None:
    el, info = g.el, g.info
    region = _area_region(sub, rules, el, info)
    g.poly = region
    mode = info["mode"]
    if mode == "ramp":
        _ramp(g, sub, rules, region)
        return
    if mode == "lift":
        _lift(g, plan or sub, rules, region, n)
        return
    if mode == "level":
        off = float(el.h if el.h is not None else info["offset"])  # h on an element: its own offset
        g.level = (region, off)
        if off > 0:
            g.solids.append((region, 0.0, off))
    elif mode == "void":
        g.void = region
        g.void_to = n - 1 if el.to_storey is None else int(el.to_storey)
        x1, y1, x2, y2 = region.bounds
        g.lines += [[(x1, y1), (x2, y2)], [(x1, y2), (x2, y1)]]  # the usual cross through a shaft
    else:
        z0 = (H if info["z_ref"] == "top" else 0.0) + float(info["z"])
        g.solids.append((region, z0, z0 + float(el.h or info["h"])))


UPHILL = {"N": (0, 1), "S": (0, -1), "E": (1, 0), "W": (-1, 0)}


def _ramp(g: ElementGeom, sub: Plan, rules: dict, region) -> None:
    """A ramp: its top slopes up towards its side (the high end), from z_low to the floor (or by offset). Without a
    side, the high end is the end nearest the building."""
    import trimesh

    el, info = g.el, g.info
    low = (-plinth(rules) if info["z_ref"] == "ground" and el.storey == 0 else 0.0) + float(info["z"])
    rise = float(el.h) if el.h else float(info["offset"]) or -low
    if rise <= 0:
        raise ValueError("it has nothing to climb: on the ground floor with no plinth, give its rise (height)")
    side = (el.side or "").upper()
    x1, y1, x2, y2 = region.bounds
    if side not in UPHILL:
        rooms = unary_union([r.poly() for r in sub.rooms]) if sub.rooms else None
        ends = {"N": Point((x1 + x2) / 2, y2), "S": Point((x1 + x2) / 2, y1), "E": Point(x2, (y1 + y2) / 2), "W": Point(x1, (y1 + y2) / 2)}
        side = min(ends, key=lambda k: ends[k].distance(rooms)) if rooms is not None else "N"
    ux, uy = UPHILL[side]
    lo_c = (x1 if ux > 0 else x2) if ux else (y1 if uy > 0 else y2)
    run = (x2 - x1) if ux else (y2 - y1)
    g.slope = rise / run
    mesh = trimesh.creation.extrude_polygon(region, 1.0)
    v = mesh.vertices.copy()
    t = np.clip(((v[:, 0] - lo_c) * ux if ux else (v[:, 1] - lo_c) * uy) / run, 0, 1)
    kerb = min(15.0, rise / 2)
    v[:, 2] = np.where(v[:, 2] > 0.5, low + kerb + (rise - kerb) * t, low)
    mesh.vertices = v
    g.meshes.append(mesh)
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    half = run * 0.35
    a, b = (cx - ux * half, cy - uy * half), (cx + ux * half, cy + uy * half)
    head = min(300.0, run / 6)
    px, py = -uy, ux
    g.lines += [[a, b], [(b[0] - ux * head + px * head / 2, b[1] - uy * head + py * head / 2), b,
                         (b[0] - ux * head - px * head / 2, b[1] - uy * head - py * head / 2)]]
    g.texts.append((a[0] - ux * 350, a[1] - uy * 350, f"RAMP 1:{1 / g.slope:.0f}", 180.0))  # past its low end


def _lift(g: ElementGeom, plan: Plan, rules: dict, region, n: int) -> None:
    """A lift: its shaft (a hole through the floors above, to the top storey), walls round it from this floor to the
    overrun above the top, a landing door on its side at every storey, and the car drawn on plan."""
    el, info = g.el, g.info
    top = n - 1 if el.to_storey is None else int(el.to_storey)
    g.void, g.void_to = region, top
    t = float(info["wall_mm"])
    E0 = elevation(plan, rules, el.storey)
    side = (el.side or "S").upper()
    x1, y1, x2, y2 = region.bounds
    ux, uy = UPHILL.get(side, (0, -1))
    door_w = min(900.0, ((x2 - x1) if uy else (y2 - y1)) - 200)
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    if uy:
        door = box(cx - door_w / 2, (y1 - t - 1) if uy < 0 else y2 - 1, cx + door_w / 2, (y1 + 1) if uy < 0 else y2 + t + 1)
    else:
        door = box((x1 - t - 1) if ux < 0 else x2 - 1, cy - door_w / 2, (x1 + 1) if ux < 0 else x2 + t + 1, cy + door_w / 2)
    ring = region.buffer(t, join_style="mitre").difference(region) if t else None
    dh = float(rules["model3d"]["door_height_mm"])
    for s in range(el.storey, top + 1):
        z = elevation(plan, rules, s) - E0
        h = floor_to_floor(plan, rules, s) if s < top else wall_height(plan, rules, s) + float(info["overrun_mm"])
        if ring is not None:
            g.solids.append((ring.difference(door), z, z + dh))
            g.solids.append((ring, z + dh, z + h))
    car = region.buffer(-100, join_style="mitre")
    if not car.is_empty:
        cx1, cy1, cx2, cy2 = car.bounds
        g.lines += [list(car.exterior.coords), [(cx1, cy1), (cx2, cy2)], [(cx1, cy2), (cx2, cy1)]]
    if ring is not None:
        g.lines += [list(p.exterior.coords) for p in getattr(ring.difference(door), "geoms", [ring.difference(door)])]
    g.texts.append((cx, cy, "LIFT", 200.0))


def line_path(plan: Plan, el: Element) -> list[tuple[float, float]]:
    if el.ends:
        pts = []
        for eid in el.ends:
            e = element_at(plan, eid)
            if e is None:
                raise ValueError(f"its end {eid!r} is gone")
            pts.append((e.x, e.y))
        return pts
    if el.path and len(el.path) >= 2:
        return [(float(p[0]), float(p[1])) for p in el.path]
    raise ValueError("a line element needs path [[x, y], ...] or ends [id, id]")


def _line(g: ElementGeom, plan: Plan, rules: dict, H: float, up: float) -> None:
    el, info = g.el, g.info
    pts = line_path(plan, el)
    ln = LineString(pts)
    w = float(el.w or info["w"])
    h = float(el.h or info["h"])
    g.poly = ln.buffer(w / 2, cap_style="flat", join_style="mitre")
    g.length = ln.length
    if info["z_ref"] == "soffit":
        z0 = H - h + float(info["z"])
    elif info["z_ref"] == "top":
        z0 = H + float(info["z"])
    else:
        z0 = float(info["z"])
    if info["style"] == "rail":
        g.solids.append((ln.buffer(w / 2, cap_style="flat", join_style="mitre"), z0 + h - 50, z0 + h))  # top rail
        for a, b in zip(pts, pts[1:]):
            seg = LineString([a, b])
            k = max(1, math.ceil(seg.length / RAIL_POST_MM))
            for i in range(k + 1):
                p = seg.interpolate(seg.length * i / k)
                g.solids.append((box(p.x - w / 2, p.y - w / 2, p.x + w / 2, p.y + w / 2), z0, z0 + h - 50))
    else:
        g.solids.append((g.poly, z0, z0 + h))


def _symbol(g: ElementGeom) -> None:
    el, info = g.el, g.info
    size = float(el.w or info["size"])
    ang = math.radians(el.rotation or 0)
    ca, sa = math.cos(ang), math.sin(ang)

    def at(u, v):
        return (el.x + (u * ca - v * sa) * size, el.y + (u * sa + v * ca) * size)

    g.lines += [[at(u, v) for u, v in s] for s in info["strokes"]]
    for u, v, r in info["circles"]:
        cx, cy = at(u, v)
        ring = list(Point(cx, cy).buffer(r * size, quad_segs=12).exterior.coords)
        g.lines.append(ring)
    if info["text"]:
        tx, ty = at(0, 0.72)
        g.texts.append((tx, ty, info["text"], size * 0.3))


# ---- all of a storey ---------------------------------------------------------------------------------------------

def geoms(plan: Plan, rules: dict, storey: int) -> list[ElementGeom]:
    """Every placeable element of one storey (plan: the whole plan)."""
    sub = storey_plan(plan, storey)
    n = storey_count(plan)
    H, up = heights(plan, rules, storey)
    out = []
    for el in plan.elements:
        if el.storey != storey:
            continue
        try:
            info = kind_info(el.kind, rules)
        except ValueError:
            continue
        g = ElementGeom(el, info)
        try:
            b = info["bucket"]
            if b == "point":
                _point(g, H, up)
            elif b == "wall":
                _wall(g, sub, rules)
            elif b == "area":
                _area(g, sub, rules, H, n, plan)
            elif b == "line":
                _line(g, plan, rules, H, up)
            else:
                _symbol(g)
        except (KeyError, ValueError, TypeError, IndexError) as e:
            g.problem = str(e.args[0] if e.args else e)
            g.poly, g.solids, g.lines, g.level, g.void, g.meshes = None, [], [], None, None, []
        out.append(g)
    return out


def placed(gs: list[ElementGeom]) -> list[ElementGeom]:
    return [g for g in gs if g.problem is None]


def joined(gs: list[ElementGeom]):
    """The point footprints that join the walls (one outline with them), as one shape, or None."""
    ps = [g.poly for g in gs if g.problem is None and g.info["bucket"] == "point" and g.info.get("joins_walls")]
    return unary_union(ps) if ps else None


def element_voids(plan: Plan, rules: dict, storey: int) -> list[Polygon]:
    """Holes in this storey's floor and the slab under it from shafts on storeys below that reach this one."""
    out = []
    for s in range(storey):
        for g in geoms(plan, rules, s):
            if g.void is not None and g.void_to >= storey:
                out.append(g.void)
    return out


def levels(gs: list[ElementGeom]) -> list[tuple[Polygon, float]]:
    return [g.level for g in gs if g.level is not None]
