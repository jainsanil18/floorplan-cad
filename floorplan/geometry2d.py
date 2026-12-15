"""2D shapes shared by the DXF drawing and the 3D model: the wall outline, opening gaps, door swings."""

from __future__ import annotations

from dataclasses import dataclass

from shapely.geometry import LineString, MultiPolygon, Polygon, box
from shapely.ops import unary_union

from .model import EPS, OUTSIDE, Door, OpeningGeom, Plan, WallSeg, all_openings, shared_span, wall_segments, wall_thickness

INWARD = {"E": (-1, 0), "W": (1, 0), "N": (0, -1), "S": (0, 1)}  # from a room's side, pointing into the room


def polys(geom) -> list[Polygon]:
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom]
    if isinstance(geom, MultiPolygon):
        return list(geom.geoms)
    return [g for g in getattr(geom, "geoms", []) if isinstance(g, Polygon)]


@dataclass
class WallGeometry:
    segs: list[WallSeg]
    openings: list[OpeningGeom]
    solid: Polygon | MultiPolygon  # every wall, no gaps
    cut: Polygon | MultiPolygon  # walls with door and window gaps removed
    thickness: dict[str, float]  # opening id -> thickness of the wall it sits in

    def opening_box(self, o: OpeningGeom, extra: float = 0.0) -> Polygon:
        t = self.thickness[o.id] + extra
        if o.orient == "H":
            return box(o.start, o.coord - t / 2, o.end, o.coord + t / 2)
        return box(o.coord - t / 2, o.start, o.coord + t / 2, o.end)


def seg_at(segs: list[WallSeg], orient: str, coord: float, pos: float) -> WallSeg | None:
    for s in segs:
        if s.orient == orient and abs(s.coord - coord) < EPS and s.start - EPS <= pos <= s.end + EPS:
            return s
    return None


def wall_geometry(plan: Plan, rules: dict) -> WallGeometry:
    segs = wall_segments(plan)
    openings, _ = all_openings(plan)
    pieces = []
    for s in segs:
        t = wall_thickness(s, rules, plan)
        a, b = ((s.start, s.coord), (s.end, s.coord)) if s.orient == "H" else ((s.coord, s.start), (s.coord, s.end))
        pieces.append(LineString([a, b]).buffer(t / 2, cap_style="square", join_style="mitre"))
    solid = unary_union(pieces) if pieces else Polygon()
    thickness = {}
    for o in openings:
        s = seg_at(segs, o.orient, o.coord, (o.start + o.end) / 2)
        thickness[o.id] = wall_thickness(s, rules, plan) if s else rules["walls"]["interior_mm"]
    geo = WallGeometry(segs, openings, solid, solid, thickness)
    if openings:
        geo.cut = solid.difference(unary_union([geo.opening_box(o, extra=2) for o in openings]))
    return geo


def door_swing(plan: Plan, o: OpeningGeom, t: float) -> tuple[tuple, tuple, tuple]:
    """Hinge point P, open leaf tip Q (leaf at 90°), closed leaf tip R."""
    item = o.item
    assert isinstance(item, Door)
    a = plan.room(item.room_a)
    side_a = item.side.upper() if item.room_b.lower() == OUTSIDE else shared_span(a, plan.room(item.room_b))[4]
    into = INWARD[side_a]
    if item.swing_into and item.swing_into.lower() != item.room_a.lower():
        into = (-into[0], -into[1])
    width = o.end - o.start
    hinge_pos, free_pos = (o.start, o.end) if item.hinge == "start" else (o.end, o.start)
    if o.orient == "H":
        face = o.coord + into[1] * t / 2
        return (hinge_pos, face), (hinge_pos, face + into[1] * width), (free_pos, face)
    face = o.coord + into[0] * t / 2
    return (face, hinge_pos), (face + into[0] * width, hinge_pos), (face, free_pos)


def door_leaves(plan: Plan, o: OpeningGeom, t: float) -> list[tuple[tuple, tuple, tuple]]:
    """Each swinging leaf of a door as (hinge P, open tip Q, closed tip R): one for a single door, two (hinged at
    both jambs, half the width each) for a double or French door. A sliding door has none."""
    item = o.item
    assert isinstance(item, Door)
    if item.style == "sliding":
        return []
    P, Q, R = door_swing(plan, o, t)
    if item.style not in ("double", "french"):
        return [(P, Q, R)]
    half = (o.end - o.start) / 2
    out = []
    for hinge, sign in ((o.start, 1), (o.end, -1)):
        if o.orient == "H":
            face, depth = P[1], Q[1] - P[1]
            out.append(((hinge, face), (hinge, face + depth / 2), (hinge + sign * half, face)))
        else:
            face, depth = P[0], Q[0] - P[0]
            out.append(((face, hinge), (face + depth / 2, hinge), (face, hinge + sign * half)))
    return out


def sliding_panels(o: OpeningGeom, t: float) -> list[tuple[tuple, tuple]]:
    """A sliding door's two panels in plan, as lines in the wall: one closed over the first half, one slid open
    behind it (so half the gap is clear)."""
    w = o.end - o.start
    lap = min(60.0, w * 0.05)
    spans = [((o.start, o.start + w / 2 + lap), -t / 6), ((o.start + lap, o.start + w / 2 + 2 * lap), t / 6)]
    out = []
    for (a, b), off in spans:
        if o.orient == "H":
            out.append(((a, o.coord + off), (b, o.coord + off)))
        else:
            out.append(((o.coord + off, a), (o.coord + off, b)))
    return out
