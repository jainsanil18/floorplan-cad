"""Import a 2D floor plan drawn in AutoCAD (or any CAD program that writes DXF) as rooms.

What it reads:
  rooms   closed polylines and hatches that are (near) axis-aligned rectangles, or rectilinear
          shapes it can split into rectangles (an L-shaped living room becomes two rooms joined by
          an opening). Outlines that wrap several rooms (building outline, plot, sheet border) and
          small shapes inside a room (furniture, fixtures) are skipped.
  names   TEXT / MTEXT inside each room: the line with the most letters is the name, lines that are
          just numbers, areas or sizes are ignored. The room type is guessed from the name.
  units   $INSUNITS, or a guess from typical room sizes when the drawing has none.
  storeys each block insert that holds two or more rooms is a storey (the floor plan engine's own
          multi-storey DXF works this way), or split_storeys=True for floors drawn side by side.

Architects usually draw room outlines on the inside faces of the walls. When rooms are separated by
wall-thick gaps the importer moves both edges to the wall's centre line, and pushes outside edges out
by half the exterior wall, so the plan comes out on wall centre lines like everything else here.

Drawings with no closed room outlines (walls as pairs of lines, rooms only as labels, the way most
architects draw) are read by wallplan.py instead, which also finds doors, windows and the staircase.
method="auto" tries both and keeps the one that finds more of the drawing's labelled rooms.
"""

from __future__ import annotations

import fnmatch
import math
import re
from dataclasses import dataclass
from pathlib import Path

import ezdxf
from shapely.geometry import Point, Polygon, box

from .model import Door, Plan, Room, Storey, room_type_rules, shared_span

INSUNITS_MM = {1: 25.4, 2: 304.8, 4: 1.0, 5: 10.0, 6: 1000.0, 14: 100.0}
UNIT_NAMES = {1: "inches", 2: "feet", 4: "mm", 5: "cm", 6: "m", 14: "dm"}
ROOM_LAYER = re.compile(r"room|area|space|carpet", re.I)
TYPE_WORDS = [
    ("staircase", r"stair|steps"),
    ("balcony", r"balcon|terrace|deck|sit-?out|veranda|porch|patio"),
    ("bathroom", r"bath|shower|ensuite|en-suite"),
    ("toilet", r"toilet|\bw\.?c\b|powder"),
    ("kitchen", r"kitchen|pantry|cook"),
    ("living", r"living|lounge|drawing|family|great room|sitting"),
    ("dining", r"dining"),
    ("bedroom", r"bed|master|guest|kids|nursery"),
    ("study", r"study|office|library|work"),
    ("foyer", r"foyer|entry|entrance|vestibule|porch"),
    ("corridor", r"corridor|passage|lobby|hall|landing|gallery"),
    ("utility", r"utility|wash|laundry|laundary|service"),
    ("store", r"store|storage|closet|dress|wardrobe|puja|pooja|prayer|shoe|lift|elevator|shaft|duct"),
]
NOT_A_NAME = re.compile(r"^[\s\d.,:;x×X'\"()+\-/=@]*(m²|m2|sq\.?\s*m|sq\.?\s*ft|sft|sqft|ft|mm|cm|m)?[\s\d.,x×'\"()]*$", re.I)


NOT_NAMES = {"UP", "DN", "DOWN", "N", "S", "E", "W", "NORTH", "FFL", "SFL", "LVL", "OPEN", "OTS"}  # stair arrows, north points, levels


@dataclass
class Shape:
    poly: Polygon
    layer: str
    kind: str  # polyline or hatch


def _room_type(name: str) -> str:
    low = name.lower()
    for t, pat in TYPE_WORDS:
        if re.search(pat, low):
            return t
    return "default"


def _ring(points) -> Polygon | None:
    pts = [(float(p[0]), float(p[1])) for p in points]
    if len(pts) >= 2 and math.dist(pts[0], pts[-1]) < 1e-6:
        pts = pts[:-1]
    if len(pts) < 3:
        return None
    poly = Polygon(pts).buffer(0)
    if poly.is_empty:
        return None
    if poly.geom_type == "MultiPolygon":
        poly = max(poly.geoms, key=lambda g: g.area)
    return Polygon(poly.exterior)  # holes (a stairwell, a courtyard) do not change the room's outline


