"""Plan model: rooms, doors and windows as plain data, plus the wall geometry derived from them.

Units are millimetres. Origin is bottom-left, x runs east, y runs north.
A room is an axis-aligned rectangle measured on wall centrelines; rooms tile the
footprint. Walls are not drawn by hand: every room edge becomes wall, an edge two
rooms share is an interior wall, an edge only one room has is an exterior wall.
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

    @property
    def x2(self) -> float:
        return self.x + self.w

    @property
    def y2(self) -> float:
        return self.y + self.h

    def edge(self, side: str) -> tuple[str, float, float, float]:
        """(orientation, line coordinate, start, end). 'H' lines are y=const, 'V' lines are x=const."""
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


@dataclass
class Window:
    id: str
    room: str
    side: str
    width: float
    position: float = 0.5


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
        used = {d.id for d in self.doors} | {w.id for w in self.windows} | {s.id for s in self.stairs} | {f.id for f in self.furniture}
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


def elevation(plan: Plan, rules: dict, s: int) -> float:
    return sum(floor_to_floor(plan, rules, i) for i in range(s))


def wall_height(plan: Plan, rules: dict, s: int) -> float:
    """Clear height of a storey's walls: floor-to-floor minus the slab above."""
    return floor_to_floor(plan, rules, s) - rules["model3d"]["slab_mm"]


def storey_plan(plan: Plan, s: int) -> Plan:
    """The rooms, doors, windows and stairs of one storey, as a plan of its own (rooms are shared, not copied)."""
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


def wall_segments(plan: Plan) -> list[WallSeg]:
    """Split every room edge at every breakpoint on its line, then merge runs that border the same rooms."""
    lines: dict[tuple[str, float], list[tuple[float, float, str]]] = {}
    for r in plan.rooms:
        for side in SIDES:
            o, c, s, e = r.edge(side)
            lines.setdefault((r.storey, o, round(c, 3)), []).append((s, e, r.name))

    segs: list[WallSeg] = []
    for (_storey, o, c), spans in sorted(lines.items()):
        pts = sorted({round(v, 3) for s, e, _ in spans for v in (s, e)})
        run: WallSeg | None = None
        for a, b in zip(pts, pts[1:]):
            mid = (a + b) / 2
            owners = tuple(sorted({n for s, e, n in spans if s - EPS <= mid <= e + EPS}))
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


def clear_area_m2(plan: Plan, room: Room, rules: dict) -> float:
    w, h = clear_size(plan, room, rules)
    return max(w, 0) * max(h, 0) / 1e6


def shared_span(a: Room, b: Room) -> tuple[str, float, float, float, str] | None:
    """Longest wall run two rooms share: (orientation, coord, start, end, side of a)."""
    best = None
    for side_a, side_b in (("E", "W"), ("W", "E"), ("N", "S"), ("S", "N")):
        oa, ca, sa, ea = a.edge(side_a)
        _, cb, sb, eb = b.edge(side_b)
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
        o, c, s, e = r.edge(item.side)
        kind = "window"
    else:
        a = plan.room(item.room_a)
        kind = item.kind
        if item.room_b.lower() == OUTSIDE:
            if not item.side:
                raise ValueError(f"door {item.id} goes outside, so it needs a side (N/S/E/W) of {a.name}")
            o, c, s, e = a.edge(item.side)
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
    return (
        min(r.x for r in plan.rooms),
        min(r.y for r in plan.rooms),
        max(r.x2 for r in plan.rooms),
        max(r.y2 for r in plan.rooms),
    )
