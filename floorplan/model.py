"""Plan model: rooms, doors and windows as plain data, plus the wall geometry derived from them.

Units are millimetres. Origin is bottom-left, x runs east, y runs north.
A room is an axis-aligned rectangle measured on wall centrelines; rooms tile the
footprint. Walls are not drawn by hand: every room edge becomes wall, an edge two
rooms share is an interior wall, an edge only one room has is an exterior wall.

A room that isn't a rectangle (an L-shaped living room, a T-shaped hall) is its main rectangle plus `parts`:
more rectangles [x, y, w, h] that join it edge to edge. Where two pieces of one room meet there is no wall, so
the room is one space; its area, floor and outline are the union of its pieces.

A room can also have any `outline`: a polygon of [x, y] points, whose edges may slant, and an edge may bow into an
arc ([x, y, bulge] bows the edge from that point to the next: the bulge is tan of a quarter of the arc's angle,
positive outward, away from the room, negative inward). Its x, y, w, h are then its bounding box. Arcs are walls of
short straight facets (lines.bulge_points), so every wall is a straight run, at any angle (lines.py).
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

OUTSIDE = "outside"
SIDES = ("N", "S", "E", "W")
DEFAULT_STOREY_NAMES = ["Ground floor", "First floor", "Second floor", "Third floor", "Fourth floor"]


@dataclass
class Room:
    name: str
    type: str
    x: float
    y: float
    w: float
    h: float
    storey: int = 0  # index into Plan.storeys; 0 = ground
    parts: list = field(default_factory=list)  # more rectangles [x, y, w, h] of the same room (an L or T shape)
    outline: list | None = None  # any outline instead: [[x, y], ...] or [x, y, bulge] for an edge that bows (see above)

    @property
    def x2(self) -> float:
        return self.x + self.w

    @property
    def y2(self) -> float:
        return self.y + self.h

    def ring_edges(self) -> list[tuple[tuple[float, float], tuple[float, float], int]]:
        """An outline room's edges anticlockwise, arcs as their facets: (p, q, which outline edge it belongs to)."""
        from .lines import bulge_points

        pts = [(float(p[0]), float(p[1])) for p in self.outline]
        bul = [float(p[2]) if len(p) > 2 and p[2] else 0.0 for p in self.outline]
        n = len(pts)
        area2 = sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1] for i in range(n))
        edges = [(pts[i], pts[(i + 1) % n], bul[i], i) for i in range(n)]
        if area2 < 0:  # clockwise: walk it the other way round
            edges = [(q, p, b, i) for p, q, b, i in reversed(edges)]
        out = []
        for p, q, b, i in edges:
            # anticlockwise, the room is on the left: outward is to the right, which a positive DXF bulge bows to
            chain = [p, *bulge_points(p, q, b), q]
            out += [(chain[k], chain[k + 1], i) for k in range(len(chain) - 1)]
        return out

    def ring(self) -> list[tuple[float, float]]:
        return [p for p, _, _ in self.ring_edges()]

    def set_outline(self, outline: list) -> None:
        """Make the room this outline; its x, y, w, h become the bounding box."""
        from shapely.geometry import Polygon

        if not isinstance(outline, list) or len(outline) < 3:
            raise ValueError("an outline is at least three points [[x, y], [x, y], [x, y], ...]")
        clean = []
        for i, p in enumerate(outline):
            if not isinstance(p, (list, tuple)) or len(p) not in (2, 3):
                raise ValueError(f"outline point {i + 1} is [x, y] or [x, y, bulge]")
            x, y = float(p[0]), float(p[1])
            b = float(p[2]) if len(p) == 3 and p[2] is not None else 0.0
            if not -1.0 <= b <= 1.0:
                raise ValueError(f"outline point {i + 1}: a bulge is between -1 and 1 (1 is a half circle)")
            clean.append([round(x, 1), round(y, 1), b] if b else [round(x, 1), round(y, 1)])
        old = self.outline
        self.outline, self.parts = clean, []
        poly = Polygon(self.ring())
        if not poly.is_valid or poly.area < 1e5:
            self.outline = old
            raise ValueError("the outline crosses itself or is too small (under 0.1 m²); give its points in order round the room")
        x1, y1, x2, y2 = poly.bounds
        self.x, self.y, self.w, self.h = round(x1, 1), round(y1, 1), round(x2 - x1, 1), round(y2 - y1, 1)

    def edges(self) -> list[tuple]:
        """Every edge of the room as a wall line: (orient, angle, coord, start, end, inside, source, side). inside is
        +1 when the room is on the +n side of the line (lines.frame), source which rectangle (part index) or
        outline edge it comes from, side its compass side on a rectangle (None on an outline)."""
        from .lines import classify, frame

        out = []
        if self.outline:
            for p, q, src in self.ring_edges():
                o, ang, c, sp, sq = classify(p, q)
                (_, _), (nx, ny) = frame(o, ang)
                left = (-(q[1] - p[1]), q[0] - p[0])
                inside = 1 if left[0] * nx + left[1] * ny > 0 else -1
                out.append((o, ang, c, min(sp, sq), max(sp, sq), inside, src, None))
            return out
        for i in range(len(self.cells())):
            cell = self.cell(i) if i else self
            for side in SIDES:
                o, c, s, e = cell.edge(side)
                out.append((o, 0.0 if o == "H" else 90.0, c, s, e, INSIDE[side], i, side))
        return out

    def walls(self) -> dict[int, list[tuple]]:
        """An outline room's edges grouped by outline edge (an arc's facets together), anticlockwise."""
        groups: dict[int, list[tuple]] = {}
        for p, q, src in self.ring_edges():
            groups.setdefault(src, []).append((p, q))
        return groups

    def cells(self) -> list[tuple[float, float, float, float]]:
        """Every rectangle of the room, the main one first: (x, y, w, h). An outline room has none of its own: its
        bounding box stands in where a rectangle is needed."""
        if self.outline:
            return [(self.x, self.y, self.w, self.h)]
        return [(self.x, self.y, self.w, self.h), *[tuple(float(v) for v in p) for p in self.parts]]

    def cell(self, i: int) -> "Room":
        """One rectangle of the room, as a plain rectangular room of the same name."""
        cs = self.cells()
        if not 0 <= i < len(cs):
            raise ValueError(f"{self.name} has {len(cs)} part{'s' if len(cs) > 1 else ''} (0 to {len(cs) - 1}); no part {i}")
        return Room(self.name, self.type, *cs[i], self.storey)

    def bounds(self) -> tuple[float, float, float, float]:
        if self.outline:
            return self.poly().bounds
        cs = self.cells()
        return (min(c[0] for c in cs), min(c[1] for c in cs), max(c[0] + c[2] for c in cs), max(c[1] + c[3] for c in cs))

    def poly(self):
        """The room's outline on wall centrelines, as a shapely shape."""
        from shapely.geometry import Polygon, box
        from shapely.ops import unary_union

        if self.outline:
            return Polygon(self.ring())
        return unary_union([box(x, y, x + w, y + h) for x, y, w, h in self.cells()])

    def edge(self, side: str, part: int = 0) -> tuple[str, float, float, float]:
        """(orientation, line coordinate, start, end) of a side of one of its rectangles (the main one by
        default). 'H' lines are y=const, 'V' lines are x=const."""
        if part:
            return self.cell(part).edge(side)
        side = side.upper()
        if side == "S":
            return ("H", self.y, self.x, self.x2)
        if side == "N":
            return ("H", self.y2, self.x, self.x2)
        if side == "W":
            return ("V", self.x, self.y, self.y2)
        if side == "E":
            return ("V", self.x2, self.y, self.y2)
        raise ValueError(f"side must be one of {SIDES}, got {side!r}")