def _shapes(entities) -> tuple[list[Shape], list[tuple[float, float, str]], list[dict]]:
    """Closed outlines and text from a list of DXF entities."""
    shapes, texts, skipped = [], [], []
    for e in entities:
        t = e.dxftype()
        layer = e.dxf.get("layer", "0")
        try:
            if t == "LWPOLYLINE":
                pts = list(e.get_points("xyb"))
                closed = e.closed or (len(pts) > 2 and math.dist(pts[0][:2], pts[-1][:2]) < 1e-6)
                if not closed:
                    continue
                if any(abs(p[2]) > 1e-9 for p in pts):
                    skipped.append({"what": "curved outline", "layer": layer, "reason": "arcs in the outline; only straight-sided rooms import"})
                    continue
                poly = _ring(pts)
                if poly is not None:
                    shapes.append(Shape(poly, layer, "polyline"))
            elif t == "POLYLINE" and not e.is_3d_polyline and not e.is_poly_face_mesh and not e.is_polygon_mesh:
                pts = [v.dxf.location for v in e.vertices]
                if e.is_closed or (len(pts) > 2 and math.dist(pts[0][:2], pts[-1][:2]) < 1e-6):
                    poly = _ring(pts)
                    if poly is not None:
                        shapes.append(Shape(poly, layer, "polyline"))
            elif t == "HATCH":
                best = None
                for path in e.paths:
                    if hasattr(path, "vertices"):
                        pts = [(v[0], v[1]) for v in path.vertices]
                    else:
                        pts = [edge.start for edge in path.edges if hasattr(edge, "start")]
                    poly = _ring(pts) if len(pts) >= 3 else None
                    if poly is not None and (best is None or poly.area > best.area):
                        best = poly
                if best is not None:
                    shapes.append(Shape(best, layer, "hatch"))
            elif t == "TEXT":
                p = e.dxf.align_point if (e.dxf.get("halign", 0) or e.dxf.get("valign", 0)) and e.dxf.hasattr("align_point") else e.dxf.insert
                texts.append((p[0], p[1], e.dxf.text))
            elif t == "MTEXT":
                texts.append((e.dxf.insert[0], e.dxf.insert[1], e.plain_text()))
            elif t == "ATTRIB":
                texts.append((e.dxf.insert[0], e.dxf.insert[1], e.dxf.text))
        except (AttributeError, ValueError, TypeError):
            continue
    return shapes, texts, skipped


def _rectangles(poly: Polygon) -> list[tuple[float, float, float, float]] | None:
    """A rectangle's bounds, or a right-angled shape split into rectangles; None if it has sloped sides."""
    x1, y1, x2, y2 = poly.bounds
    if poly.area >= 0.96 * (x2 - x1) * (y2 - y1):
        return [(x1, y1, x2, y2)]
    coords = list(poly.exterior.coords)
    tol = 0.002 * max(x2 - x1, y2 - y1)
    if not all(abs(a[0] - b[0]) < tol or abs(a[1] - b[1]) < tol for a, b in zip(coords, coords[1:])):
        return None  # sloped walls: not rectilinear
    xs = sorted({round(c[0], 3) for c in coords})
    ys = sorted({round(c[1], 3) for c in coords})
    inside = [[poly.contains(Point((xs[i] + xs[i + 1]) / 2, (ys[j] + ys[j + 1]) / 2)) for j in range(len(ys) - 1)] for i in range(len(xs) - 1)]
    # greedy: take each column's runs of cells, then merge equal runs of neighbouring columns
    runs = []
    for i in range(len(xs) - 1):
        j = 0
        while j < len(ys) - 1:
            if inside[i][j]:
                k = j
                while k + 1 < len(ys) - 1 and inside[i][k + 1]:
                    k += 1
                runs.append([xs[i], ys[j], xs[i + 1], ys[k + 1]])
                j = k + 1
            else:
                j += 1
    merged: list[list[float]] = []
    for r in runs:
        for m in merged:
            if m[2] == r[0] and m[1] == r[1] and m[3] == r[3]:
                m[2] = r[2]
                break
        else:
            merged.append(r)
    # prefer few big parts: merge along y too where columns line up
    changed = True
    while changed:
        changed = False
        for a in merged:
            for b in merged:
                if a is not b and a[0] == b[0] and a[2] == b[2] and a[3] == b[1]:
                    a[3] = b[3]
                    merged.remove(b)
                    changed = True
                    break
            if changed:
                break
    return [tuple(m) for m in merged]


def _name_from(texts: list[str]) -> str | None:
    best, score = None, 0
    for t in texts:
        for line in re.split(r"[\n\r]+|\\P", t):
            line = line.strip()
            if not line or NOT_A_NAME.match(line) or line.upper() in NOT_NAMES:
                continue
            letters = sum(c.isalpha() for c in line)
            if letters > score:
                best, score = line, letters
    if best and best.isupper():
        best = best.title()
    return best


