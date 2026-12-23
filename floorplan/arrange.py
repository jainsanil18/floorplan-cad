"""Moving things by hand: what the app's 2D and 3D views let a person drag, and what a drag, a turn and an undo do.

Free things can be dragged: furniture, and elements that stand somewhere of their own (columns, symbols, areas given
as a rectangle, runs given as a path). What follows something else (a chajja over a window, a beam between columns, a
floor that fills its room) moves with that and is left out. Distances are millimetres; the drawing's x includes the
gap between storeys, which are drawn side by side.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from shapely.geometry import Point

from . import elements as EL
from . import furniture as FU
from .export import storey_offsets
from .model import Element, Furniture, Plan, clear_rect, footprint, storey_name, storey_plan
from .validate import validate

UNDO_KEEP = 50
_undo: dict[str, list[tuple[str, str]]] = {}  # plan file: (its text before a change, a mark of its text after it)


def _free(plan: Plan, e: Element, kinds: dict) -> bool:
    b = kinds[e.kind]["bucket"] if e.kind in kinds else None
    return b in ("point", "symbol") or bool(b == "area" and e.rect) or bool(b == "line" and e.path)


def _ring(pts) -> list[list[float]]:
    return [[round(float(x), 1), round(float(y), 1)] for x, y in pts]


def items(plan: Plan, rules: dict) -> dict:
    """Everything that can be dragged, biggest first (so small things on top of big ones are picked first), in the
    drawing's millimetres: rings (its outline and holes), lines (its symbol), and for furniture the rooms to snap to."""
    off = storey_offsets(plan, rules)
    kinds, fkinds = EL.all_kinds(rules), FU.all_kinds(rules)
    out, rooms = [], []
    for s in sorted(off):
        sub, dx = storey_plan(plan, s), off[s]
        if not sub.rooms:
            continue  # not drawn
        for r in sub.rooms:
            x1, y1, x2, y2 = clear_rect(sub, r, rules)
            rooms.append({"name": r.name, "storey": s, "box": _ring([(x1 + dx, y1), (x2 + dx, y2)]),
                          "ring": _ring([(x + dx, y) for x, y in r.poly().exterior.coords])})
        for f in sub.furniture:
            if not sub.has_room(f.room):
                continue
            (x1, y1, x2, y2), _ = FU.placed(sub, rules, f)
            lines = [_ring([(x + dx, y) for x, y in ln]) for ln in FU.plan_lines(sub, rules, f)]
            out.append({"id": f.id, "type": "furniture", "storey": s, "area": (x2 - x1) * (y2 - y1), "lines": lines,
                        "name": f.label.strip() or fkinds.get(f.kind, {}).get("label") or f.kind.replace("_", " "),
                        "rings": [_ring([(x1 + dx, y1), (x2 + dx, y1), (x2 + dx, y2), (x1 + dx, y2)])]})
        for g in EL.placed(EL.geoms(plan, rules, s)):
            e = g.el
            if not _free(plan, e, kinds):
                continue
            if g.poly is not None:
                ps = [g.poly] if g.poly.geom_type == "Polygon" else list(g.poly.geoms)
                rings = [list(q.coords) for p in ps for q in (p.exterior, *p.interiors)]
            else:  # a symbol: the box round its strokes
                pts = [p for ln in g.lines for p in ln]
                if not pts:
                    continue
                xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                rings = [[(min(xs), min(ys)), (max(xs), min(ys)), (max(xs), max(ys)), (min(xs), max(ys))]]
            xs, ys = [p[0] for r in rings for p in r], [p[1] for r in rings for p in r]
            out.append({"id": e.id, "type": "element", "storey": s, "name": e.label.strip() or g.info["label"],
                        "area": g.poly.area if g.poly is not None else (max(xs) - min(xs)) * (max(ys) - min(ys)),
                        "rings": [_ring([(x + dx, y) for x, y in r]) for r in rings],
                        "lines": [_ring([(x + dx, y) for x, y in ln]) for ln in g.lines]})
    out.sort(key=lambda i: -i["area"])
    return {"items": out, "rooms": rooms, "offsets": {str(k): v for k, v in off.items()}}


def _find(plan: Plan, rules: dict, iid: str) -> Furniture | Element:
    kinds = EL.all_kinds(rules)
    for it in [*plan.furniture, *plan.elements]:
        if it.id.lower() == str(iid).lower():
            if isinstance(it, Element) and not _free(plan, it, kinds):
                raise ValueError(f"{it.id} follows what it is attached to, so it can't be moved on its own")
            return it
    raise KeyError(f"{iid} isn't in the plan any more")


def _keep_inside(plan: Plan, rules: dict, f: Furniture) -> None:
    """A piece's footprint inside its room's walls, as far as it fits (centred where it is too big)."""
    x1, y1, x2, y2 = clear_rect(storey_plan(plan, plan.room(f.room).storey), plan.room(f.room), rules)
    for at, size, room in (("x", f.w, x2 - x1), ("y", f.d, y2 - y1)):
        v = getattr(f, at)
        setattr(f, at, round(min(max(v, size / 2), room - size / 2) if size <= room else room / 2, 1))


def _storey_at(plan: Plan, off: dict[int, float], x: float, was: int) -> int:
    """Which storey's drawing an x is on; between them, the one it was on."""
    fp = footprint(plan)
    if fp:
        for s, dx in off.items():
            if fp[0] + dx <= x <= fp[2] + dx:
                return s
    return was