@dataclass
class Door:
    id: str
    room_a: str
    room_b: str  # another room's name, or "outside"
    width: float
    position: float = 0.5  # where the door's centre sits along the shared wall, 0..1
    kind: str = "door"  # "door" (leaf + swing) or "opening" (gap, no leaf)
    swing_into: str | None = None  # room the leaf swings into; default room_a
    side: str | None = None  # required when room_b is "outside": which side of room_a
    hinge: str = "start"  # "start" or "end" of the gap
    style: str = "single"  # single (one leaf), double (two leaves), sliding, french (two glazed leaves)
    height: float | None = None  # mm; None = the rules' model3d.door_height_mm
    part: int = 0  # a door to outside: which rectangle of room_a's (for an L-shaped room; 0 = the main one)


@dataclass
class Window:
    id: str
    room: str
    side: str
    width: float
    position: float = 0.5
    style: str = "casement"  # casement, sliding, fixed, ventilator (small, high up), french (glass to the floor)
    height: float | None = None  # mm; None = the style's usual height (the rules' windows.height_mm for most)
    sill: float | None = None  # mm above the floor; None = the style's usual sill (the rules' model3d.window_sill_mm)
    part: int = 0  # which rectangle of the room the side belongs to (for an L-shaped room; 0 = the main one)