def _snap(rects: list[list[float]], ext: list[float], walls: str, max_wall: float = 400, min_overlap: float = 200) -> tuple[str, float | None]:
    """Move edges onto wall centre lines. rects are [x1, y1, x2, y2], changed in place.
    Returns the wall-line mode used and the typical interior wall gap found."""
    pairs = []  # (axis, i, j, gap): rect i's high edge faces rect j's low edge
    for axis in (0, 1):
        o = 1 - axis
        for i, a in enumerate(rects):
            for j, b in enumerate(rects):
                if i == j:
                    continue
                gap = b[axis] - a[axis + 2]
                overlap = min(a[o + 2], b[o + 2]) - max(a[o], b[o])
                if -1 <= gap <= max_wall and overlap >= min_overlap:
                    pairs.append((axis, i, j, gap))
    gaps = [p[3] for p in pairs if p[3] > 30]
    shared = [p for p in pairs if p[3] <= 30]
    if walls == "auto":
        walls = "inner_face" if gaps and len(gaps) >= len(shared) else "centreline"
    typical = sorted(gaps)[len(gaps) // 2] if gaps else None
    if walls == "inner_face":
        moves: dict[tuple[int, int], list[float]] = {}  # edges across a wall: to the wall's centre line
        links: dict[tuple[int, int], list[tuple[int, int]]] = {}  # edges touching with no wall (parts of one room)
        for axis, i, j, gap in pairs:
            if gap > 30:
                mid = (rects[i][axis + 2] + rects[j][axis]) / 2
                moves.setdefault((i, axis + 2), []).append(mid)
                moves.setdefault((j, axis), []).append(mid)
            else:
                links.setdefault((i, axis + 2), []).append((j, axis))
                links.setdefault((j, axis), []).append((i, axis + 2))
        for i, r in enumerate(rects):
            for k in range(4):
                if (i, k) not in moves and (i, k) not in links:
                    r[k] += ext[i] / 2 if k >= 2 else -ext[i] / 2  # outside face of the room: out to the wall centre
        for (i, k), mids in moves.items():
            rects[i][k] = sum(mids) / len(mids)
        for (i, k), partners in links.items():
            if (i, k) not in moves:
                moved = [rects[j][m] for j, m in partners if (j, m) in moves]
                if moved:
                    rects[i][k] = sum(moved) / len(moved)
    # line up edges that are meant to be the same wall
    for axis in (0, 1):
        vals = sorted((r[k], n, k) for n, r in enumerate(rects) for k in (axis, axis + 2))
        group: list = []
        for v in vals + [(math.inf, -1, -1)]:
            if group and v[0] - group[-1][0] > 40:
                mean = round(sum(g[0] for g in group) / len(group) / 5) * 5
                for _, n, k in group:
                    rects[n][k] = mean
                group = []
            group.append(v)
    return walls, typical


def import_dxf(path: str | Path, rules: dict, layer: str | None = None, units: str | None = None,
               walls: str = "auto", split_storeys: bool = False, name: str | None = None, method: str = "auto") -> tuple[Plan, dict]:
    """Read rooms from a DXF. layer: only use outlines (or, with method="walls", wall lines) on layers matching this.
    units: mm, cm, m, inches or feet, overriding the drawing's own. walls: auto, inner_face or centreline.
    method: "outlines" (rooms drawn as closed shapes), "walls" (walls as lines, rooms as labels) or "auto"."""
    if method not in ("auto", "outlines", "walls"):
        raise ValueError("method must be auto, outlines or walls")
    if method == "walls" or (method == "auto" and not split_storeys):
        try:
            wplan, wrep = import_wall_drawing(path, rules, layer=layer if method == "walls" else None, units=units, name=name)
        except ValueError as e:
            if method == "walls":
                raise
            wplan, wrep = None, {"error": str(e)}
        if method == "walls":
            return wplan, wrep
        try:
            oplan, orep = _import_outlines(path, rules, layer, units, walls, split_storeys, name)
        except ValueError:
            if wplan is None:
                raise
            return wplan, wrep
        named = lambda p: sum(not re.match(r"^(Room|Passage|Lobby)\b", r.name) for r in p.rooms)  # noqa: E731
        if wplan is not None and named(wplan) > named(oplan):
            wrep["other_method"] = f"closed outlines found {len(oplan.rooms)} rooms, {named(oplan)} of them named; wall lines did better"
            return wplan, wrep
        orep["method"] = "outlines: rooms drawn as closed shapes"
        return oplan, orep
    return _import_outlines(path, rules, layer, units, walls, split_storeys, name)


def _read_doc(path: str | Path):
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"no such file: {path}")
    try:
        return path, ezdxf.readfile(str(path))
    except (OSError, ezdxf.DXFStructureError) as e:
        raise ValueError(f"could not read {path.name} as DXF: {e}") from e


def _units(doc, units: str | None) -> tuple[int, float | None]:
    code = int(doc.header.get("$INSUNITS", 0) or 0)
    want = {"mm": 4, "cm": 5, "m": 6, "inches": 1, "inch": 1, "in": 1, "feet": 2, "ft": 2}
    if units:
        if units.lower() not in want:
            raise ValueError("units must be mm, cm, m, inches or feet")
        code = want[units.lower()]
    return code, INSUNITS_MM.get(code)