def move(plan: Plan, rules: dict, ids: list[str], dx: float, dy: float) -> None:
    """Move these by (dx, dy) in the drawing. Furniture dropped in another room (on any storey's drawing) belongs to
    that room; dropped outside every room, the move is refused."""
    off = storey_offsets(plan, rules)
    for iid in ids:
        it = _find(plan, rules, iid)
        if isinstance(it, Furniture):
            was = plan.room(it.room)
            x1, y1, _, _ = clear_rect(storey_plan(plan, was.storey), was, rules)
            x, y = x1 + it.x + dx + off.get(was.storey, 0), y1 + it.y + dy
            order = sorted(plan.rooms, key=lambda r: r.name != was.name)  # its own room first
            to = next((r for r in order if r.storey in off and r.poly().intersects(Point(x - off[r.storey], y))), None)
            if to is None:
                raise ValueError("Furniture stands in a room: drop it inside one")
            x1, y1, _, _ = clear_rect(storey_plan(plan, to.storey), to, rules)
            it.room, it.x, it.y = to.name, round(x - off[to.storey] - x1, 1), round(y - y1, 1)
            _keep_inside(plan, rules, it)
            continue
        cx, _ = _centre(it)
        s = _storey_at(plan, off, cx + off.get(it.storey, 0) + dx, it.storey)
        _shift(it, dx + off.get(it.storey, 0) - off.get(s, 0), dy)
        it.storey = s


def _points(e: Element) -> list[tuple[float, float]]:
    if e.rect:
        x, y, w, d = e.rect
        return [(x, y), (x + w, y + d)]
    return [(p[0], p[1]) for p in e.path] if e.path else [(e.x, e.y)]


def _centre(e: Element) -> tuple[float, float]:
    xs, ys = zip(*_points(e))
    return (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2


def _shift(e: Element, dx: float, dy: float) -> None:
    if e.rect:
        e.rect = [round(e.rect[0] + dx, 1), round(e.rect[1] + dy, 1), *e.rect[2:]]
    elif e.path:
        e.path = [[round(p[0] + dx, 1), round(p[1] + dy, 1), *p[2:]] for p in e.path]
    else:
        e.x, e.y = round(e.x + dx, 1), round(e.y + dy, 1)


def turn(plan: Plan, rules: dict, ids: list[str]) -> None:
    """Turn each of these a quarter anticlockwise where it stands."""
    kinds = EL.all_kinds(rules)
    for iid in ids:
        it = _find(plan, rules, iid)
        if isinstance(it, Furniture):
            FU.face(it, {"N": "W", "W": "S", "S": "E", "E": "N"}[it.facing])
            _keep_inside(plan, rules, it)
        elif it.rect:
            (cx, cy), (w, d) = _centre(it), it.rect[2:4]
            it.rect = [round(cx - d / 2, 1), round(cy - w / 2, 1), d, w]
        elif it.path:
            cx, cy = _centre(it)
            it.path = [[round(cx - (p[1] - cy), 1), round(cy + (p[0] - cx), 1), *p[2:]] for p in it.path]
        else:
            it.rotation = (it.rotation + 90) % (180 if kinds[it.kind]["bucket"] == "point" else 360)


# ---- on a plan file --------------------------------------------------------------------------------------------

def _mark(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def undo_count(p: Path) -> int:
    """How many changes can be undone: none once something else (Claude, say) has changed the file since."""
    st = _undo.get(str(p))
    if st and _mark(p.read_text(encoding="utf-8")) != st[-1][1]:
        st.clear()
    return len(st or [])


def change(p: Path, rules: dict, what: str, ids: list[str] | None = None, dx: float = 0, dy: float = 0) -> dict:
    """Do one thing a person did in a view (move, turn or undo) to a plan file and save it. Returns what the rule check
    newly says about the things moved, and how many changes can be undone."""
    key, before = str(p), p.read_text(encoding="utf-8")
    undo_count(p)
    if what == "undo":
        if not _undo.get(key):
            raise ValueError("There is nothing to undo")
        text, _ = _undo[key].pop()
        Plan.write(p, text)
        return {"warnings": [], "undo": len(_undo[key])}
    if not ids:
        raise ValueError("pick something to move first")
    plan = Plan.load(p)
    old = {str(i) for i in validate(plan, rules)}
    if what == "move":
        move(plan, rules, ids, float(dx), float(dy))
    elif what == "turn":
        turn(plan, rules, ids)
    else:
        raise ValueError(f"unknown change {what!r}")
    plan.save(p)
    _undo.setdefault(key, []).append((before, _mark(p.read_text(encoding="utf-8"))))
    del _undo[key][:-UNDO_KEEP]
    low = {i.lower() for i in ids}
    new = [i.message if i.message.startswith("this ") else f"{i.where} {i.message}" for i in validate(plan, rules) if str(i) not in old and low & set(i.where.lower().replace("/", " ").split())]
    return {"warnings": new[:3], "undo": len(_undo[key]), "names": [_name(plan, rules, i) for i in ids]}


def _name(plan: Plan, rules: dict, iid: str) -> str:
    it = _find(plan, rules, iid)
    where = plan.room(it.room).name if isinstance(it, Furniture) else storey_name(plan, it.storey)
    return f"{it.id} · {where}"