DOOR_STYLES = ("single", "double", "sliding", "french")
WINDOW_STYLES = ("casement", "sliding", "fixed", "ventilator", "french")
VENTILATOR_MM = 450  # a ventilator's usual height; its top lines up with the door heads


def door_height(d: Door, rules: dict) -> float:
    """How tall a door's opening is."""
    return float(d.height or rules["model3d"]["door_height_mm"])


def window_span(w: Window, rules: dict) -> tuple[float, float]:
    """(sill, head) of a window, mm above its floor: its own values, else its style's usual ones, else the rules'."""
    door_h = float(rules["model3d"]["door_height_mm"])
    if w.style == "french":
        sill, height = 0.0, door_h
    elif w.style == "ventilator":
        height = float(VENTILATOR_MM)
        sill = door_h - height
    else:
        sill, height = float(rules["model3d"]["window_sill_mm"]), float(rules["windows"]["height_mm"])
    if w.height:
        height = float(w.height)
        if w.style == "ventilator" and w.sill is None:
            sill = door_h - height
    if w.sill is not None:
        sill = float(w.sill)
    return sill, sill + height


@dataclass
class Storey:
    name: str
    height_mm: float | None = None  # floor-to-floor; None = the rules' default


@dataclass
class Stair:
    id: str
    room: str  # the staircase room on the lower storey; the stair climbs to the storey above
    direction: str  # N/S/E/W: which way you walk up the first flight
    shape: str = "U"  # "straight", "L" or "U" (dog-leg)
    side: str = "left"  # U/L: which way it turns; straight: which wall it runs along
    width: float | None = None  # flight width; None = rules default
    tread: float | None = None  # going per step; None = rules default
    start: float | None = None  # mm from the room's start edge to the first step; None = a full landing
    first_flight: int | None = None  # U/L: risers in the first flight; None = half of them
    winders: bool = False  # U/L: turn on winders (tapered steps round the corner) instead of a landing


@dataclass
class Furniture:
    id: str
    room: str  # the room it stands in
    kind: str  # bed, sofa, dining_table, wc, ... (furniture.KINDS)
    x: float  # centre of the footprint, mm from the room's inside south-west corner (inside faces of the walls)
    y: float
    w: float  # footprint along x, mm
    d: float  # footprint along y, mm
    facing: str = "N"  # N/S/E/W: the way its front faces (a bed's foot, a sofa's seat); its back is the other way
    height: float | None = None  # mm; None = the kind's usual height
    label: str = ""
    outline: list = field(default_factory=list)  # linework from a source drawing: polylines, mm from the centre
    shape: list = field(default_factory=list)  # footprint from a source drawing: one ring, mm from the centre
    material: str | None = None  # this piece's own material id; None = its kind's, or its slot's finish


@dataclass
class Element:
    """A building element of a kind from elements.kinds (a column, a chajja, a shaft, a beam, a light point).
    Which placement fields count depends on the kind's bucket: point and symbol elements use x, y (the centre, in
    plan mm: the building's grid, not a room's); wall elements over or room + side; area elements room or rect;
    line elements path or ends. Every element is on one storey."""
    id: str  # its tag: the kind's prefix and a number (C1, C2 ...)
    kind: str
    x: float = 0.0
    y: float = 0.0
    storey: int = 0
    rotation: int = 0  # point: 0 or 90 (a quarter turn swaps width and depth); symbol: degrees anticlockwise
    w: float | None = None  # mm; None = the kind's usual size
    d: float | None = None
    h: float | None = None  # mm; None = the kind's usual height (for a column: up to the floor above)
    label: str = ""
    # wall elements: over a door or window (its id), or along a side of a room; length None = the opening plus the
    # kind's overhang each side, or the whole side
    over: str | None = None
    room: str | None = None  # wall elements: the room whose side it runs along; area elements: the room it fills ('*': the whole storey)
    side: str | None = None
    part: int = 0
    position: float = 0.5
    length: float | None = None
    rect: list | None = None  # area elements: [x, y, w, h] in plan mm, instead of a room
    to_storey: int | None = None  # area voids (a shaft): the highest storey it passes through; None = the top one
    path: list | None = None  # line elements: [[x, y], ...] in plan mm
    ends: list | None = None  # line elements: two element ids (columns) it runs between, followed as they move
    material: str | None = None  # this element's own material id; None = its kind's, or its slot's finish