def import_wall_drawing(path: str | Path, rules: dict, layer: str | None = None, units: str | None = None,
                        name: str | None = None) -> tuple[Plan, dict]:
    """Rooms, doors, windows and the staircase from a drawing whose walls are lines and rooms are labels."""
    from . import wallplan
    from .model import Window

    path, doc = _read_doc(path)
    msp = doc.modelspace()
    code, scale = _units(doc, units)
    report: dict = {"file": str(path), "method": "walls: walls drawn as pairs of lines, rooms found from their labels"}
    if scale is None:  # guess from wall thickness: 75-400 mm walls
        for code in (4, 1, 5, 6, 2):
            try:
                res = wallplan.read(msp, INSUNITS_MM[code], layer)
                scale = INSUNITS_MM[code]
                break
            except ValueError:
                continue
        else:
            raise ValueError("found no walls drawn as pairs of lines in any unit; pass units=")
        report["units"] = f"{UNIT_NAMES[code]} (guessed from the wall thickness; pass units= if wrong)"
    else:
        res = wallplan.read(msp, scale, layer)
        report["units"] = UNIT_NAMES.get(code, f"code {code}")
    if len(res.rooms) < 2:
        raise ValueError("found walls but fewer than two rooms inside them")

    plan = Plan(name=name or path.stem.replace("-", " ").replace("_", " ").title())
    seen: dict[str, int] = {}
    names = []
    for f in res.rooms:
        key = f.name.lower()
        seen[key] = seen.get(key, 0) + 1
        names.append(f.name if seen[key] == 1 else f"{f.name} {seen[key]}")
    rename = {}
    for f, nm in zip(res.rooms, names):
        rename.setdefault(f.name, nm)  # doors found by name: the first room of that name
    rects = [list(f.rect) for f in res.rooms]
    ext = rules["walls"]["exterior_mm"]
    exts = [room_type_rules(rules, _room_type(f.name)).get("exterior_wall_mm") or ext for f in res.rooms]
    _snap(rects, exts, "inner_face")
    mx, my = min(r[0] for r in rects) - 1000, min(r[1] for r in rects) - 1000
    for f, nm, r in zip(res.rooms, names, rects):
        plan.rooms.append(Room(nm, "staircase" if f.source == "stair" else ("corridor" if f.source == "leftover" else _room_type(f.name)),
                               round(r[0] - mx, 1), round(r[1] - my, 1), round(r[2] - r[0], 1), round(r[3] - r[1], 1)))

    clear = rules["doors"]["min_jamb_mm"] + ext / 2
    problems = []

    def place(s: float, e: float, centre: float, width: float) -> tuple[float, float] | None:
        width = min(width, (e - s) - 2 * clear)
        if width < 450:
            return None
        centre = min(max(centre, s + clear + width / 2), e - clear - width / 2)
        return round((centre - s) / (e - s), 3), round(width / 5) * 5

    for d in res.doors:
        a, b = rename.get(d["a"], d["a"]), (d["b"] if d["b"] == "outside" else rename.get(d["b"], d["b"]))
        ra = plan.room(a)
        centre = d["centre"] - (mx if d["orient"] == "H" else my)
        if b == "outside":
            _, _, s, e = ra.edge(d["side"])
        else:
            span = shared_span(ra, plan.room(b))
            if span is None:
                problems.append(f"{d['kind']} between {a} and {b}: the rooms do not share a wall after tidying")
                continue
            _, _, s, e, _ = span
        fit = place(s, e, centre, d["width"])
        if fit is None:
            problems.append(f"{d['kind']} between {a} and {b}: no room for it on the wall")
            continue
        plan.doors.append(Door(plan.next_id("D"), a, b, fit[1], fit[0], d["kind"], None, d["side"]))
    for w in res.windows:
        room = rename.get(w["room"], w["room"])
        _, _, s, e = plan.room(room).edge(w["side"])
        fit = place(s, e, w["centre"] - (mx if w["orient"] == "H" else my), w["width"])
        if fit is None:
            problems.append(f"window in {room}: no room for it on the wall")
            continue
        plan.windows.append(Window(plan.next_id("W"), room, w["side"], fit[1], fit[0]))

    try:
        stairs = _import_stairs(plan, rules, msp, scale, mx, my)
    except Exception as e:  # noqa: BLE001  (never lose the rooms over a stair we cannot read)
        stairs = [{"note": f"stair drawing not read: {e}"}]
    try:
        furn = _import_furniture(plan, rules, msp, scale, mx, my, res.door_boxes)
    except Exception as e:  # noqa: BLE001  (furniture is a bonus: never lose the rooms over it)
        furn = {"pieces": 0, "note": f"furniture not read: {e}"}

    size_check = []
    for f, nm, r in zip(res.rooms, names, rects):
        if f.label_size:
            found = sorted(((f.rect[2] - f.rect[0]), (f.rect[3] - f.rect[1])))
            want = sorted(f.label_size)
            off = max(abs(found[0] - want[0]), abs(found[1] - want[1]))
            size_check.append({"room": nm, "label": f.label_text, "found_clear_m": [round(v / 1000, 2) for v in found],
                               "label_m": [round(v / 1000, 2) for v in want], "matches": off <= 250})
    doorless = [r.name for r in plan.rooms if not any(r.name in (d.room_a, d.room_b) for d in plan.doors)]
    report.update({
        "wall_lines": "inside faces of the walls (moved to wall centre lines)",
        "wall_thickness": res.thickness,
        "storeys": ["Ground floor"],
        "rooms": [{"name": r.name, "type": r.type, "x": r.x, "y": r.y, "width": r.w, "depth": r.h,
                   "from": {"label": "its label", "stair": "the stair drawing", "leftover": "unlabelled space"}[f.source]}
                  for r, f in zip(plan.rooms, res.rooms)],
        "size_check": size_check,
        "doors": len([d for d in plan.doors if d.kind == "door"]),
        "openings": len([d for d in plan.doors if d.kind == "opening"]),
        "windows": len(plan.windows),
        "rooms_with_no_way_in": doorless,
        "stairs": stairs,
        "furniture": furn,
        "problems": problems + res.notes,
        "moved_by_mm": [round(-mx), round(-my)],
        "scale_mm_per_unit": scale,
        "next": "Look at the drawing picture: check room names and types, any size_check that does not match, rooms with no way in, "
                "then validate. Stairs are read from the stair drawing (shape, direction, width, tread); check them in "
                "the picture and fix with update_item. "
                "Furniture keeps the drawing's own lines; fix a wrongly guessed kind with update_furniture.",
    })
    return plan, report


