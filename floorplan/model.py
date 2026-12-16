"""Plan model: rooms, doors and windows as plain data, plus the wall geometry derived from them.

Units are millimetres. Origin is bottom-left, x runs east, y runs north.
A room is an axis-aligned rectangle measured on wall centrelines; rooms tile the
footprint. Walls are not drawn by hand: every room edge becomes wall, an edge two
rooms share is an interior wall, an edge only one room has is an exterior wall.

A room that isn't a rectangle (an L-shaped living room, a T-shaped hall) is its main rectangle plus `parts`:
more rectangles [x, y, w, h] that join it edge to edge. Where two pieces of one room meet there is no wall, so
the room is one space; its area, floor and outline are the union of its pieces.
"""

from __future__ import annotations

import json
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

    @property
    def x2(self) -> float:
        return self.x + self.w

    @property
    def y2(self) -> float:
        return self.y + self.h

    def cells(self) -> list[tuple[float, float, float, float]]:
        """Every rectangle of the room, the main one first: (x, y, w, h)."""
        return [(self.x, self.y, self.w, self.h), *[tuple(float(v) for v in p) for p in self.parts]]

    def cell(self, i: int) -> "Room":
        """One rectangle of the room, as a plain rectangular room of the same name."""
        cs = self.cells()
        if not 0 <= i < len(cs):
            raise ValueError(f"{self.name} has {len(cs)} part{'s' if len(cs) > 1 else ''} (0 to {len(cs) - 1}); no part {i}")
        return Room(self.name, self.type, *cs[i], self.storey)

    def bounds(self) -> tuple[float, float, float, float]:
        cs = self.cells()
        return (min(c[0] for c in cs), min(c[1] for c in cs), max(c[0] + c[2] for c in cs), max(c[1] + c[3] for c in cs))

    def poly(self):
        """The room's outline on wall centrelines, as a shapely shape."""
        from shapely.geometry import box
        from shapely.ops import unary_union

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
        return asdict(self)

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
            notes=d.get("notes", ""),
        )

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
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
        notes=plan.notes,
    )


# ---- geometry -----------------------------------------------------------------

EPS = 0.5  # mm tolerance


@dataclass
class WallSeg:
    orient: str  # "H" or "V"
    coord: float
    start: float
    end: float
    rooms: tuple[str, ...]  # one name = exterior, two = interior

    @property
    def exterior(self) -> bool:
        return len(self.rooms) == 1


INSIDE = {"S": 1, "W": 1, "N": -1, "E": -1}  # which side of an edge's line the room lies on


def wall_segments(plan: Plan) -> list[WallSeg]:
    """Split every room edge at every breakpoint on its line, then merge runs that border the same rooms. Where a
    room's own rectangles meet (one room on both sides of the line) there is no wall."""
    lines: dict[tuple[str, float], list[tuple[float, float, str, int]]] = {}
    for r in plan.rooms:
        for i in range(len(r.cells())):
            cell = r.cell(i) if i else r
            for side in SIDES:
                o, c, s, e = cell.edge(side)
                lines.setdefault((r.storey, o, round(c, 3)), []).append((s, e, r.name, INSIDE[side]))

    segs: list[WallSeg] = []
    for (_storey, o, c), spans in sorted(lines.items()):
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
                run = WallSeg(o, c, a, b, owners)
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
    """Thickest wall along one side of a room (a side can be part exterior, part interior)."""
    o, c, s, e = room.edge(side)
    best = 0.0
    for seg in wall_segments(plan):
        if seg.orient == o and abs(seg.coord - c) < EPS and seg.start < e - EPS and seg.end > s + EPS and room.name in seg.rooms:
            best = max(best, wall_thickness(seg, rules, plan))
    return best


def clear_rect(plan: Plan, room: Room, rules: dict) -> tuple[float, float, float, float]:
    """Inside-face rectangle of a room: (x1, y1, x2, y2)."""
    return (
        room.x + side_thickness(plan, room, "W", rules) / 2,
        room.y + side_thickness(plan, room, "S", rules) / 2,
        room.x2 - side_thickness(plan, room, "E", rules) / 2,
        room.y2 - side_thickness(plan, room, "N", rules) / 2,
    )


def clear_size(plan: Plan, room: Room, rules: dict) -> tuple[float, float]:
    x1, y1, x2, y2 = clear_rect(plan, room, rules)
    return (x2 - x1, y2 - y1)


def clear_poly(plan: Plan, room: Room, rules: dict):
    """The room's floor inside its walls, as a shapely shape: for a room of several rectangles, its outline less
    the walls round it (exact even where a side is part wall, part open to another of its rectangles)."""
    from shapely.geometry import LineString, box
    from shapely.ops import unary_union

    if not room.parts:
        return box(*clear_rect(plan, room, rules))
    sub = storey_plan(plan, room.storey)
    walls = []
    for seg in wall_segments(sub):
        if room.name in seg.rooms:
            a, b = ((seg.start, seg.coord), (seg.end, seg.coord)) if seg.orient == "H" else ((seg.coord, seg.start), (seg.coord, seg.end))
            walls.append(LineString([a, b]).buffer(wall_thickness(seg, rules, sub) / 2, cap_style="square", join_style="mitre"))
    return room.poly().difference(unary_union(walls)) if walls else room.poly()


def clear_area_m2(plan: Plan, room: Room, rules: dict) -> float:
    if room.parts:
        return clear_poly(plan, room, rules).area / 1e6
    w, h = clear_size(plan, room, rules)
    return max(w, 0) * max(h, 0) / 1e6


def shared_span(a: Room, b: Room) -> tuple[str, float, float, float, str] | None:
    """Longest wall run two rooms share: (orientation, coord, start, end, side of a). Rooms with several
    rectangles: the longest run between any of them."""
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


def opening_geom(plan: Plan, item: Door | Window) -> OpeningGeom:
    """Where a door or window sits. Raises ValueError if it cannot be placed at all."""
    if isinstance(item, Window):
        r = plan.room(item.room)
        o, c, s, e = r.edge(item.side, item.part)
        kind = "window"
    else:
        a = plan.room(item.room_a)
        kind = item.kind
        if item.room_b.lower() == OUTSIDE:
            if not item.side:
                raise ValueError(f"door {item.id} goes outside, so it needs a side (N/S/E/W) of {a.name}")
            o, c, s, e = a.edge(item.side, item.part)
        else:
            span = shared_span(a, plan.room(item.room_b))
            if span is None:
                raise ValueError(f"{item.room_a} and {item.room_b} share no wall, so no door can join them")
            o, c, s, e, _ = span
    width = min(item.width, e - s)
    centre = s + (e - s) * item.position
    centre = min(max(centre, s + width / 2), e - width / 2)
    return OpeningGeom(item.id, kind, o, c, centre - width / 2, centre + width / 2, s, e, item)


def all_openings(plan: Plan) -> tuple[list[OpeningGeom], list[str]]:
    out, problems = [], []
    for item in [*plan.doors, *plan.windows]:
        try:
            out.append(opening_geom(plan, item))
        except (ValueError, KeyError) as e:
            problems.append(f"{item.id}: {e}")
    return out, problems


def footprint(plan: Plan) -> tuple[float, float, float, float] | None:
    if not plan.rooms:
        return None
    bs = [r.bounds() for r in plan.rooms]
    return (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))