@dataclass
class Dimension:
    """A dimension of the plan's own, between two points: each [x, y] in plan mm, or a reference that follows its
    item when it moves: an element's id (its centre, 'C3'), a door's or window's id (its centre; 'W1.start' and
    'W1.end' for its jambs), or a grid line ('grid:2', 'grid:B'). along: x (horizontal), y (vertical) or aligned
    (the straight distance). offset: how far the dimension line stands off the first point, plan mm."""
    id: str
    a: list | str
    b: list | str
    storey: int = 0
    along: str = "x"
    offset: float = 800.0


@dataclass
class Section:
    """A section cut through the whole building along a straight line: x = a constant (a north-south cut) or
    y = a constant (east-west), looking one way (look: N/S for a y cut, E/W for an x cut). Its label is the letter on
    the drawing (section A-A)."""
    id: str
    label: str
    x: float | None = None
    y: float | None = None
    look: str = "N"


@dataclass
class Plan:
    name: str = "Untitled plan"
    plot_w: float | None = None  # optional plot boundary, mm
    plot_h: float | None = None
    rooms: list[Room] = field(default_factory=list)
    doors: list[Door] = field(default_factory=list)
    windows: list[Window] = field(default_factory=list)
    storeys: list[Storey] = field(default_factory=list)
    stairs: list[Stair] = field(default_factory=list)
    furniture: list[Furniture] = field(default_factory=list)
    elements: list[Element] = field(default_factory=list)
    sections: list[Section] = field(default_factory=list)
    dimensions: list[Dimension] = field(default_factory=list)
    roof: dict | None = None  # a pitched roof over the top storey (roof.py): kind, pitch_deg, overhang_mm, ridge, falls
    location: dict | None = None  # the site on the globe (sun.py): latitude, longitude, utc_offset, north_deg
    notes: str = ""

    # ---- lookup -------------------------------------------------------------
    def room(self, name: str) -> Room:
        for r in self.rooms:
            if r.name.lower() == name.lower():
                return r
        raise KeyError(f"no room named {name!r}; rooms are {[r.name for r in self.rooms]}")

    def has_room(self, name: str) -> bool:
        return any(r.name.lower() == name.lower() for r in self.rooms)

    def next_id(self, prefix: str) -> str:
        used = {d.id for d in self.doors} | {w.id for w in self.windows} | {s.id for s in self.stairs} | {f.id for f in self.furniture} | {e.id for e in self.elements} | {s.id for s in self.sections} | {d.id for d in self.dimensions}
        i = 1
        while f"{prefix}{i}" in used:
            i += 1
        return f"{prefix}{i}"

    # ---- io -----------------------------------------------------------------
    def to_dict(self) -> dict:
        d = asdict(self)
        for x in d["furniture"] + d["elements"]:
            if not x.get("material"):  # written only when used: an earlier version can open every other plan
                x.pop("material", None)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Plan":
        return cls(
            name=d.get("name", "Untitled plan"),
            plot_w=d.get("plot_w"),
            plot_h=d.get("plot_h"),
            rooms=[Room(**r) for r in d.get("rooms", [])],
            doors=[Door(**x) for x in d.get("doors", [])],
            windows=[Window(**x) for x in d.get("windows", [])],
            storeys=[Storey(**x) for x in d.get("storeys", [])],
            stairs=[Stair(**x) for x in d.get("stairs", [])],
            furniture=[Furniture(**x) for x in d.get("furniture", [])],
            elements=[Element(**x) for x in d.get("elements", [])],
            sections=[Section(**x) for x in d.get("sections", [])],
            dimensions=[Dimension(**x) for x in d.get("dimensions", [])],
            roof=d.get("roof"),
            location=d.get("location"),
            notes=d.get("notes", ""),
        )

    def save(self, path: str | Path) -> Path:
        return self.write(path, json.dumps(self.to_dict(), indent=2))

    @staticmethod
    def write(path: str | Path, text: str) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")  # whole or not at all: the app and Claude read it meanwhile
        try:
            tmp.write_text(text, encoding="utf-8")
            for i in range(10):
                try:
                    tmp.replace(p)
                    return p
                except PermissionError:  # Windows: someone is reading it this moment
                    time.sleep(0.02 * (i + 1))
            p.write_text(text, encoding="utf-8")
        finally:
            tmp.unlink(missing_ok=True)
        return p

    @classmethod
    def load(cls, path: str | Path) -> "Plan":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8-sig")))


