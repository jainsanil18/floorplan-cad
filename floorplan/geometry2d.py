"""2D shapes shared by the DXF drawing and the 3D model: the wall outline, opening gaps, door swings."""

from __future__ import annotations

import math
from dataclasses import dataclass

from shapely.geometry import LineString, MultiPoint, MultiPolygon, Polygon
from shapely.ops import linemerge, unary_union

from .lines import at, band
from .model import EPS, Door, OpeningGeom, Plan, WallSeg, all_openings, wall_segments, wall_thickness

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
        """The gap a door or window makes in its wall. A window round a curved wall: the whole window's gap, one
        strip mitred at the facets' corners (so ask for it once, by its first piece)."""
        t = self.thickness[o.id] + extra
        if o.pieces > 1:
            pcs = [p for p in self.openings if p.id == o.id]
            pts = []
            for p in pcs:  # in order round the wall; each piece's ends in the direction of travel
                a, b = at(p, p.start), at(p, p.end)
                if pts and math.dist(pts[-1], b) < math.dist(pts[-1], a):
                    a, b = b, a
                elif not pts and len(pcs) > 1:
                    na, nb = at(pcs[1], pcs[1].start), at(pcs[1], pcs[1].end)
                    if min(math.dist(a, na), math.dist(a, nb)) < min(math.dist(b, na), math.dist(b, nb)):
                        a, b = b, a
                pts += [a, b] if not pts else [b]
            return LineString(pts).buffer(t / 2, cap_style="flat", join_style="mitre", mitre_limit=8)
        return band(o, o.start, o.end, -t / 2, t / 2)


def seg_at(segs: list[WallSeg], orient: str, coord: float, pos: float, angle: float = 0.0) -> WallSeg | None:
    for s in segs:
        if s.orient == orient and abs(s.coord - coord) < EPS and s.start - EPS <= pos <= s.end + EPS and \
                (orient != "A" or abs(s.angle - angle) < 0.01):
            return s
    return None


def _snap(p: tuple[float, float]) -> tuple[float, float]:
    return (round(p[0], 1), round(p[1], 1))


def wall_geometry(plan: Plan, rules: dict) -> WallGeometry:
    """Every wall as one outline. Runs of one thickness are joined end to end first, so corners at any angle are
    mitred: a closed ring (the outside walls, usually) as a ring, the rest with flat ends. Where walls end at a
    junction (a T, a cross, or walls of two thicknesses meeting) the gap between their ends is filled."""
    segs = wall_segments(plan)
    openings, _ = all_openings(plan)
    by_t: dict[float, list] = {}
    for s in segs:
        a, b = _snap(at(s, s.start)), _snap(at(s, s.end))
        if a != b:
            by_t.setdefault(wall_thickness(s, rules, plan), []).append(LineString([a, b]))
    pieces, ends = [], {}
    for t, lns in by_t.items():
        u = unary_union(lns)
        merged = linemerge(u) if u.geom_type == "MultiLineString" else u
        for ln in getattr(merged, "geoms", [merged]):
            cs = list(ln.coords)
            ring = Polygon(cs) if len(cs) > 3 and cs[0] == cs[-1] else None
            if ring is not None and ring.is_valid:
                pieces.append(ring.buffer(t / 2, join_style="mitre", mitre_limit=8).difference(ring.buffer(-t / 2, join_style="mitre", mitre_limit=8)))
                continue
            pieces.append(ln.buffer(t / 2, cap_style="flat", join_style="mitre", mitre_limit=8))
            for p, q in ((cs[0], cs[1]), (cs[-1], cs[-2])):  # each free end: its two face corners
                dx, dy = q[0] - p[0], q[1] - p[1]
                d = math.hypot(dx, dy) or 1.0
                nx, ny = -dy / d * t / 2, dx / d * t / 2
                ends.setdefault(_snap(p), []).extend([(p[0] + nx, p[1] + ny), (p[0] - nx, p[1] - ny)])
    for node, pts in ends.items():
        if len(pts) > 2:  # two or more walls end here: fill between their ends
            pieces.append(MultiPoint([node, *pts]).convex_hull)
    solid = unary_union([p for p in pieces if p.area > 0]) if pieces else Polygon()
    thickness = {}
    for o in openings:
        s = seg_at(segs, o.orient, o.coord, (o.start + o.end) / 2, o.angle)
        thickness[o.id] = wall_thickness(s, rules, plan) if s else rules["walls"]["interior_mm"]
    geo = WallGeometry(segs, openings, solid, solid, thickness)
    if openings:
        geo.cut = solid.difference(unary_union([geo.opening_box(o, extra=2) for o in openings if o.piece == 0]))
    return geo


def _into(plan: Plan, o: OpeningGeom) -> int:
    """+1 or -1 along the line's n: the way a door's leaf swings."""
    item = o.item
    assert isinstance(item, Door)
    sign = o.into
    if item.swing_into and item.swing_into.lower() != item.room_a.lower():
        sign = -sign
    return sign


def door_swing(plan: Plan, o: OpeningGeom, t: float) -> tuple[tuple, tuple, tuple]:
    """Hinge point P, open leaf tip Q (leaf at 90°), closed leaf tip R."""
    item = o.item
    sign = _into(plan, o)
    width = o.end - o.start
    hinge_pos, free_pos = (o.start, o.end) if item.hinge == "start" else (o.end, o.start)
    face = sign * t / 2
    return at(o, hinge_pos, face), at(o, hinge_pos, face + sign * width), at(o, free_pos, face)


def door_leaves(plan: Plan, o: OpeningGeom, t: float) -> list[tuple[tuple, tuple, tuple]]:
    """Each swinging leaf of a door as (hinge P, open tip Q, closed tip R): one for a single door, two (hinged at
    both jambs, half the width each) for a double or French door. A sliding door has none."""
    item = o.item
    assert isinstance(item, Door)
    if item.style == "sliding":
        return []
    if item.style not in ("double", "french"):
        return [door_swing(plan, o, t)]
    sign = _into(plan, o)
    half = (o.end - o.start) / 2
    face = sign * t / 2
    return [(at(o, hinge, face), at(o, hinge, face + sign * half), at(o, hinge + d * half, face))
            for hinge, d in ((o.start, 1), (o.end, -1))]


def sliding_panels(o: OpeningGeom, t: float) -> list[tuple[tuple, tuple]]:
    """A sliding door's two panels in plan, as lines in the wall: one closed over the first half, one slid open
    behind it (so half the gap is clear)."""
    w = o.end - o.start
    lap = min(60.0, w * 0.05)
    spans = [((o.start, o.start + w / 2 + lap), -t / 6), ((o.start + lap, o.start + w / 2 + 2 * lap), t / 6)]
    return [(at(o, a, off), at(o, b, off)) for (a, b), off in spans]