def _import_stairs(plan: Plan, rules: dict, msp, scale: float, mx: float, my: float) -> list[dict]:
    """A stair in each staircase room, read from the treads drawn on the stair layer."""
    from . import furniture as FU
    from .model import Stair, clear_rect
    from .stairs import read_stair, stair_geom
    from .wallplan import STAIR_LAYER

    segs, up = [], []
    for e in msp:
        layer = e.dxf.get("layer", "0")
        t = e.dxftype()
        if t in ("TEXT", "MTEXT"):
            text = e.plain_text() if t == "MTEXT" else e.dxf.get("text", "")
            if re.fullmatch(r"\s*up\b.*", text, re.I | re.S) and len(text.strip()) <= 12:
                p = e.dxf.insert
                up.append((p[0] * scale - mx, p[1] * scale - my))
            continue
        if not STAIR_LAYER.search(layer):
            continue
        ents = list(e.virtual_entities()) if t == "INSERT" else [e]
        for v in ents:
            for ln in FU._flat(v, scale):
                segs += [((a[0] - mx, a[1] - my), (b[0] - mx, b[1] - my)) for a, b in zip(ln, ln[1:])]
    out = []
    for room in [r for r in plan.rooms if r.type == "staircase"]:
        if any(s.room == room.name for s in plan.stairs):
            continue
        found = read_stair(segs, up, clear_rect(plan, room, rules))
        if not found:
            out.append({"room": room.name, "note": "no treads found in the stair drawing; add_stair to put one in"})
            continue
        st = Stair(plan.next_id("ST"), room.name, found["direction"], found["shape"], found["side"],
                   float(found["width"]), float(found["tread"]), float(found["start"]), found.get("first_flight"))
        plan.stairs.append(st)
        summary = stair_geom(plan, st, rules).summary()
        out.append({**{k: summary[k] for k in ("id", "room", "shape", "direction", "side", "width_mm", "tread_mm",
                                               "risers", "riser_mm", "flights", "fits")},
                    "first_step_mm_from_start": st.start})
    return out


def _import_furniture(plan: Plan, rules: dict, msp, scale: float, mx: float, my: float, door_boxes: list) -> dict:
    """Furniture and fixtures from the drawing into the plan's rooms. Drawing mm minus (mx, my) = plan mm."""
    from shapely.affinity import translate
    from shapely.geometry import box as sbox

    from . import furniture as FU
    from .model import Furniture, clear_rect

    pieces = FU.read_pieces(msp, scale, door_boxes)
    kinds: dict[str, int] = {}
    skipped = 0
    for pc in pieces:
        r = (pc.rect[0] - mx, pc.rect[1] - my, pc.rect[2] - mx, pc.rect[3] - my)
        cx, cy = (r[0] + r[2]) / 2, (r[1] + r[3]) / 2
        here = sbox(*r) if r[2] - r[0] > 1 and r[3] - r[1] > 1 else sbox(cx - 1, cy - 1, cx + 1, cy + 1)
        overlap = [(here.intersection(sbox(rm.x, rm.y, rm.x2, rm.y2)).area, rm) for rm in plan.rooms if rm.storey == 0]
        best = max(overlap, key=lambda t: t[0], default=(0, None))
        room = best[1] if best[0] > 0 else None  # the room that holds most of it
        if room is None or room.type == "staircase":
            skipped += 1
            continue
        cr = clear_rect(plan, room, rules)
        lines = [[(x - mx, y - my) for x, y in ln] for ln in pc.lines]
        shape = translate(pc.shape, -mx, -my) if pc.shape is not None else None
        room_area = (cr[2] - cr[0]) * (cr[3] - cr[1])
        if shape is None or shape.area > 0.6 * room_area:
            # front lines closed off by the room's walls: a counter, a run of shelves, a built-in wardrobe
            shape = FU.close_against_room(lines, cr)
            if shape is not None and shape.area > 0.6 * room_area:
                shape = None
            if shape is not None:
                r = shape.bounds
        w, d = r[2] - r[0], r[3] - r[1]
        if shape is None and (min(w, d) < 300 or w * d > 0.6 * room_area):
            skipped += 1  # a lone line, a tap, or a whole-room drawing we cannot make sense of
            continue
        if (shape.area if shape is not None else w * d) < 40_000:
            skipped += 1
            continue
        fill = shape.area / max(w * d, 1) if shape is not None else 0.0
        if min(w, d) < 200 and not pc.from_block:
            skipped += 1  # a sill, a ledge, a skirting line
            continue
        kind = FU.guess_kind(pc.name, max(w, d), min(w, d), room.type, fill)
        if room.type in ("kitchen", "utility") and shape is not None and max(w, d) >= 1500 \
                and 400 <= 2 * shape.area / shape.length <= 900:
            kind = "counter"  # an L or U of worktop along the walls
        if kind in ("furniture", "storage") and re.search(r"wardrobe|closet|dress", room.name, re.I):
            kind = "wardrobe"
        facing = FU.facing_from_room(r, cr, kind)
        cx, cy = (r[0] + r[2]) / 2, (r[1] + r[3]) / 2
        outline = [[(round(x - cx, 1), round(y - cy, 1)) for x, y in ln] for ln in lines]
        ring = []
        if shape is not None and not shape.equals(sbox(*r)):
            ring = [(round(x - cx, 1), round(y - cy, 1)) for x, y in list(shape.exterior.coords)[:-1]]
        plan.furniture.append(Furniture(plan.next_id("F"), room.name, kind, round(cx - cr[0], 1), round(cy - cr[1], 1),
                                        round(w, 1), round(d, 1), facing, None, "", outline, ring))
        kinds[kind] = kinds.get(kind, 0) + 1
    FU.face_chairs(plan, rules)
    out = {"pieces": sum(kinds.values()), "kinds": dict(sorted(kinds.items()))}
    if skipped:
        out["left_out"] = f"{skipped} bits of linework that were too small, outside the rooms or not furniture"
    return out