# ---- storeys ------------------------------------------------------------------

def storey_count(plan: Plan) -> int:
    return max(len(plan.storeys), max((r.storey for r in plan.rooms), default=0) + 1, 1)


def storey_name(plan: Plan, s: int) -> str:
    if s < len(plan.storeys):
        return plan.storeys[s].name
    return DEFAULT_STOREY_NAMES[s] if s < len(DEFAULT_STOREY_NAMES) else f"Floor {s}"


def floor_to_floor(plan: Plan, rules: dict, s: int) -> float:
    if s < len(plan.storeys) and plan.storeys[s].height_mm:
        return float(plan.storeys[s].height_mm)
    cfg = rules.get("storeys", {}).get("floor_to_floor_mm")
    return float(cfg) if cfg else float(rules["model3d"]["wall_height_mm"] + rules["model3d"]["slab_mm"])


def plinth(rules: dict) -> float:
    """How far the ground floor's level stands above the ground outside, mm."""
    return float(rules.get("storeys", {}).get("plinth_mm") or 0)


def level_text(mm: float) -> str:
    """A level as drawings write it, in metres from the ground floor's level: +3.150, ±0.000, -0.450."""
    if abs(mm) < 0.5:
        return "±0.000"
    return f"{'+' if mm > 0 else '-'}{abs(mm) / 1000:.3f}"


def elevation(plan: Plan, rules: dict, s: int) -> float:
    return sum(floor_to_floor(plan, rules, i) for i in range(s))


def wall_height(plan: Plan, rules: dict, s: int) -> float:
    """Clear height of a storey's walls: floor-to-floor minus the slab above."""
    return floor_to_floor(plan, rules, s) - rules["model3d"]["slab_mm"]


def storey_plan(plan: Plan, s: int) -> Plan:
    """The rooms, doors, windows, stairs, furniture and elements of one storey, as a plan of its own (rooms are shared, not copied)."""
    names = {r.name.lower() for r in plan.rooms if r.storey == s}
    return Plan(
        name=plan.name,
        plot_w=plan.plot_w if s == 0 else None,
        plot_h=plan.plot_h if s == 0 else None,
        rooms=[r for r in plan.rooms if r.storey == s],
        doors=[d for d in plan.doors if d.room_a.lower() in names and (d.room_b.lower() == OUTSIDE or d.room_b.lower() in names)],
        windows=[w for w in plan.windows if w.room.lower() in names],
        storeys=plan.storeys,
        stairs=[st for st in plan.stairs if st.room.lower() in names],
        furniture=[f for f in plan.furniture if f.room.lower() in names],
        elements=[e for e in plan.elements if e.storey == s],
        sections=plan.sections,
        dimensions=plan.dimensions,
        roof=plan.roof,
        location=plan.location,
        notes=plan.notes,
    )


# ---- geometry -----------------------------------------------------------------

EPS = 0.5  # mm tolerance


@dataclass
class WallSeg:
    orient: str  # "H", "V" or "A" (any other angle; see lines.py)
    coord: float
    start: float
    end: float
    rooms: tuple[str, ...]  # one name = exterior, two = interior
    angle: float = 0.0  # degrees, for "A" lines

    @property
    def exterior(self) -> bool:
        return len(self.rooms) == 1


INSIDE = {"S": 1, "W": 1, "N": -1, "E": -1}  # which side of an edge's line the room lies on


