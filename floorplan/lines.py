"""Wall lines at any angle: one frame for every wall run, door and window, so the drawing, the 3D model and the
checks place things the same way whether a wall runs east-west, north-south or at a slant.

A wall line has an orientation, an angle and a coordinate:
- 'H' runs east-west (angle 0): positions along it are x, and its coordinate is its y;
- 'V' runs north-south (angle 90): positions along it are y, and its coordinate is its x;
- 'A' runs at any other angle (0 < angle < 180, degrees anticlockwise from east): positions along it are measured
  along u = (cos, sin) and its coordinate along n = (-sin, cos), both from the origin.
So a point on a line is pos * u + (coord + off) * n, where off moves it across the wall (to one face or the other).
"""

from __future__ import annotations

import math

ANGLE_TOL = 0.01  # degrees: a wall this close to east-west or north-south is one


def frame(orient: str, angle: float = 0.0) -> tuple[tuple[float, float], tuple[float, float]]:
    """(u, n): along the line, and across it."""
    if orient == "H":
        return (1.0, 0.0), (0.0, 1.0)
    if orient == "V":
        return (0.0, 1.0), (1.0, 0.0)
    a = math.radians(angle)
    return (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))


def at(line, pos: float, off: float = 0.0) -> tuple[float, float]:
    """The point at `pos` along a line (anything with orient, coord and angle), `off` across it."""
    (ux, uy), (nx, ny) = frame(line.orient, getattr(line, "angle", 0.0))
    c = line.coord + off
    return (pos * ux + c * nx, pos * uy + c * ny)


def classify(p: tuple[float, float], q: tuple[float, float]) -> tuple[str, float, float, float, float]:
    """The line through p and q: (orient, angle, coord, pos of p, pos of q)."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    ang = math.degrees(math.atan2(dy, dx)) % 180.0
    if ang > 180.0 - ANGLE_TOL:
        ang -= 180.0
    if abs(ang) < ANGLE_TOL:
        o, ang = "H", 0.0
    elif abs(ang - 90.0) < ANGLE_TOL:
        o, ang = "V", 90.0
    else:
        o = "A"
        ang = round(ang, 4)
    (ux, uy), (nx, ny) = frame(o, ang)
    if o == "H":
        coord = (p[1] + q[1]) / 2
    elif o == "V":
        coord = (p[0] + q[0]) / 2
    else:
        coord = (p[0] * nx + p[1] * ny + q[0] * nx + q[1] * ny) / 2
    return o, ang, coord, p[0] * ux + p[1] * uy, q[0] * ux + q[1] * uy


def key(orient: str, angle: float, coord: float) -> tuple:
    """A line's identity, rounded so two rooms' copies of one wall line match."""
    if orient in ("H", "V"):
        return (orient, 0.0, round(coord, 3))
    return (orient, round(angle, 3), round(coord, 1))


def side_vector(side: str) -> tuple[float, float] | None:
    """A compass side as a unit vector: N, NE, E, SE, S, SW, W, NW."""
    dirs = {"N": 90, "NE": 45, "E": 0, "SE": -45, "S": -90, "SW": -135, "W": 180, "NW": 135}
    a = dirs.get(side.upper())
    if a is None:
        return None
    return (math.cos(math.radians(a)), math.sin(math.radians(a)))


def bulge_points(p, q, bulge: float, step_deg: float = 6.0) -> list[tuple[float, float]]:
    """The points strictly between p and q on the arc a DXF bulge makes (tan of a quarter of the included angle;
    positive turns anticlockwise from p to q, bowing to the right of p -> q)."""
    if abs(bulge) < 1e-9:
        return []
    theta = 4 * math.atan(bulge)
    dx, dy = q[0] - p[0], q[1] - p[1]
    c = math.hypot(dx, dy)
    if c < 1e-6:
        return []
    mx, my = (p[0] + q[0]) / 2, (p[1] + q[1]) / 2
    d = c / (2 * math.tan(theta / 2))
    lx, ly = -dy / c, dx / c
    cx, cy = mx + lx * d, my + ly * d
    r = math.hypot(p[0] - cx, p[1] - cy)
    a0 = math.atan2(p[1] - cy, p[0] - cx)
    n = max(4, math.ceil(abs(math.degrees(theta)) / step_deg))
    return [(cx + r * math.cos(a0 + theta * k / n), cy + r * math.sin(a0 + theta * k / n)) for k in range(1, n)]


def band(line, s: float, e: float, off1: float, off2: float):
    """The strip of a line from pos s to e, between offsets off1 and off2 across it (a shapely Polygon)."""
    from shapely.geometry import Polygon, box

    lo, hi = min(off1, off2), max(off1, off2)
    if line.orient == "H":
        return box(s, line.coord + lo, e, line.coord + hi)
    if line.orient == "V":
        return box(line.coord + lo, s, line.coord + hi, e)
    return Polygon([at(line, s, lo), at(line, e, lo), at(line, e, hi), at(line, s, hi)])


def along(line, geom) -> float:
    """How far a shape reaches along a line: its extent projected onto the line's direction."""
    (ux, uy), _ = frame(line.orient, getattr(line, "angle", 0.0))
    pts = [c for g in getattr(geom, "geoms", [geom]) if hasattr(g, "exterior") for c in g.exterior.coords]
    if not pts:
        return 0.0
    ps = [x * ux + y * uy for x, y in pts]
    return max(ps) - min(ps)


def same_line(a, b, eps: float = 0.5) -> bool:
    """Whether two lines (wall runs or openings) are one line."""
    return a.orient == b.orient and abs(a.coord - b.coord) < eps and (a.orient != "A" or abs(getattr(a, "angle", 0) - getattr(b, "angle", 0)) < 0.01)