def _import_outlines(path: str | Path, rules: dict, layer: str | None, units: str | None,
                     walls: str, split_storeys: bool, name: str | None) -> tuple[Plan, dict]:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"no such file: {path}")
    try:
        doc = ezdxf.readfile(str(path))
    except (OSError, ezdxf.DXFStructureError) as e:
        raise ValueError(f"could not read {path.name} as DXF: {e}") from e
    if walls not in ("auto", "inner_face", "centreline"):
        raise ValueError("walls must be auto, inner_face or centreline")
    msp = doc.modelspace()
    report: dict = {"file": str(path), "skipped": []}

    # --- groups of entities: model space itself, and every block insert (a storey candidate)
    groups = [("Ground floor", [e for e in msp if e.dxftype() != "INSERT"], None)]
    for ins in msp.query("INSERT"):
        blk = doc.blocks.get(ins.dxf.name)
        if blk is None:
            continue
        plain = ins.dxf.get("xscale", 1) == 1 and ins.dxf.get("yscale", 1) == 1 and not ins.dxf.get("rotation", 0)
        ents = list(blk) if plain else list(ins.virtual_entities())
        m = re.match(r"FLOOR-(\d+)-(.*)", ins.dxf.name, re.I)
        label = m.group(2).replace("-", " ").capitalize() if m else ins.dxf.name
        order = int(m.group(1)) if m else None
        groups.append((label, ents, (order, ins.dxf.insert[0])))

    # --- units
    code = int(doc.header.get("$INSUNITS", 0) or 0)
    want = {"mm": 4, "cm": 5, "m": 6, "inches": 1, "inch": 1, "in": 1, "feet": 2, "ft": 2}
    if units:
        if units.lower() not in want:
            raise ValueError("units must be mm, cm, m, inches or feet")
        code = want[units.lower()]
    scale = INSUNITS_MM.get(code)

    found = []
    for label, ents, order in groups:
        shapes, texts, skipped = _shapes(ents)
        report["skipped"] += skipped
        if layer:
            shapes = [s for s in shapes if fnmatch.fnmatch(s.layer.lower(), layer.lower())]
        elif sum(bool(ROOM_LAYER.search(s.layer)) for s in shapes) >= 2:
            shapes = [s for s in shapes if ROOM_LAYER.search(s.layer)]  # the drawing has room layers: trust them
        found.append((label, shapes, texts, order))

    if scale is None:  # no units in the file: guess from the typical room's short side
        sides = sorted(min(s.poly.bounds[2] - s.poly.bounds[0], s.poly.bounds[3] - s.poly.bounds[1]) for _, sh, _, _ in found for s in sh)
        mid = sides[len(sides) // 2] if sides else 3000
        code = 6 if mid < 20 else 5 if mid < 600 else 4
        scale = INSUNITS_MM[code]
        report["units"] = f"{UNIT_NAMES[code]} (guessed: the drawing does not say; pass units= if wrong)"
    else:
        report["units"] = UNIT_NAMES.get(code, f"code {code}")

    ext = rules["walls"]["exterior_mm"]
    storeys = []
    for label, shapes, texts, order in found:
        # scale, keep plausible room-sized rectangles, drop duplicates, outlines and furniture
        cands = []
        for s in shapes:
            p = Polygon([(x * scale, y * scale) for x, y in s.poly.exterior.coords])
            x1, y1, x2, y2 = p.bounds
            if min(x2 - x1, y2 - y1) < 700 or p.area < 0.8e6:
                continue  # walls, columns, symbols
            parts = _rectangles(p)
            if parts is None:
                report["skipped"].append({"what": f"outline {(x2 - x1) / 1000:.1f} x {(y2 - y1) / 1000:.1f} m", "layer": s.layer,
                                          "reason": "not made of right angles (or too complex); draw it as rectangles"})
                continue
            cands.append({"poly": p, "parts": parts, "layer": s.layer, "kind": s.kind, "bbox": box(x1, y1, x2, y2)})
        keep = []
        for c in sorted(cands, key=lambda c: c["kind"] != "polyline"):  # prefer polylines over hatches of the same room
            if any(c["poly"].intersection(k["poly"]).area > 0.9 * max(c["poly"].area, k["poly"].area) for k in keep):
                continue
            keep.append(c)
        outlines = [c for c in keep if sum(c["poly"].buffer(1).contains(o["poly"]) for o in keep if o is not c) >= 2]
        for c in outlines:
            report["skipped"].append({"what": "outline around several rooms", "layer": c["layer"], "reason": "building, plot or sheet outline"})
        keep = [c for c in keep if c not in outlines]
        inner = [c for c in keep if any(o is not c and o["poly"].buffer(1).contains(c["poly"]) for o in keep)]
        for c in inner:
            x1, y1, x2, y2 = c["poly"].bounds
            report["skipped"].append({"what": f"{(x2 - x1) / 1000:.1f} x {(y2 - y1) / 1000:.1f} m shape inside a room", "layer": c["layer"],
                                      "reason": "looks like furniture or a fixture"})
        keep = [c for c in keep if c not in inner]
        # a right-angled room whose outline has a notch (a column, a duct, a stairwell): if its bounding box
        # overlaps no other room, the notch is not another room, so use the whole box
        for c in list(keep):
            if len(c["parts"]) == 1:
                continue
            if not any(o is not c and c["bbox"].intersection(o["poly"]).area > 0.02 * o["poly"].area for o in keep):
                c["parts"] = [c["bbox"].bounds]
            elif len(c["parts"]) > 3:
                keep.remove(c)
                report["skipped"].append({"what": "outline with many corners", "layer": c["layer"],
                                          "reason": "splits into more than 3 rectangles; draw it as simpler rooms"})
        if not keep:
            continue
        for c in keep:
            area = c["bbox"] if c["parts"] == [c["bbox"].bounds] else c["poly"]
            inside = [t for x, y, t in texts if area.buffer(1).contains(Point(x * scale, y * scale))]
            c["name"] = _name_from(inside)
        storeys.append((label, keep, order))

    if not storeys:
        raise ValueError("found no rooms: rooms must be closed polylines or hatches (rectangles or right-angled shapes). "
                         "Try layer= to point at the room outlines, or units= if the drawing's units are wrong.")

    # the model-space group is the ground floor unless storeys come from blocks
    if len(storeys) > 1 and storeys[0][2] is None and len(storeys[0][1]) < 2:
        storeys = storeys[1:]
    blocks = [s for s in storeys if s[2] is not None]
    if blocks and len(blocks) == len(storeys):
        storeys.sort(key=lambda s: (s[2][0] if s[2][0] is not None else 99, s[2][1]))
    elif blocks:
        storeys = [s for s in storeys if s[2] is None]  # rooms in model space win; blocks were symbols

    if split_storeys and len(storeys) == 1:  # floors drawn side by side: split at wide gaps in x
        label, keep, order = storeys[0]
        keep.sort(key=lambda c: c["poly"].bounds[0])
        split, cur, right = [], [], -math.inf
        for c in keep:
            if cur and c["poly"].bounds[0] - right > 1500:
                split.append(cur)
                cur = []
            cur.append(c)
            right = max(right, c["poly"].bounds[2])
        split.append(cur)
        storeys = [(f"Storey {i}", g, None) for i, g in enumerate(split)]

    plan = Plan(name=name or path.stem.replace("-", " ").replace("_", " ").title())
    if len(storeys) > 1:
        plan.storeys = [Storey(s[0] if s[2] is not None or not split_storeys else ["Ground floor", "First floor", "Second floor", "Third floor"][min(i, 3)])
                        for i, s in enumerate(storeys)]
    used: dict[str, int] = {}
    modes, gaps = set(), []
    base = None
    for si, (label, keep, _) in enumerate(storeys):
        rects, meta = [], []
        for c in keep:
            nm = c["name"] or "Room"
            for k, part in enumerate(c["parts"]):
                rects.append(list(part))
                meta.append((nm, k, len(c["parts"])))
        exts = [room_type_rules(rules, _room_type(m[0])).get("exterior_wall_mm") or ext for m in meta]
        mode, gap = _snap(rects, exts, walls)
        modes.add(mode)
        if gap:
            gaps.append(gap)
        if split_storeys and len(storeys) > 1:  # stack the side-by-side floors on the first one's corner
            bx, by = min(r[0] for r in rects), min(r[1] for r in rects)
            if base is None:
                base = (bx, by)
            for r in rects:
                r[0] -= bx - base[0]
                r[2] -= bx - base[0]
                r[1] -= by - base[1]
                r[3] -= by - base[1]
        names_here = []
        for r, (nm, k, n) in zip(rects, meta):
            full = nm if n == 1 else f"{nm} ({k + 1})"
            key = full.lower()
            used[key] = used.get(key, 0) + 1
            if used[key] > 1 or nm == "Room":
                full = f"{full} {used[key]}"
            plan.rooms.append(Room(full, _room_type(nm), r[0], r[1], r[2] - r[0], r[3] - r[1], si))
            names_here.append((full, nm, k, n))
        # parts of one L-shaped room: join them with an opening
        for full, nm, k, n in names_here:
            if n > 1 and k > 0:
                first = next(f for f, m2, k2, n2 in names_here if m2 == nm and k2 == 0)
                plan.doors.append(Door(plan.next_id("D"), first, full, 0, kind="opening"))

    # move the whole plan so the footprint starts at (1000, 1000)
    mx = min(r.x for r in plan.rooms) - 1000
    my = min(r.y for r in plan.rooms) - 1000
    for r in plan.rooms:
        r.x, r.y = round(r.x - mx, 1), round(r.y - my, 1)
    for d in plan.doors:  # openings between parts of one room: as wide as the shared wall allows
        span = shared_span(plan.room(d.room_a), plan.room(d.room_b))
        d.width = max(600.0, round((span[3] - span[2]) - 2 * (rules["doors"]["min_jamb_mm"] + ext / 2) - 10, -1)) if span else 900.0
    if len(plan.storeys) <= 1:  # storeys drawn as blocks side by side: their furniture stays in the blocks
        try:
            report["furniture"] = _import_furniture(plan, rules, msp, scale, mx, my, [])
        except Exception as e:  # noqa: BLE001
            report["furniture"] = {"pieces": 0, "note": f"furniture not read: {e}"}

    report["scale_mm_per_unit"] = scale
    report.update({
        "wall_lines": " / ".join(sorted("inside faces of the walls (moved to wall centre lines)" if m == "inner_face" else "wall centre lines" for m in modes)),
        "typical_wall_gap_mm": round(gaps[0]) if gaps else None,
        "storeys": [s.name for s in plan.storeys] or ["Ground floor"],
        "rooms": [{"name": r.name, "type": r.type, "storey": r.storey, "x": r.x, "y": r.y, "width": r.w, "depth": r.h} for r in plan.rooms],
        "moved_by_mm": [round(-mx), round(-my)],
        "next": "Doors, windows and stairs are not imported: add them, check room types, then validate. "
                "Furniture keeps the drawing's own lines; fix a wrongly guessed kind with update_furniture.",
    })
    return plan, report


FILLS = ("HATCH", "SOLID", "MPOLYGON", "TRACE")


def _black_and_white(entity, props) -> None:
    """Black lines on white paper: every line and text black, dark fills (wall poché) black, light fills (room
    colours) left out. Before this, everything was painted black, so filled rooms came out as black blocks."""
    if entity.dxftype() in FILLS and props.luminance > 0.35:
        props.is_visible = False
    else:
        props.color = "#000000"


def drawing_picture(path: str | Path, out: str | Path, plan: Plan | None = None, report: dict | None = None,
                    dpi: int = 110, style: str | None = None) -> Path:
    """Draw the DXF as it is, cropped to the building, with the rooms the import found outlined in red on top,
    so the result can be checked against the original by eye. style "color" uses the file's own colours on white
    (as AutoCAD shows it on a white background); "bw" is black lines on white. The import check uses "bw", so the
    red outlines stand out whatever colours the architect used."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from ezdxf.addons.drawing import Frontend, RenderContext
    from ezdxf.addons.drawing.config import BackgroundPolicy, ColorPolicy, Configuration
    from ezdxf.addons.drawing.matplotlib import MatplotlibBackend

    from .export import _ensure_fonts

    _ensure_fonts()
    path, doc = _read_doc(path)
    fig = plt.figure(figsize=(10, 10), dpi=dpi)
    ax = fig.add_axes([0.02, 0.02, 0.96, 0.9])
    style = style or ("bw" if plan is not None else "color")
    cfg = Configuration(background_policy=BackgroundPolicy.WHITE, color_policy=ColorPolicy.COLOR)
    front = Frontend(RenderContext(doc), MatplotlibBackend(ax), config=cfg)
    if style == "bw":
        front.push_property_override_function(_black_and_white)
    front.draw_layout(doc.modelspace(), finalize=True)
    title = path.name
    if plan is not None and report and report.get("scale_mm_per_unit") and report.get("moved_by_mm"):
        k = report["scale_mm_per_unit"]
        dx, dy = report["moved_by_mm"]
        xs, ys = [], []
        for r in plan.rooms:
            x0, y0 = (r.x - dx) / k, (r.y - dy) / k
            w, h = r.w / k, r.h / k
            ax.add_patch(plt.Rectangle((x0, y0), w, h, fill=False, ec="#d62728", lw=1.6, ls="--"))
            # below the drawing's own label, which is usually central
            ax.text(x0 + w / 2, y0 + h * 0.3, r.name, color="#d62728", ha="center", va="center", fontsize=7,
                    bbox={"fc": "white", "ec": "none", "alpha": 0.7, "pad": 1})
            xs += [x0, x0 + w]
            ys += [y0, y0 + h]
        pad = 0.08 * max(max(xs) - min(xs), max(ys) - min(ys))
        x0, x1, y0, y1 = min(xs) - pad, max(xs) + pad, min(ys) - pad, max(ys) + pad
        ax.set_xlim(x0, x1)
        ax.set_ylim(y0, y1)
        w, h = x1 - x0, y1 - y0  # shape the picture like the building
        fig.set_size_inches(10 * min(1, w / h) + 0.4, 10 * min(1, h / w) + 0.9)
        title += f"\nred: the {len(plan.rooms)} rooms found, on wall centre lines"
    ax.set_aspect("equal", adjustable="box")
    ax.axis("off")
    fig.suptitle(title, fontsize=10)
    out = Path(out)
    fig.savefig(out, bbox_inches="tight", pad_inches=0.15)  # .svg or .png by the name; no wide white margins
    plt.close(fig)
    return out