def wall_segments(plan: Plan) -> list[WallSeg]:
    """Split every room edge at every breakpoint on its line, then merge runs that border the same rooms. Where a
    room's own rectangles meet (one room on both sides of the line) there is no wall. Lines at any angle work the
    same way (lines.py): two rooms share a slanting wall when their edges lie on one line."""
    from .lines import key

    lines: dict[tuple, list[tuple[float, float, str, int]]] = {}
    exact: dict[tuple, float] = {}
    for r in plan.rooms:
        for o, ang, c, s, e, inside, _, _ in r.edges():
            k = (r.storey, *key(o, ang, c))
            lines.setdefault(k, []).append((s, e, r.name, inside))
            exact.setdefault(k, c)

    segs: list[WallSeg] = []
    for k, spans in sorted(lines.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2], kv[0][3])):
        _storey, o, ang, c = k
        if o == "A":
            c = exact[k]
        pts = sorted({round(v, 3) for s, e, _, _ in spans for v in (s, e)})
        run: WallSeg | None = None
        for a, b in zip(pts, pts[1:]):
            mid = (a + b) / 2
            here = [(n, k) for s, e, n, k in spans if s - EPS <= mid <= e + EPS]
            owners = tuple(sorted({n for n, _ in here}))
            if len(owners) == 1 and {k for _, k in here} == {1, -1}:
                owners = ()  # inside one room: two of its rectangles meet here
            if not owners:
                if run:
                    segs.append(run)
                    run = None
                continue
            if run and run.rooms == owners and abs(run.end - a) < EPS:
                run.end = b
            else:
                if run:
                    segs.append(run)
                run = WallSeg(o, c, a, b, owners, ang)
        if run:
            segs.append(run)
    return segs


def room_type_rules(rules: dict, rtype: str) -> dict:
    types = rules.get("room_types", {})
    merged = dict(types.get("default", {}))
    merged.update(types.get(rtype, {}))
    return merged


def wall_thickness(seg: WallSeg, rules: dict, plan: Plan | None = None) -> float:
    w = rules["walls"]
    if not seg.exterior:
        return w["interior_mm"]
    if plan is not None:
        override = room_type_rules(rules, plan.room(seg.rooms[0]).type).get("exterior_wall_mm")
        if override:
            return override
    return w["exterior_mm"]


def side_thickness(plan: Plan, room: Room, side: str, rules: dict) -> float:
    """Thickest wall along one side of a room (a side can be part exterior, part interior). An outline room: its
    thickest wall."""
    if room.outline:
        return max((wall_thickness(sg, rules, plan) for sg in wall_segments(plan) if room.name in sg.rooms), default=0.0)
    o, c, s, e = room.edge(side)
    best = 0.0
    for seg in wall_segments(plan):
        if seg.orient == o and abs(seg.coord - c) < EPS and seg.start < e - EPS and seg.end > s + EPS and room.name in seg.rooms:
            best = max(best, wall_thickness(seg, rules, plan))
    return best


def clear_rect(plan: Plan, room: Room, rules: dict) -> tuple[float, float, float, float]:
    """Inside-face rectangle of a room: (x1, y1, x2, y2). An outline room: the bounding box of its floor."""
    if room.outline:
        return clear_poly(plan, room, rules).bounds
    return (
        room.x + side_thickness(plan, room, "W", rules) / 2,
        room.y + side_thickness(plan, room, "S", rules) / 2,
        room.x2 - side_thickness(plan, room, "E", rules) / 2,
        room.y2 - side_thickness(plan, room, "N", rules) / 2,
    )


def label_point(plan: Plan, room: Room, rules: dict) -> tuple[float, float]:
    """Where a room's name goes: the middle of its clear rectangle, or for an outline room the point inside its
    floor farthest from every wall (so a crescent or a wedge still gets its label inside)."""
    if not room.outline:
        x1, y1, x2, y2 = clear_rect(plan, room, rules)
        return ((x1 + x2) / 2, (y1 + y2) / 2)
    from shapely.ops import polylabel

    p = clear_poly(plan, room, rules)
    p = max(getattr(p, "geoms", [p]), key=lambda g: g.area)
    return polylabel(p, tolerance=20).coords[0]


def clear_size(plan: Plan, room: Room, rules: dict) -> tuple[float, float]:
    """(width, depth) inside the walls. An outline room: the sides of the largest rectangle that fits square to the
    grid would be costly; its floor's area over its depth and that depth (so width x depth = the area)."""
    x1, y1, x2, y2 = clear_rect(plan, room, rules)
    if room.outline and y2 > y1:
        return (clear_poly(plan, room, rules).area / (y2 - y1), y2 - y1)
    return (x2 - x1, y2 - y1)


