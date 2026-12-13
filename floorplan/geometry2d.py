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
