"""Stair geometry, worked out from the rules and the staircase room it sits in.

The stair fills its room's clear (inside-wall) rectangle. Steps are laid out in a local frame:
`a` runs the way you walk up the first flight (from the room's start edge), `b` runs across it
from the right-hand wall to the left-hand wall. The bottom landing comes first, at a < landing depth.

Shapes:
  straight  one flight along the left or right wall (`side`)
  U         dog-leg: up one flight, half landing, back up the second flight beside it (`side` = turn)
  L         quarter landing at the far corner, second flight along the far wall (`side` = turn)
  spiral    round a central column, filling the room's clear square; `side` = which way it turns, direction =
            the way you walk onto the first tread

U and L stairs can turn on winders instead of a landing (`winders`): tapered steps fanning out from the inside
corner, three for a quarter turn, six for a half turn. Each is a riser, so the stair is shorter than with a landing.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from shapely.geometry import LineString, Point, Polygon, box
from shapely.geometry.polygon import orient as ccw
from shapely.ops import unary_union

from .model import Plan, Stair, clear_rect, floor_to_floor

RAIL_INSET = 50  # handrail line sits this far in from the open edge of its flight

SHAPES = ("straight", "U", "L", "spiral")
COLUMN_MM = 100  # a spiral stair's central column, radius
TREAD_MM = 50  # a spiral stair's tread thickness (they are plates on the column, not a solid block)


@dataclass
class Step:
    poly: Polygon  # plan outline, world mm
    z: float  # top of the step above its storey's floor, mm
    landing: bool = False


@dataclass
class StairGeom:
    stair: Stair
    storey: int
    floor_to_floor: float
    risers: int
    riser: float
    tread: float
    width: float
    landing: float
    flights: list[int]  # risers per flight
    steps: list[Step]  # treads and landings, bottom to top
    footprint: Polygon  # flights + mid landings: the hole in the floor above
    pieces: list[Polygon]  # footprint as axis-aligned rectangles (for IFC openings)
    bottom: Polygon  # landing in front of the first step
    arrival: Polygon  # where you step off at the top, on the floor above
    walk: list[tuple[float, float]]  # walking line, bottom to top
    rails: list[tuple[tuple[float, float, float], tuple[float, float, float]]] = field(default_factory=list)
    # top of the handrail, z above the storey floor at both ends; balusters and newel posts hang off it
    need: tuple[float, float] = (0, 0)  # clear length x width the shape needs
    have: tuple[float, float] = (0, 0)  # clear length x width the room has

    clear: Polygon | None = None  # the staircase room's clear rectangle
    solid: str = "grid"  # how it is built in 3D: grid (rectangular steps, a height field), steps (any outline,
    # a solid stepped block) or treads (a spiral: plates round a column)
    column: Polygon | None = None  # a spiral stair's central column
    centre: tuple[float, float] | None = None  # a spiral stair's centre
    headroom: float | None = None  # a spiral: from a tread up to the underside of the one a full turn above

    def balusters(self) -> list[tuple[float, float, float, float]]:
        """Balusters (x, y, z_bottom, z_top): one per tread, from the tread up to the handrail above it."""
        if self.solid == "treads":  # a spiral: one at the outer end of every tread, under the rail
            out = []
            for k, ((px, py, pz), (qx, qy, qz)) in enumerate(self.rails):
                out.append((px, py, (k + 1) * self.riser, pz))
            return out
        out = []
        for (px, py, pz), (qx, qy, qz) in self.rails:
            d = np.array([qx - px, qy - py])
            L2 = float(d @ d) or 1.0
            for st in self.steps:
                if st.landing:
                    continue
                c = st.poly.centroid
                t = float(np.array([c.x - px, c.y - py]) @ d) / L2
                x, y = px + d[0] * t, py + d[1] * t
                if -0.02 <= t <= 1.02 and math.hypot(c.x - x, c.y - y) < self.width / 2:
                    out.append((x, y, st.z, pz + (qz - pz) * min(max(t, 0), 1)))
        return out

    def newels(self) -> list[tuple[float, float, float, float]]:
        """Newel posts (x, y, z_bottom, z_top) at both ends of every handrail."""
        H = self.rails[0][0][2] - self.riser if self.rails else 0  # handrail height above the first tread
        if self.solid == "treads" and self.rails:  # a spiral's rail is one helix: posts at its two ends only
            ends = [self.rails[0][0], self.rails[-1][1]]
            return [(x, y, z - H, z + 60) for (x, y, z) in ends]
        return [(x, y, z - H, z + 60) for seg in self.rails for (x, y, z) in seg]

    def guard(self) -> list[tuple[tuple[float, float], tuple[float, float]]]:
        """Guard rail lines round the stairwell on the floor above: every edge of the hole that is not
        against a wall of the staircase room and not where you step off the top of the stair."""
        keep_out = self.clear.exterior.buffer(2).union(self.arrival.buffer(2))
        lines = self.footprint.boundary.difference(keep_out)
        segs = []
        for ln in getattr(lines, "geoms", [lines]):
            if ln.is_empty or ln.length < 50:
                continue
            pts = list(ln.coords)
            segs += [(pts[k], pts[k + 1]) for k in range(len(pts) - 1)]
        return segs

    def height_grid(self, cap: float | None = None) -> tuple[list[float], list[float], np.ndarray]:
        """The stair as a height field over the plan: grid lines xs, ys and the step height of each cell
        (0 = no stair). One solid with no faces inside it, which renders and clips cleanly."""
        xs = sorted({round(v, 3) for st in self.steps for v in st.poly.bounds[0::2]})
        ys = sorted({round(v, 3) for st in self.steps for v in st.poly.bounds[1::2]})
        h = np.zeros((len(xs) - 1, len(ys) - 1))
        for st in self.steps:
            x1, y1, x2, y2 = st.poly.bounds
            i0, i1 = xs.index(round(x1, 3)), xs.index(round(x2, 3))
            j0, j1 = ys.index(round(y1, 3)), ys.index(round(y2, 3))
            h[i0:i1, j0:j1] = np.maximum(h[i0:i1, j0:j1], st.z)
        if cap is not None:
            h = np.minimum(h, cap)
        return xs, ys, h

    @property
    def fits(self) -> bool:
        return self.need[0] <= self.have[0] + 0.5 and self.need[1] <= self.have[1] + 0.5

    @property
    def comfort(self) -> float:
        return 2 * self.riser + self.tread

    def summary(self) -> dict:
        return {
            "id": self.stair.id, "room": self.stair.room, "shape": self.stair.shape, "direction": self.stair.direction,
            "side": self.stair.side, "risers": self.risers, "riser_mm": round(self.riser, 1), "tread_mm": self.tread,
            "width_mm": self.width, "flights": self.flights, "step_formula_mm": round(self.comfort),
            "needs_clear_mm": [round(v) for v in self.need], "room_clear_mm": [round(v) for v in self.have], "fits": self.fits,
            **({"winders": True} if self.solid == "steps" else {}),
            **({"headroom_mm": round(self.headroom)} if self.headroom is not None else {}),
        }


def stair_geom(plan: Plan, stair: Stair, rules: dict) -> StairGeom:
    cfg = rules["stairs"]
    room = plan.room(stair.room)
    shape = {"u": "U", "l": "L", "straight": "straight", "spiral": "spiral"}.get(stair.shape.lower())
    if shape is None:
        raise ValueError(f"stair shape must be one of {SHAPES}")
    side = stair.side.lower()
    if side not in ("left", "right"):
        raise ValueError("stair side must be 'left' or 'right'")
    ftf = floor_to_floor(plan, rules, room.storey)
    w = float(stair.width or cfg["default_width_mm"])
    t = float(stair.tread or cfg["default_tread_mm"])
    n = max(2, math.ceil(ftf / cfg["max_riser_mm"] - 1e-9))
    r = ftf / n
    D = max(w, float(cfg["min_landing_mm"]))
    a0 = D if stair.start is None else max(0.0, float(stair.start))  # bottom landing (a drawing may start the steps nearer)

    x1, y1, x2, y2 = clear_rect(plan, room, rules)
    if shape == "spiral":
        return _spiral(plan, stair, rules, room, ftf, n, r, (x1, y1, x2, y2))
    winders = bool(getattr(stair, "winders", False)) and shape in ("U", "L")
    frames = {  # origin = start edge, right-hand corner; u = up the first flight; v = to the left
        "N": ((x2, y1), (0, 1), (-1, 0), y2 - y1, x2 - x1),
        "S": ((x1, y2), (0, -1), (1, 0), y2 - y1, x2 - x1),
        "E": ((x1, y1), (1, 0), (0, 1), x2 - x1, y2 - y1),
        "W": ((x2, y2), (-1, 0), (0, -1), x2 - x1, y2 - y1),
    }
    d = stair.direction.upper()
    if d not in frames:
        raise ValueError("stair direction must be N, S, E or W")
    (ox, oy), (ux, uy), (vx, vy), L, Wd = frames[d]
    mirror = side == "right"  # U/L laid out for a left turn, then mirrored

    def B(b: float) -> float:
        return Wd - b if mirror else b

    def P(a: float, b: float) -> tuple[float, float]:
        b = B(b)
        return (ox + a * ux + b * vx, oy + a * uy + b * vy)

    def rect(a_lo: float, a_hi: float, b_lo: float, b_hi: float) -> Polygon:
        pts = [P(a_lo, b_lo), P(a_hi, b_lo), P(a_hi, b_hi), P(a_lo, b_hi)]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return box(min(xs), min(ys), max(xs), max(ys))

    def P3(a: float, b: float, z: float) -> tuple[float, float, float]:
        return (*P(a, b), z)

    def fan(pivot: tuple[float, float], region: Polygon, k: int, a_from: float, a_to: float) -> list[Polygon]:
        """k winders: the region split by rays from the pivot, in local (a, b), each mapped to plan."""
        out = []
        R = 10 * (w + D)
        for i in range(k):
            t0 = math.radians(a_from + (a_to - a_from) * i / k)
            t1 = math.radians(a_from + (a_to - a_from) * (i + 1) / k)
            ts = np.linspace(t0, t1, 6)
            wedge = Polygon([pivot] + [(pivot[0] + R * math.cos(t), pivot[1] + R * math.sin(t)) for t in ts])
            piece = wedge.intersection(region)
            pts = [P(a, b) for a, b in list(piece.exterior.coords)[:-1]]
            out.append(ccw(Polygon(pts)))
        return out

    H = cfg["handrail_mm"]
    steps: list[Step] = []
    if shape == "straight":
        mirror = False
        b0 = Wd - w if side == "left" else 0.0
        for i in range(n - 1):
            steps.append(Step(rect(a0 + i * t, a0 + (i + 1) * t, b0, b0 + w), (i + 1) * r))
        top = a0 + (n - 1) * t
        flights = [n]
        pieces = [rect(a0, top, b0, b0 + w)]
        bottom, arrival = rect(0, a0, b0, b0 + w), rect(top, top + D, b0, b0 + w)
        walk = [P(a0, b0 + w / 2), P(top, b0 + w / 2)]
        b_rail = b0 + RAIL_INSET if side == "left" else b0 + w - RAIL_INSET
        rails = [(P3(a0, b_rail, r + H), P3(top, b_rail, (n - 1) * r + H))]
        need = (top, w)  # the flight; stepping off at the top is on the floor above (checked there)
    elif winders:
        k = 3 if shape == "L" else 6  # winders round the turn, one riser each
        n1 = math.ceil((n - k + 1) / 2)
        if stair.first_flight and 2 <= int(stair.first_flight) <= n - k - 1:
            n1 = int(stair.first_flight)
        n2 = n - n1 - (k - 1)
        if n2 < 2:
            raise ValueError(f"a stair of {n} risers is too short to turn on {k} winders; use a landing")
        F1, F2 = (n1 - 1) * t, (n2 - 1) * t
        A = a0 + F1
        flights = [n1, k, n2]
        for i in range(n1 - 1):
            steps.append(Step(rect(a0 + i * t, a0 + (i + 1) * t, 0, w), (i + 1) * r))
        i = RAIL_INSET
        if shape == "L":
            turn = fan((A, w), box(A, 0, A + w, w), k, -90, 0)
            for j, p in enumerate(turn):
                steps.append(Step(p, (n1 + j) * r))
            for j in range(n2 - 1):
                steps.append(Step(rect(A, A + w, w + j * t, w + (j + 1) * t), (n1 + k + j) * r))
            pieces = [rect(a0, A, 0, w), rect(A, A + w, 0, w + F2)]
            bottom, arrival = rect(0, a0, 0, w), rect(A, A + w, w + F2, w + F2 + D)
            arc = [P(A + w / 2 * math.cos(th), w + w / 2 * math.sin(th)) for th in np.linspace(-math.pi / 2, 0, 5)]
            walk = [P(a0, w / 2), *arc, P(A + w / 2, w + F2)]
            rails = [(P3(a0, w - i, r + H), P3(A, w - i, (n1 - 1) * r + H)),
                     (P3(A + i, w, (n1 + k) * r + H), P3(A + i, w + F2, (n - 1) * r + H))]
            need = (A + w, w + F2)
        else:
            turn = fan((A, w), box(A, 0, A + w, 2 * w), k, -90, 90)
            for j, p in enumerate(turn):
                steps.append(Step(p, (n1 + j) * r))
            for j in range(n2 - 1):
                steps.append(Step(rect(A - (j + 1) * t, A - j * t, w, 2 * w), (n1 + k + j) * r))
            top = A - F2
            pieces = [rect(a0, A, 0, w), rect(A, A + w, 0, 2 * w), rect(top, A, w, 2 * w)]
            bottom, arrival = rect(0, a0, 0, w), rect(top - D, top, w, 2 * w)
            arc = [P(A + w / 2 * math.cos(th), w + w / 2 * math.sin(th)) for th in np.linspace(-math.pi / 2, math.pi / 2, 7)]
            walk = [P(a0, w / 2), *arc, P(top, 1.5 * w)]
            rails = [(P3(a0, w - i, r + H), P3(A, w - i, (n1 - 1) * r + H)),
                     (P3(A, w + i, (n1 + k) * r + H), P3(top, w + i, (n - 1) * r + H))]
            need = (A + w, 2 * w)
    else:
        n1 = math.ceil(n / 2)
        if stair.first_flight and 2 <= int(stair.first_flight) <= n - 2:
            n1 = int(stair.first_flight)
        n2 = n - n1
        F1, F2 = (n1 - 1) * t, (n2 - 1) * t
        flights = [n1, n2]
        for i in range(n1 - 1):
            steps.append(Step(rect(a0 + i * t, a0 + (i + 1) * t, 0, w), (i + 1) * r))
        if shape == "U":
            steps.append(Step(rect(a0 + F1, a0 + F1 + D, 0, 2 * w), n1 * r, landing=True))
            for j in range(n2 - 1):
                steps.append(Step(rect(a0 + F1 - (j + 1) * t, a0 + F1 - j * t, w, 2 * w), (n1 + j + 1) * r))
            top = a0 + F1 - F2
            pieces = [rect(a0, a0 + F1, 0, w), rect(a0 + F1, a0 + F1 + D, 0, 2 * w), rect(top, a0 + F1, w, 2 * w)]
            bottom, arrival = rect(0, a0, 0, w), rect(top - D, top, w, 2 * w)
            walk = [P(a0, w / 2), P(a0 + F1 + D / 2, w / 2), P(a0 + F1 + D / 2, 1.5 * w), P(top, 1.5 * w)]
            i = RAIL_INSET  # the two flights' rails sit either side of the line between them
            rails = [(P3(a0, w - i, r + H), P3(a0 + F1, w - i, (n1 - 1) * r + H)),
                     (P3(a0 + F1, w + i, (n1 + 1) * r + H), P3(top, w + i, (n - 1) * r + H))]
            need = (a0 + F1 + D, 2 * w)
        else:  # L
            steps.append(Step(rect(a0 + F1, a0 + F1 + w, 0, w), n1 * r, landing=True))
            for j in range(n2 - 1):
                steps.append(Step(rect(a0 + F1, a0 + F1 + w, w + j * t, w + (j + 1) * t), (n1 + j + 1) * r))
            pieces = [rect(a0, a0 + F1, 0, w), rect(a0 + F1, a0 + F1 + w, 0, w + F2)]
            bottom, arrival = rect(0, a0, 0, w), rect(a0 + F1, a0 + F1 + w, w + F2, w + F2 + D)
            walk = [P(a0, w / 2), P(a0 + F1 + w / 2, w / 2), P(a0 + F1 + w / 2, w + F2)]
            i = RAIL_INSET
            rails = [(P3(a0, w - i, r + H), P3(a0 + F1, w - i, (n1 - 1) * r + H)),
                     (P3(a0 + F1 + i, w, (n1 + 1) * r + H), P3(a0 + F1 + i, w + F2, (n - 1) * r + H))]
            need = (a0 + F1 + w, w + F2)  # the top landing is on the floor above (checked there)

    g = StairGeom(stair, room.storey, ftf, n, r, t, w, D, flights, steps, unary_union(pieces), pieces,
                  bottom, arrival, walk, rails, need, (L, Wd))
    g.clear = box(x1, y1, x2, y2)
    if winders:
        g.solid = "steps"
    return g


def _spiral(plan: Plan, stair: Stair, rules: dict, room, ftf: float, n: int, r: float, clear) -> StairGeom:
    """A spiral stair: n - 1 wedge treads round a central column, filling the room's clear square. The going is
    the tread's depth on the walking line (two thirds of the way out from the column); a full turn must leave
    headroom under the treads above."""
    cfg = rules["stairs"]
    x1, y1, x2, y2 = clear
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    have = min(x2 - x1, y2 - y1)
    w = float(stair.width) if stair.width else max(have / 2 - 50 - COLUMN_MM, 300.0)
    R = COLUMN_MM + w
    t = float(stair.tread or cfg["default_tread_mm"])
    rw = COLUMN_MM + w * 2 / 3  # the walking line
    step_deg = math.degrees(t / rw)
    turn = 1 if stair.side.lower() == "left" else -1  # left: anticlockwise, going up
    d = stair.direction.upper()
    if d not in ("N", "S", "E", "W"):
        raise ValueError("stair direction must be N, S, E or W")
    dx, dy = {"N": (0, 1), "S": (0, -1), "E": (1, 0), "W": (-1, 0)}[d]
    # the radius you start at: the walking direction is the tangent there (anticlockwise tangent = (-sin, cos))
    start = math.atan2(-dx, dy) if turn == 1 else math.atan2(dx, -dy)

    def sector(a0: float, a1: float, r0: float, r1: float) -> Polygon:
        ts = np.linspace(a0, a1, max(3, int(abs(a1 - a0) / math.radians(5)) + 2))
        outer = [(cx + r1 * math.cos(a), cy + r1 * math.sin(a)) for a in ts]
        inner = [(cx + r0 * math.cos(a), cy + r0 * math.sin(a)) for a in ts[::-1]]
        return ccw(Polygon(outer + inner))

    steps = []
    da = math.radians(step_deg) * turn
    for k in range(n - 1):
        a0, a1 = start + k * da, start + (k + 1) * da
        steps.append(Step(sector(min(a0, a1), max(a0, a1), COLUMN_MM, R), (k + 1) * r))
    end = start + (n - 1) * da
    disc = Point(cx, cy).buffer(R + 25, quad_segs=24)
    arrive_a = sorted((end, end + turn * math.pi / 2))
    arrival = sector(arrive_a[0], arrive_a[1], COLUMN_MM, R)
    footprint = disc.difference(arrival.buffer(1))  # the hole above: all of the circle but where you step off
    back = sorted((start, start - turn * math.pi / 3))
    bottom = sector(back[0], back[1], COLUMN_MM, R)
    walk = [(cx + rw * math.cos(start + k * da / 2), cy + rw * math.sin(start + k * da / 2)) for k in range(2 * (n - 1) + 1)]
    H = cfg["handrail_mm"]
    rr = R - RAIL_INSET
    rails = []
    for k in range(n - 1):
        a, b = start + k * da, start + (k + 1) * da
        rails.append(((cx + rr * math.cos(a), cy + rr * math.sin(a), (k + 1) * r + H),
                      (cx + rr * math.cos(b), cy + rr * math.sin(b), (k + 2) * r + H)))
    per_turn = 360 / step_deg
    g = StairGeom(stair, room.storey, ftf, n, r, t, w, w, [n], steps, footprint, [footprint], bottom, arrival, walk,
                  rails, (2 * R + 100, 2 * R + 100), (x2 - x1, y2 - y1))
    g.clear = box(x1, y1, x2, y2)
    g.solid = "treads"
    g.column = Point(cx, cy).buffer(COLUMN_MM, quad_segs=12)
    g.centre = (cx, cy)
    g.headroom = per_turn * r - TREAD_MM  # floor of a tread to the underside of the tread a full turn above
    return g


def stair_geoms(plan: Plan, rules: dict) -> list[StairGeom]:
    out = []
    for st in plan.stairs:
        try:
            out.append(stair_geom(plan, st, rules))
        except (KeyError, ValueError):
            continue  # the validator reports it
    return out


def blocked_areas(plan: Plan, rules: dict, storey: int) -> list[Polygon]:
    """Floor a door may not open onto: flights on this storey and stairwells from the storey below."""
    out = []
    for g in stair_geoms(plan, rules):
        if g.storey == storey or g.storey == storey - 1:
            out.append(g.footprint)
    return out


def openings_above(plan: Plan, rules: dict, storey: int) -> list[Polygon]:
    """Holes in this storey's floor for stairs coming up from the storey below, and for shafts from below."""
    from .elements.geom import element_voids  # here, not at the top: elements' checks import this module

    return [g.footprint for g in stair_geoms(plan, rules) if g.storey == storey - 1] + element_voids(plan, rules, storey)