def clear_poly(plan: Plan, room: Room, rules: dict):
    """The room's floor inside its walls, as a shapely shape: for a room of several rectangles, its outline less
    the walls round it (exact even where a side is part wall, part open to another of its rectangles)."""
    from shapely.geometry import LineString, box
    from shapely.ops import unary_union

    from .lines import at

    if not room.parts and not room.outline:
        return box(*clear_rect(plan, room, rules))
    sub = storey_plan(plan, room.storey)
    walls = []
    for seg in wall_segments(sub):
        if room.name in seg.rooms:
            a, b = at(seg, seg.start), at(seg, seg.end)
            walls.append(LineString([a, b]).buffer(wall_thickness(seg, rules, sub) / 2, cap_style="square", join_style="mitre"))
    return room.poly().difference(unary_union(walls)) if walls else room.poly()


def clear_area_m2(plan: Plan, room: Room, rules: dict) -> float:
    if room.parts:
        return clear_poly(plan, room, rules).area / 1e6
    w, h = clear_size(plan, room, rules)
    return max(w, 0) * max(h, 0) / 1e6


def shared_line(a: Room, b: Room) -> tuple | None:
    """Longest wall run two rooms share, at any angle: (orient, angle, coord, start, end, inside of a, side of a or
    None). inside: +1 when a is on the +n side of the line."""
    from .lines import key

    best = None
    eb = [(key(o, g, c), s, e, i) for o, g, c, s, e, i, _, _ in b.edges()]
    for o, g, c, s, e, ia, _, side in a.edges():
        ka = key(o, g, c)
        for kb, sb, ebb, ib in eb:
            if kb != ka or ib == ia:
                continue
            lo, hi = max(s, sb), min(e, ebb)
            if hi - lo > EPS and (best is None or hi - lo > best[4] - best[3]):
                best = (o, g, c, lo, hi, ia, side)
    return best


def shared_span(a: Room, b: Room) -> tuple[str, float, float, float, str] | None:
    """Longest wall run two rooms share: (orientation, coord, start, end, side of a). Rooms with several
    rectangles: the longest run between any of them. (Rooms with an outline: shared_line.)"""
    if a.outline or b.outline:
        sl = shared_line(a, b)
        return None if sl is None else (sl[0], sl[2], sl[3], sl[4], sl[6])
    best = None
    for i in range(len(a.cells())):
        ca_ = a.cell(i) if i else a
        for j in range(len(b.cells())):
            cb_ = b.cell(j) if j else b
            for side_a, side_b in (("E", "W"), ("W", "E"), ("N", "S"), ("S", "N")):
                oa, ca, sa, ea = ca_.edge(side_a)
                _, cb, sb, eb = cb_.edge(side_b)
                if abs(ca - cb) > EPS:
                    continue
                s, e = max(sa, sb), min(ea, eb)
                if e - s > EPS and (best is None or e - s > best[3] - best[2]):
                    best = (oa, ca, s, e, side_a)
    return best


@dataclass
class OpeningGeom:
    id: str
    kind: str  # "door", "opening", "window"
    orient: str
    coord: float
    start: float
    end: float
    span_start: float  # the wall run the opening was placed on
    span_end: float
    item: Door | Window
    angle: float = 0.0  # degrees, for "A" lines (lines.py)
    into: int = 1  # +1 when the window's room (or a door's room_a) is on the +n side of the line
    piece: int = 0  # a window on a curved wall is one piece per facet: which one, of how many
    pieces: int = 1
    run_len: float = 0.0  # a piece's whole wall, round the curve, and where the window starts on it (0 if straight)
    run_at: float = 0.0


def _outline_wall(room: Room, side: str) -> list[tuple]:
    """The facets of one wall of an outline room, in order round the room: [(p, q), ...]. side: 'edge:3' (the
    outline edge from point 3 to point 4, counting from 0) or a compass side (N, NE, E, SE, S, SW, W, NW): the
    wall facing most nearly that way, the longer one on a tie."""
    import math

    from .lines import side_vector

    groups = room.walls()
    s = (side or "").strip()
    if s.lower().startswith("edge:"):
        try:
            k = int(s[5:])
        except ValueError:
            raise ValueError(f"{s!r}: an edge is edge:<number>, counting the outline's points from 0") from None
        if k not in groups:
            raise ValueError(f"{room.name}'s outline has edges 0 to {len(room.outline) - 1}; no edge {k}")
        return groups[k]
    v = side_vector(s)
    if v is None:
        raise ValueError(f"side must be N, NE, E, SE, S, SW, W, NW or edge:<number> for {room.name}, which has an outline")
    best, score = None, None
    for k, facets in groups.items():
        length = sum(math.dist(p, q) for p, q in facets)
        ox = sum((q[1] - p[1]) for p, q in facets) / length  # outward (to the right of anticlockwise travel), length-weighted
        oy = sum(-(q[0] - p[0]) for p, q in facets) / length
        norm = math.hypot(ox, oy) or 1.0
        sc = (round((ox * v[0] + oy * v[1]) / norm, 3), length)
        if score is None or sc > score:
            best, score = facets, sc
    return best


