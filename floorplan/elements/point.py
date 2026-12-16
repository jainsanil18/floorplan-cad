"""Point elements (columns, piers): their footprint, where the placement helpers put them, and the structural
grid read off the columns.

A point element's x, y is its centre in plan mm, on the building's own grid: it does not move with a room.
The grid is not stored: it is the columns' own x and y lines, numbered 1, 2, 3 ... west to east and lettered
A, B, C ... south to north (I and O skipped, as on drawings), so it always matches the columns.
"""

from __future__ import annotations

from shapely.geometry import Point, Polygon, box
from shapely.ops import unary_union

from ..lines import at, frame
from ..model import EPS, Element, Plan, wall_segments
from .kinds import kind_info

GRID_TOL = 60  # mm: column centres this close share a grid line
LETTERS = [c for c in "ABCDEFGHJKLMNPQRSTUVWXYZ"]
PLACE_MODES = ("corners", "junctions", "exterior")


def size(el: Element, info: dict) -> tuple[float, float]:
    """(along x, along y) of the element's footprint, after its quarter turn."""
    w, d = float(el.w or info["w"]), float(el.d or info["d"])
    if info["shape"] == "round":
        return w, w
    return (d, w) if el.rotation % 180 == 90 else (w, d)


def footprint(el: Element, info: dict) -> Polygon:
    w, d = size(el, info)
    if info["shape"] == "round":
        return Point(el.x, el.y).buffer(w / 2, quad_segs=8)
    return box(el.x - w / 2, el.y - d / 2, el.x + w / 2, el.y + d / 2)


# ---- placement helpers --------------------------------------------------------------------------------------

def place_points(plan: Plan, mode: str) -> list[tuple[float, float]]:
    """Where columns go for a placement helper, on one storey's plan (pass storey_plan(...)):
    - corners: every corner of the building's outline (on wall centrelines);
    - junctions: every point where walls meet at a corner, a T or a cross, inside and out;
    - exterior: the junctions on outside walls only."""
    if mode not in PLACE_MODES:
        raise ValueError(f"at is one of {', '.join(PLACE_MODES)}")
    if not plan.rooms:
        return []
    if mode == "corners":
        outline = unary_union([r.poly() for r in plan.rooms]).buffer(0)
        rings = []
        for g in getattr(outline, "geoms", [outline]):
            rings += [g.exterior, *g.interiors]
        pts = []
        for ring in rings:
            cs = list(ring.coords)[:-1]
            for i, (x, y) in enumerate(cs):  # a vertex where the outline turns (not one along a straight run)
                (ax, ay), (bx, by) = cs[i - 1], cs[(i + 1) % len(cs)]
                if abs((x - ax) * (by - y) - (y - ay) * (bx - x)) > 1:
                    pts.append((round(x, 1), round(y, 1)))
        return sorted(set(pts))
    segs = wall_segments(plan)
    ends = {}
    for s in segs:
        for pos in (s.start, s.end):
            x, y = at(s, pos)
            ends.setdefault((round(x, 1), round(y, 1)), None)
    out = []
    for x, y in ends:
        here = []  # the wall lines through this point: where two meet at an angle, it's a corner
        for s in segs:
            (ux, uy), (nx, ny) = frame(s.orient, s.angle)
            pos, off = x * ux + y * uy, x * nx + y * ny - s.coord
            if abs(off) < EPS and s.start - EPS <= pos <= s.end + EPS:
                here.append(s)
        if len({(s.orient, round(s.angle, 2)) for s in here}) < 2:
            continue  # a wall's end in the open, or a point along a straight wall
        if mode == "exterior" and not any(s.exterior for s in here):
            continue
        out.append((x, y))
    return sorted(out)


# ---- the structural grid ------------------------------------------------------------------------------------

def _cluster(values: list[float]) -> list[float]:
    out: list[list[float]] = []
    for v in sorted(values):
        if out and v - out[-1][-1] <= GRID_TOL:
            out[-1].append(v)
        else:
            out.append([v])
    return [round(sum(g) / len(g), 1) for g in out]


def _letter(i: int) -> str:
    n = len(LETTERS)
    return LETTERS[i] if i < n else LETTERS[i // n - 1] + LETTERS[i % n]


def grid_lines(plan: Plan, rules: dict) -> dict[str, list[tuple[str, float]]]:
    """{'x': [('1', x), ('2', x) ...], 'y': [('A', y), ...]}: the lines through the columns' centres, on every
    storey (one grid for the whole building). Empty when there are no columns."""
    xs, ys = [], []
    for el in plan.elements:
        try:
            info = kind_info(el.kind, rules)
        except ValueError:
            continue
        if info["bucket"] == "point" and info["ifc"] == "IfcColumn":
            xs.append(el.x)
            ys.append(el.y)
    return {"x": [(str(i + 1), v) for i, v in enumerate(_cluster(xs))],
            "y": [(_letter(i), v) for i, v in enumerate(_cluster(ys))]}


def grid_ref(el: Element, grid: dict) -> str | None:
    """'B-3' when the element stands where grid lines B and 3 cross; None when it is off the grid."""
    col = next((n for n, v in grid["x"] if abs(v - el.x) <= GRID_TOL), None)
    row = next((n for n, v in grid["y"] if abs(v - el.y) <= GRID_TOL), None)
    return f"{row}-{col}" if col and row else None