# ---- reading a stair from a drawing ----------------------------------------------------------------

def read_stair(segments: list[tuple[tuple[float, float], tuple[float, float]]], up: list[tuple[float, float]],
               clear: tuple[float, float, float, float]) -> dict | None:
    """A stair from its drawn treads, in plan mm: shape, direction, turn, width, tread, where the first step is
    and how many risers the first flight has. `up` are the positions of any 'UP' notes; `clear` is the staircase
    room's clear rectangle. None when the lines do not look like a stair."""
    x1, y1, x2, y2 = clear
    m = 150  # lines of the stair, not of another stair or steps elsewhere in the drawing
    room = box(x1 + m, y1 + m, x2 - m, y2 - m) if min(x2 - x1, y2 - y1) > 3 * m else box(x1, y1, x2, y2)
    segments = [sg for sg in segments if LineString(sg).intersects(room)]
    up = [(x, y) for x, y in up if x1 - m <= x <= x2 + m and y1 - m <= y <= y2 + m]
    flights = []
    for orient in ("H", "V"):  # H treads (lines running east-west) belong to a flight that climbs north or south
        lines, long_lines = [], []
        for (ax, ay), (bx, by) in segments:
            if orient == "H" and abs(ay - by) < 5:
                lo, hi, at = min(ax, bx), max(ax, bx), (ay + by) / 2
            elif orient == "V" and abs(ax - bx) < 5:
                lo, hi, at = min(ay, by), max(ay, by), (ax + bx) / 2
            else:
                continue
            if hi - lo >= 600:
                long_lines.append((lo, hi, at))
                if hi - lo <= 2500:
                    lines.append((lo, hi, at))

        def overlap(p, q):
            return min(p[1], q[1]) - max(p[0], q[0])

        # treads of one flight: overlapping spans, evenly spaced 150-400 mm apart (the bottom steps may be wider)
        lines.sort(key=lambda t: t[2])
        used = [False] * len(lines)
        for i, first in enumerate(lines):
            if used[i]:
                continue
            run = [first]
            for j in range(i + 1, len(lines)):
                nxt = lines[j]
                if used[j] or overlap(nxt, run[-1]) < 0.6 * min(nxt[1] - nxt[0], run[-1][1] - run[-1][0]):
                    continue
                gap = nxt[2] - run[-1][2]
                if gap < 150:
                    continue
                if gap > 400:
                    break
                run.append(nxt)
                used[j] = True
            if len(run) < 3:
                continue
            gaps = sorted(q[2] - p[2] for p, q in zip(run, run[1:]))
            tread = gaps[len(gaps) // 2]
            if not all(abs(g - tread) < 60 for g in gaps):
                continue
            width = sorted(h - lo_ for lo_, h, _ in run)[len(run) // 2]
            risers = len(run)
            last = run[-1]
            # the landing's edge, often one long line across the landing, is the flight's last riser
            if any(abs(L[2] - last[2] - tread) < 60 and overlap(L, last) >= 0.8 * width for L in long_lines):
                risers += 1
            flights.append({"orient": orient, "risers": risers, "tread": tread, "width": width,
                            "across": (min(r[0] for r in run), max(r[1] for r in run)), "along": (run[0][2], run[-1][2])})
    if not flights:
        return None
    flights.sort(key=lambda f: -f["risers"])
    flights = flights[:2]

    def centre(f):
        a, b = (f["across"][0] + f["across"][1]) / 2, (f["along"][0] + f["along"][1]) / 2
        return (a, b) if f["orient"] == "H" else (b, a)

    # the first flight: the one an UP note is nearest to, else the longer one
    if up and len(flights) == 2:
        def dist(f):
            return min(math.hypot(ux - centre(f)[0], uy - centre(f)[1]) for ux, uy in up)
        flights.sort(key=dist)
    f1 = flights[0]
    lo, hi = f1["along"]
    if f1["orient"] == "H":  # climbs north or south: start at the end nearer the UP note, else the room edge nearer it
        ends = {"N": lo, "S": hi}  # walking north you start at the low end
        edge = {"N": y1, "S": y2}
        coord = 1
    else:
        ends = {"E": lo, "W": hi}
        edge = {"E": x1, "W": x2}
        coord = 0
    if up:
        u = min(up, key=lambda p: math.hypot(p[0] - centre(f1)[0], p[1] - centre(f1)[1]))
        direction = min(ends, key=lambda d: abs(ends[d] - u[coord]))
    elif len(flights) == 2:  # the first flight starts at the end away from the second flight
        c2 = centre(flights[1])[coord]
        direction = max(ends, key=lambda d: abs(ends[d] - c2))
    else:
        direction = min(ends, key=lambda d: abs(ends[d] - edge[d]))
    ux, uy = {"N": (0, 1), "S": (0, -1), "E": (1, 0), "W": (-1, 0)}[direction]
    lx, ly = -uy, ux  # to the walker's left
    c1 = centre(f1)
    out = {"direction": direction, "width": round(f1["width"]), "tread": round(f1["tread"]),
           "start": round(max(0.0, abs(ends[direction] - edge[direction])))}
    if len(flights) == 2 and flights[1]["orient"] != f1["orient"]:
        c2 = centre(flights[1])
        out.update(shape="L", side="left" if (c2[0] - c1[0]) * lx + (c2[1] - c1[1]) * ly > 0 else "right",
                   first_flight=f1["risers"])
    elif len(flights) == 2:
        c2 = centre(flights[1])
        out.update(shape="U", side="left" if (c2[0] - c1[0]) * lx + (c2[1] - c1[1]) * ly > 0 else "right",
                   first_flight=f1["risers"])
    else:
        rc = ((x1 + x2) / 2, (y1 + y2) / 2)
        out.update(shape="straight", side="left" if (c1[0] - rc[0]) * lx + (c1[1] - rc[1]) * ly > 0 else "right")
    return out