def _place_on_facets(item, facets: list[tuple], kind: str, room_name: str) -> list[OpeningGeom]:
    """An opening on a wall of one or more straight facets (a curved wall), centred at `position` of its length:
    one OpeningGeom per facet it covers."""
    import math

    from .lines import classify, frame

    lens = [math.dist(p, q) for p, q in facets]
    total = sum(lens)
    width = min(item.width, total)
    centre = min(max(total * item.position, width / 2), total - width / 2)
    lo, hi = centre - width / 2, centre + width / 2
    pieces, acc = [], 0.0
    for (p, q), L in zip(facets, lens):
        a, b = max(lo, acc), min(hi, acc + L)
        if b - a > 1.0:
            o, ang, c, sp, sq = classify(p, q)
            fwd = 1 if sq >= sp else -1
            pa, pb = sp + fwd * (a - acc), sp + fwd * (b - acc)
            (_, _), (nx, ny) = frame(o, ang)
            left = (-(q[1] - p[1]), q[0] - p[0])
            inside = 1 if left[0] * nx + left[1] * ny > 0 else -1
            pieces.append(OpeningGeom(item.id, kind, o, c, min(pa, pb), max(pa, pb), min(sp, sq), max(sp, sq), item, ang, inside))
        acc += L
    for k, pc in enumerate(pieces):
        pc.piece, pc.pieces = k, len(pieces)
        if len(facets) > 1:
            pc.run_len, pc.run_at = total, lo
    if not pieces:
        raise ValueError(f"{item.id} does not fit on that wall of {room_name}")
    return pieces


def opening_geoms(plan: Plan, item: Door | Window) -> list[OpeningGeom]:
    """Where a door or window sits: one piece, or one per facet of a curved wall. Raises ValueError if it cannot
    be placed at all."""
    if isinstance(item, Window):
        r = plan.room(item.room)
        kind, side, part = "window", item.side, item.part
    else:
        r = plan.room(item.room_a)
        kind = item.kind
        if item.room_b.lower() == OUTSIDE:
            if not item.side:
                raise ValueError(f"door {item.id} goes outside, so it needs a side (N/S/E/W) of {r.name}")
            side, part = item.side, item.part
        else:
            sl = shared_line(r, plan.room(item.room_b))
            if sl is None:
                raise ValueError(f"{item.room_a} and {item.room_b} share no wall, so no door can join them")
            o, ang, c, s, e, inside, _ = sl
            return [_centre(item, kind, o, c, s, e, ang, inside)]
    if r.outline:
        facets = _outline_wall(r, side)
        if kind != "window" and len(facets) > 1:
            raise ValueError(f"{item.id}: a door needs a straight wall; that wall of {r.name} is curved")
        return _place_on_facets(item, facets, kind, r.name)
    o, c, s, e = r.edge(side, part)
    return [_centre(item, kind, o, c, s, e, 0.0 if o == "H" else 90.0, INSIDE[side.upper()])]


def _centre(item, kind: str, o: str, c: float, s: float, e: float, ang: float, inside: int) -> OpeningGeom:
    width = min(item.width, e - s)
    centre = s + (e - s) * item.position
    centre = min(max(centre, s + width / 2), e - width / 2)
    return OpeningGeom(item.id, kind, o, c, centre - width / 2, centre + width / 2, s, e, item, ang, inside)


def opening_geom(plan: Plan, item: Door | Window) -> OpeningGeom:
    """Where a door or window sits (the middle piece of one on a curved wall)."""
    pcs = opening_geoms(plan, item)
    return pcs[len(pcs) // 2]


def all_openings(plan: Plan) -> tuple[list[OpeningGeom], list[str]]:
    out, problems = [], []
    for item in [*plan.doors, *plan.windows]:
        try:
            out += opening_geoms(plan, item)
        except (ValueError, KeyError) as e:
            problems.append(f"{item.id}: {e}")
    return out, problems


def footprint(plan: Plan) -> tuple[float, float, float, float] | None:
    if not plan.rooms:
        return None
    bs = [r.bounds() for r in plan.rooms]
    return (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))
