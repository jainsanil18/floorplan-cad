"""Read a plan drawn as wall lines: the way most architects draw.

In these drawings no room is a closed shape. Walls are pairs of parallel lines (often with a hatch
between them), doors are gaps with a door block in them, windows are lines on a window layer, and each
room is only a label such as "MAIN KITCHEN / 15'-3"X13'-0"". This module works the rooms out:

1. walls      parallel lines 75-400 mm apart become solid walls; thin hatches count too
2. gaps       a gap of up to 2.4 m between two pieces of the same wall is a door, an opening or a
              window, so it is closed off for finding rooms
3. outside    everything reachable from the edge of the drawing without crossing a wall
4. rooms      grown from each label to the walls around it. Where a room is open to the next one
              (a dining area open to a passage), the size written in the label decides where it ends
5. stairs     the stair layer gives the staircase, even with no label
6. the rest   inside space no label claims becomes a passage or lobby
7. doors      gaps with a door block (one with an arc) are doors, other gaps are openings, and rooms
              that meet with no wall between them get an opening; windows come from the window layer

Everything is axis-aligned: sloped lines (a plot boundary at an angle) are ignored.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageDraw
from shapely.geometry import LineString, Polygon, box
from shapely.ops import unary_union

CELL = 25.0  # mm per raster cell
MIN_WALL, MAX_WALL = 75.0, 400.0  # wall thickness range, mm
MAX_GAP = 2400.0
STRIP = 900.0  # floor strips thinner than this, left between a room and a wall, join the room  # widest door, opening or window gap that is bridged to close a room
WALL_LAYER = re.compile(r"wall|partition|masonry|brick|block|\bwal\b", re.I)
WINDOW_LAYER = re.compile(r"window|glaz|glass|win\b|\bwdw", re.I)
STAIR_LAYER = re.compile(r"stair|step|riser|tread", re.I)
NOT_WALL_LAYER = re.compile(r"furn|dim|text|anno|grid|site|plot|tree|elev|sanit|fix|title|border|hatch|door|window|stair|"
                            r"landscape|plant|column|beam|axis|center|centre|defpoints", re.I)
SIZE = re.compile(r"""(\d+)\s*'\s*-?\s*(?:(\d+?)\s*(\d/\d)?\s*(?:"|''))?\s*[xX×*]\s*(\d+)\s*'\s*-?\s*(?:(\d+?)\s*(\d/\d)?\s*(?:"|''))?""")
METRIC = re.compile(r"(\d+(?:\.\d+)?)\s*[xX×*]\s*(\d+(?:\.\d+)?)\s*(mm|cm|m)?\b")
ABBREV = [(r"\bPWD\.?", "Powder"), (r"\bTLT\.?\b", "Toilet"), (r"^\s*WIW\s*$", "Walk-in Wardrobe"), (r"\bW\.?I\.?W\.?\b", "Walk-in Wardrobe"),
          (r"\bM\.?\s*BED", "Master Bed"), (r"\bBED\s*RM\b", "Bedroom"), (r"\bKIT\b", "Kitchen"), (r"\bD/?R\b", "Dressing"),
          (r"\bLAUNDARY\b", "Laundry"), (r"\bSTR\b", "Store"), (r"\bBALC\b", "Balcony")]


@dataclass
class Wall:
    orient: str  # "H" (runs along x) or "V" (runs along y)
    c0: float  # across: one face
    c1: float  # across: the other face
    s: float  # along: start
    e: float  # along: end

    @property
    def mid(self) -> float:
        return (self.c0 + self.c1) / 2

    @property
    def thick(self) -> float:
        return self.c1 - self.c0

    def rect(self) -> tuple[float, float, float, float]:
        return (self.s, self.c0, self.e, self.c1) if self.orient == "H" else (self.c0, self.s, self.c1, self.e)


@dataclass
class Gap:
    orient: str
    c0: float
    c1: float
    s: float
    e: float
    door_block: tuple[float, float, float, float] | None = None
    glazed: bool = False

    @property
    def width(self) -> float:
        return self.e - self.s

    def rect(self) -> tuple[float, float, float, float]:
        return (self.s, self.c0, self.e, self.c1) if self.orient == "H" else (self.c0, self.s, self.c1, self.e)


@dataclass
class Found:
    name: str
    rect: list[float]  # inner faces, mm, drawing coordinates: x0, y0, x1, y1
    source: str  # label, stair or leftover
    label_size: tuple[float, float] | None = None
    label_text: str = ""


@dataclass
class Result:
    rooms: list[Found] = field(default_factory=list)
    doors: list[dict] = field(default_factory=list)  # a, b, orient, centre, width, kind, side (for outside)
    windows: list[dict] = field(default_factory=list)  # room, side, centre, width
    notes: list[str] = field(default_factory=list)
    walls: list[Wall] = field(default_factory=list)
    thickness: dict = field(default_factory=dict)
    door_boxes: list = field(default_factory=list)  # door blocks found in wall gaps, mm


# ---- reading entities -----------------------------------------------------------------------------

def _segments(entities, scale: float) -> list[tuple[str, float, float, float, float]]:
    """(layer, x0, y0, x1, y1) in mm for lines and polyline edges."""
    out = []
    for e in entities:
        t = e.dxftype()
        layer = e.dxf.get("layer", "0")
        try:
            if t == "LINE":
                a, b = e.dxf.start, e.dxf.end
                out.append((layer, a[0] * scale, a[1] * scale, b[0] * scale, b[1] * scale))
            elif t == "LWPOLYLINE":
                pts = [(p[0] * scale, p[1] * scale) for p in e.get_points("xy")]
                if e.closed and len(pts) > 2:
                    pts.append(pts[0])
                out += [(layer, *pts[i], *pts[i + 1]) for i in range(len(pts) - 1)]
            elif t == "POLYLINE" and not e.is_3d_polyline and not e.is_poly_face_mesh and not e.is_polygon_mesh:
                pts = [(v.dxf.location[0] * scale, v.dxf.location[1] * scale) for v in e.vertices]
                if e.is_closed and len(pts) > 2:
                    pts.append(pts[0])
                out += [(layer, *pts[i], *pts[i + 1]) for i in range(len(pts) - 1)]
        except (AttributeError, ValueError, TypeError):
            continue
    return out


def _axis(seg, tol: float = 2.0):
    _, x0, y0, x1, y1 = seg
    if abs(y0 - y1) <= tol and abs(x1 - x0) > tol:
        return "H", (y0 + y1) / 2, min(x0, x1), max(x0, x1)
    if abs(x0 - x1) <= tol and abs(y1 - y0) > tol:
        return "V", (x0 + x1) / 2, min(y0, y1), max(y0, y1)
    return None


def _walls_from_lines(lines: list[tuple[str, float, float, float]]) -> list[Wall]:
    """Pair parallel lines MIN_WALL..MAX_WALL apart, with nothing between them, into walls."""
    walls = []
    for orient in ("H", "V"):
        ls = sorted((c, s, e) for o, c, s, e in lines if o == orient)
        for i, (ca, sa, ea) in enumerate(ls):
            for cb, sb, eb in ls[i + 1:]:
                d = cb - ca
                if d < MIN_WALL:
                    continue
                if d > MAX_WALL:
                    break
                s, e = max(sa, sb), min(ea, eb)
                if e - s < 60:
                    continue
                # another line between the two, over the same stretch, means these are two different walls
                if any(ca + 1 < cc < cb - 1 and min(ec, e) - max(sc, s) > 0.5 * (e - s) for cc, sc, ec in ls):
                    continue
                walls.append(Wall(orient, ca, cb, s, e))
    # merge pieces of one wall that touch or overlap end to end
    merged: list[Wall] = []
    for w in sorted(walls, key=lambda w: (w.orient, round(w.c0), round(w.c1), w.s)):
        m = merged[-1] if merged else None
        if m and m.orient == w.orient and abs(m.c0 - w.c0) < 2 and abs(m.c1 - w.c1) < 2 and w.s <= m.e + 2:
            m.e = max(m.e, w.e)
        else:
            merged.append(w)
    return merged


def _thin_hatches(entities, scale: float) -> list[Polygon]:
    """Hatches shaped like walls (no wider than a wall on average): solid wall fill."""
    out = []
    for e in entities:
        if e.dxftype() != "HATCH":
            continue
        shape = None
        for path in e.paths:
            try:
                pts = [(v[0] * scale, v[1] * scale) for v in path.vertices] if hasattr(path, "vertices") else \
                      [(ed.start[0] * scale, ed.start[1] * scale) for ed in path.edges if hasattr(ed, "start")]
            except (AttributeError, TypeError):
                continue
            if len(pts) < 3:
                continue
            p = Polygon(pts).buffer(0)
            if p.is_empty:
                continue
            shape = p if shape is None else shape.symmetric_difference(p)  # even-odd: inner paths are holes
        for p in getattr(shape, "geoms", [shape]) if shape is not None else []:
            if p.geom_type == "Polygon" and p.length and p.area / (p.length / 2) <= MAX_WALL:
                out.append(p)
    return out


def _window_runs(segs: list[tuple[str, float, float, float]]) -> list[tuple[str, float, float, float, float]]:
    """Group the parallel lines of each window (frame, glass, sill): lines of the same direction that overlap
    and lie within a wall's thickness of each other. Returns (orient, c0, c1, s, e) for runs 300 mm or longer."""
    runs: list[list] = []
    for o, c, s, e in sorted(segs, key=lambda t: (t[0], t[2], t[1])):
        for r in runs:
            if r[0] == o and r[2] - MAX_WALL <= c <= r[1] + MAX_WALL and min(e, r[4]) - max(s, r[3]) > -50 \
                    and max(r[2], c) - min(r[1], c) <= MAX_WALL:
                r[1], r[2], r[3], r[4] = min(r[1], c), max(r[2], c), min(r[3], s), max(r[4], e)
                break
        else:
            runs.append([o, c, c, s, e])
    return [tuple(r) for r in runs if r[4] - r[3] >= 300]


def _in_wall_line(run: tuple[str, float, float, float, float], walls: list[Wall], reach: float = 200) -> bool:
    """A window sits in a wall: a piece of wall in the same line carries on from at least one of its ends.
    Window-layer lines that only touch walls side-on (a shower screen, a glass partition) do not count."""
    o, c0, c1, s, e = run
    for w in walls:
        if w.orient != o or min(w.c1, c1) - max(w.c0, c0) < -60:
            continue
        if -reach <= s - w.e <= reach or -reach <= w.s - e <= reach:
            return True
    return False


def _gaps(walls: list[Wall]) -> list[Gap]:
    """Gaps of up to MAX_GAP between consecutive pieces of the same wall line."""
    gaps = []
    for orient in ("H", "V"):
        ws = [w for w in walls if w.orient == orient]
        for w in ws:
            nxt = None
            for v in ws:
                if v is w or v.s < w.e - 1:
                    continue
                if abs(v.mid - w.mid) > 40 or min(v.c1, w.c1) - max(v.c0, w.c0) < 0.5 * min(v.thick, w.thick):
                    continue
                if nxt is None or v.s < nxt.s:
                    nxt = v
            if nxt is not None and 0 < nxt.s - w.e <= MAX_GAP:
                gaps.append(Gap(orient, min(w.c0, nxt.c0), max(w.c1, nxt.c1), w.e, nxt.s))
    return gaps


def _door_blocks(msp, scale: float) -> list[tuple[float, float, float, float]]:
    """Bounding boxes (mm) of block inserts that look like doors: they hold a swing arc and are door-sized."""
    from ezdxf import bbox

    out = []
    for ins in msp.query("INSERT"):
        try:
            ents = list(ins.virtual_entities())
        except Exception:  # noqa: BLE001 - broken blocks are skipped
            continue
        if not any(e.dxftype() in ("ARC", "ELLIPSE") for e in ents):
            continue
        ext = bbox.extents(ents)  # handles mirrored blocks, whose arcs live in a flipped coordinate system
        if not ext.has_data:
            continue
        bb = (ext.extmin[0] * scale, ext.extmin[1] * scale, ext.extmax[0] * scale, ext.extmax[1] * scale)
        if 450 <= max(bb[2] - bb[0], bb[3] - bb[1]) <= 2200:
            out.append(bb)
    return out


def _labels(entities, scale: float):
    """(x, y, text) of text, at the centre of the text where it can be worked out."""
    from ezdxf import bbox

    out = []
    for e in entities:
        t = e.dxftype()
        if t not in ("TEXT", "MTEXT", "ATTRIB"):
            continue
        text = e.plain_text() if t == "MTEXT" else e.dxf.text
        try:
            b = bbox.extents([e], fast=True)
            x, y = (b.center[0], b.center[1]) if b.has_data else (e.dxf.insert[0], e.dxf.insert[1])
        except Exception:  # noqa: BLE001
            x, y = e.dxf.insert[0], e.dxf.insert[1]
        out.append((x * scale, y * scale, text))
    return out


def parse_size(text: str) -> tuple[float, float] | None:
    """A room size written in a label, in mm: 15'-3"X13'-0", 20'-41/2"X13'-0", 3.0x4.2 m, 3000 x 4200."""
    def inch(ft, i, frac):
        v = int(ft) * 12 + (int(i) if i else 0)
        if frac:
            n, d = frac.split("/")
            v += int(n) / int(d)
        return v * 25.4

    m = SIZE.search(text)
    if m:
        return inch(*m.group(1, 2, 3)), inch(*m.group(4, 5, 6))
    m = METRIC.search(text.replace(",", "."))
    if m:
        a, b, unit = float(m.group(1)), float(m.group(2)), m.group(3)
        k = {"mm": 1, "cm": 10, "m": 1000}.get(unit or "", 1000 if max(a, b) < 40 else 10 if max(a, b) < 400 else 1)
        if 0.5 < a * k / 1000 < 30 and 0.5 < b * k / 1000 < 30:
            return a * k, b * k
    return None


def tidy_name(name: str) -> str:
    for pat, rep in ABBREV:
        name = re.sub(pat, rep, name, flags=re.I)
    name = re.sub(r"(?<=[A-Za-z])-(?=\d)", " ", name)  # BEDROOM-1 -> BEDROOM 1
    name = re.sub(r"(?<=\S)\(", " (", name)
    name = re.sub(r"\s+", " ", name).strip(" .-")
    return name.title() if name.isupper() else name


# ---- the raster -----------------------------------------------------------------------------------

class Grid:
    def __init__(self, bounds: tuple[float, float, float, float], margin: float = 1500):
        self.x0, self.y0 = bounds[0] - margin, bounds[1] - margin
        self.w = int(math.ceil((bounds[2] - bounds[0] + 2 * margin) / CELL)) + 1
        self.h = int(math.ceil((bounds[3] - bounds[1] + 2 * margin) / CELL)) + 1
        self.img = Image.new("L", (self.w, self.h), 0)
        self.draw = ImageDraw.Draw(self.img)

    def c(self, x: float) -> int:
        return int(round((x - self.x0) / CELL))

    def r(self, y: float) -> int:
        return int(round((y - self.y0) / CELL))

    def x(self, c: float) -> float:
        return self.x0 + c * CELL

    def y(self, r: float) -> float:
        return self.y0 + r * CELL

    def rect(self, x0, y0, x1, y1, value=255, draw=None):
        (draw or self.draw).rectangle([self.c(x0), self.r(y0), max(self.c(x1) - 1, self.c(x0)), max(self.r(y1) - 1, self.r(y0))], fill=value)

    def poly(self, p: Polygon, value=255):
        self.draw.polygon([(self.c(x), self.r(y)) for x, y in p.exterior.coords], fill=value)
        for hole in p.interiors:
            self.draw.polygon([(self.c(x), self.r(y)) for x, y in hole.coords], fill=0)


def _flood(arr: np.ndarray, seed: tuple[int, int]) -> np.ndarray:
    """Cells connected to seed (col, row) that are 0 in arr."""
    im = Image.fromarray(np.where(arr, 255, 0).astype(np.uint8)).copy()  # a copy: PIL cannot fill an image backed by numpy
    ImageDraw.floodfill(im, seed, 128, thresh=0)
    return np.asarray(im) == 128


def _largest_rect(mask: np.ndarray) -> tuple[int, int, int, int, int]:
    """Largest all-True rectangle: (area, r0, c0, r1, c1), end-exclusive."""
    best = (0, 0, 0, 0, 0)
    heights = np.zeros(mask.shape[1], int)
    for r in range(mask.shape[0]):
        heights = np.where(mask[r], heights + 1, 0)
        stack: list[tuple[int, int]] = []  # (start column, height)
        for c, h in enumerate(heights.tolist() + [0]):
            start = c
            while stack and stack[-1][1] >= h:
                s, sh = stack.pop()
                if sh * (c - s) > best[0]:
                    best = (sh * (c - s), r - sh + 1, s, r + 1, c)
                start = s
            stack.append((start, h))
    return best


# ---- the main routine -----------------------------------------------------------------------------

def read(msp, scale: float, wall_layer: str | None = None) -> Result:
    import fnmatch

    res = Result()
    ents = [e for e in msp if e.dxftype() != "INSERT"]
    segs = _segments(ents, scale)
    if wall_layer:
        is_wall = lambda layer: fnmatch.fnmatch(layer.lower(), wall_layer.lower())  # noqa: E731
    elif any(WALL_LAYER.search(s[0]) for s in segs):
        is_wall = lambda layer: bool(WALL_LAYER.search(layer)) and not WINDOW_LAYER.search(layer)  # noqa: E731
    else:
        is_wall = lambda layer: not NOT_WALL_LAYER.search(layer)  # noqa: E731
    wall_lines = [a for s in segs if is_wall(s[0]) and (a := _axis(s))]
    walls = _walls_from_lines(wall_lines)
    hatches = _thin_hatches([e for e in ents if not STAIR_LAYER.search(e.dxf.get("layer", ""))], scale)
    if len(walls) < 4:
        raise ValueError("found no walls drawn as pairs of parallel lines")
    res.walls = walls

    # the building's extent: the biggest group of walls that touch each other (drops a plot or a title block)
    # (pieces up to a door gap apart belong together, and so do walls joined by a window of any width)
    reach = MAX_GAP / 2 + 100
    win_segs = [a for s in segs if WINDOW_LAYER.search(s[0]) and (a := _axis(s, tol=5))]
    win_boxes = [box(s, c - 1, e, c + 1) if o == "H" else box(c - 1, s, c + 1, e) for o, c, s, e in win_segs]
    shapes = unary_union([box(*w.rect()).buffer(reach) for w in walls] + [h.buffer(reach) for h in hatches] + [b.buffer(reach) for b in win_boxes])
    groups = list(getattr(shapes, "geoms", [shapes]))
    main = max(groups, key=lambda g: sum(box(*w.rect()).area for w in walls if g.contains(box(*w.rect()))))
    main = unary_union([box(*w.rect()) for w in walls if main.contains(box(*w.rect()))] + [h for h in hatches if main.intersects(h)])
    walls = [w for w in walls if main.intersects(box(*w.rect()))]
    hatches = [h for h in hatches if main.intersects(h)]
    bounds = main.bounds
    g = Grid(bounds)

    gaps = _gaps(walls)
    win_segs = [w for w, b in zip(win_segs, win_boxes) if main.buffer(reach).intersects(b)]
    win_lines = unary_union([LineString([(s, c), (e, c)]) if o == "H" else LineString([(c, s), (c, e)]) for o, c, s, e in win_segs]) if win_segs else None
    windows = []  # thin clusters of window lines: (orient, c0, c1, s, e)
    glass = Image.new("L", (g.w, g.h), 0)
    gdraw = ImageDraw.Draw(glass)
    if win_lines is not None:
        for o, c, s, e in win_segs:
            g.rect(s, c - 15, e, c + 15, draw=gdraw) if o == "H" else g.rect(c - 15, s, c + 15, e, draw=gdraw)
        windows = [w for w in _window_runs(win_segs) if _in_wall_line(w, walls)]
    glass_arr = np.asarray(glass) > 0

    # barrier: walls, wall hatches, thin windows, bridged gaps
    for w in walls:
        g.rect(*w.rect())
    for h in hatches:
        g.poly(h)
    for o, c0, c1, s, e in windows:
        g.rect(s, c0, e, c1) if o == "H" else g.rect(c0, s, c1, e)
    blocks = _door_blocks(msp, scale)
    for gp in gaps:
        gb = box(*gp.rect())
        gp.door_block = next((b for b in blocks if box(*b).intersects(gb.buffer(30))), None)
        gp.glazed = any(o == gp.orient and min(e, gp.e) - max(s, gp.s) > 0.5 * gp.width and min(c1, gp.c1) - max(c0, gp.c0) > -60
                        for o, c0, c1, s, e in windows)
        g.rect(*gp.rect())
        if gp.door_block:
            res.door_boxes.append(gp.door_block)
    barrier = np.asarray(g.img) > 0
    outside = _flood(barrier, (0, 0))
    inside = ~barrier & ~outside
    if inside.sum() * CELL * CELL < 4e6:
        raise ValueError("the walls do not enclose any rooms (the outside reaches every space)")
    taken = np.zeros_like(barrier, dtype=int)  # room number + 1

    def free(r, c):
        return 0 <= r < g.h and 0 <= c < g.w and inside[r, c] and taken[r, c] == 0

    def ray(r, c, dr, dc):
        n = 0
        while free(r + dr * (n + 1), c + dc * (n + 1)):
            n += 1
        return n

    def grow(x, y) -> list[float] | None:
        r0, c0 = g.r(y), g.c(x)
        if not free(r0, c0):
            # the label's centre may sit on furniture-free floor a little off; look nearby
            for d in range(1, 12):
                hits = [(r0 + dr * d, c0 + dc * d) for dr, dc in ((0, 1), (0, -1), (1, 0), (-1, 0))]
                hit = next((h for h in hits if free(*h)), None)
                if hit:
                    r0, c0 = hit
                    break
            else:
                return None
        ls, rs, ds, us = [], [], [], []
        for off in (-12, 0, 12):  # three rays each way, 300 mm apart: the median ignores a stray gap
            rr, cc = r0 + off, c0 + off
            if free(rr, c0):
                ls.append(ray(rr, c0, 0, -1))
                rs.append(ray(rr, c0, 0, 1))
            if free(r0, cc):
                ds.append(ray(r0, cc, -1, 0))
                us.append(ray(r0, cc, 1, 0))
        med = lambda v: sorted(v)[len(v) // 2]  # noqa: E731
        return [g.x(c0 - med(ls) - 0.5), g.y(r0 - med(ds) - 0.5), g.x(c0 + med(rs) + 0.5), g.y(r0 + med(us) + 0.5)]

    def solid_edge(rect, side) -> float:
        """How much of a room's edge has a wall, the outside or another room right behind it (0..1)."""
        x0, y0, x1, y1 = rect
        depth = range(1, int(300 / CELL) + 1)  # anything solid within 300 mm behind the edge

        def hard(r, c):
            return 0 <= r < g.h and 0 <= c < g.w and (barrier[r, c] or outside[r, c] or taken[r, c] > 0)

        if side in "WE":
            step, c = (-1, g.c(x0)) if side == "W" else (1, g.c(x1) - 1)
            vals = [any(hard(r, c + step * k) for k in depth) for r in range(g.r(y0), g.r(y1))]
        else:
            step, r = (-1, g.r(y0)) if side == "S" else (1, g.r(y1) - 1)
            vals = [any(hard(r + step * k, c) for k in depth) for c in range(g.c(x0), g.c(x1))]
        return sum(vals) / max(len(vals), 1)

    def fit_to_label(rect, size, cx, cy):
        """Shrink an open-plan room to the size in its label, keeping the side with a wall."""
        w, h = rect[2] - rect[0], rect[3] - rect[1]
        tol = 200
        best = None
        for k, (a, b) in enumerate((size, size[::-1])):  # labels usually say width (left-right) first
            if a > w + tol or b > h + tol:
                continue
            cost = max(0, w - a) + max(0, h - b) + (300 if k else 0)
            if best is None or cost < best[0]:
                best = (cost, a, b)
        if best is None:
            return rect, False
        _, a, b = best
        x0, y0, x1, y1 = rect
        if w - a > tol:
            sw, se = solid_edge(rect, "W"), solid_edge(rect, "E")
            keep_w = sw > se + 0.25 or (abs(sw - se) <= 0.25 and abs(cx - (x0 + a / 2)) <= abs(cx - (x1 - a / 2)))
            x0, x1 = (x0, x0 + a) if keep_w else (x1 - a, x1)
        if h - b > tol:
            ss, sn = solid_edge(rect, "S"), solid_edge(rect, "N")
            keep_s = ss > sn + 0.25 or (abs(ss - sn) <= 0.25 and abs(cy - (y0 + b / 2)) <= abs(cy - (y1 - b / 2)))
            y0, y1 = (y0, y0 + b) if keep_s else (y1 - b, y1)
        return [x0, y0, x1, y1], True

    def claim(f: Found):
        res.rooms.append(f)
        x0, y0, x1, y1 = f.rect
        sub = taken[g.r(y0):g.r(y1), g.c(x0):g.c(x1)]
        sub[(sub == 0) & inside[g.r(y0):g.r(y1), g.c(x0):g.c(x1)]] = len(res.rooms)

    # labels: those with a size first, as they can settle open-plan areas
    from .importer import NOT_A_NAME, NOT_NAMES

    labels = []
    for x, y, text in _labels(ents, scale):
        lines = [ln.strip() for ln in re.split(r"[\n\r]+|\\P", text) if ln.strip()]
        name = next((ln for ln in lines if not NOT_A_NAME.match(ln) and ln.upper() not in NOT_NAMES and sum(ch.isalpha() for ch in ln) >= 2
                     and not parse_size(ln)), None)
        on_grid = 0 <= g.r(y) < g.h and 0 <= g.c(x) < g.w
        if not name or not on_grid or outside[g.r(y), g.c(x)] or not (inside[g.r(y), g.c(x)] or _near_inside(inside, g, x, y)):
            continue  # titles, notes and labels outside the building
        labels.append((parse_size(text) is None, x, y, tidy_name(name), parse_size(text), text.replace("\n", " / ")))
    labels.sort(key=lambda t: t[0])

    stair_segs = [s for s in segs if STAIR_LAYER.search(s[0])]
    stairs = []
    if stair_segs:
        u = unary_union([LineString([(s[1], s[2]), (s[3], s[4])]).buffer(60) for s in stair_segs])
        for p in getattr(u, "geoms", [u]):
            x0, y0, x1, y1 = p.bounds
            x0, y0, x1, y1 = x0 + 60, y0 + 60, x1 - 60, y1 - 60
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            if (x1 - x0) * (y1 - y0) >= 1.5e6 and min(x1 - x0, y1 - y0) >= 700 and 0 <= g.r(cy) < g.h and 0 <= g.c(cx) < g.w and inside[g.r(cy), g.c(cx)]:
                stairs.append([x0, y0, x1, y1])

    def inside_room(x, y):
        return any(f.rect[0] - 1 <= x <= f.rect[2] + 1 and f.rect[1] - 1 <= y <= f.rect[3] + 1 for f in res.rooms)

    for no_size, x, y, name, size, text in labels:
        if no_size:
            continue
        rect = grow(x, y)
        if rect is None:
            res.notes.append(f"label {name!r}: no free floor around it")
            continue
        rect, _ = fit_to_label(rect, size, x, y)
        claim(Found(name, rect, "label", size, text))
    for st in stairs:
        if any(box(*f.rect).intersection(box(*st)).area > 0.5 * box(*st).area for f in res.rooms):
            continue  # a labelled staircase already covers it
        cx, cy = (st[0] + st[2]) / 2, (st[1] + st[3]) / 2
        rect = grow(cx, cy)
        if rect is None:
            continue
        # the stair's own outline, widened to a wall wherever one is within 400 mm
        out = list(st)
        for k, side in enumerate("WSEN"):
            lim = rect[k]
            if abs(lim - st[k]) <= 400:
                out[k] = lim
        claim(Found("Staircase", out, "stair"))
    for no_size, x, y, name, size, text in labels:
        if not no_size or inside_room(x, y):
            continue
        rect = grow(x, y)
        if rect is None:
            res.notes.append(f"label {name!r}: no free floor around it")
            continue
        claim(Found(name, rect, "label", None, text))

    # close thin strips (up to 900 mm) between a room and a wall or another room by widening the room
    for f in res.rooms:
        if f.source == "label" and f.label_size:
            continue
        for k, side in enumerate("WSEN"):
            x0, y0, x1, y1 = f.rect
            if side in "WE":
                step = -1 if side == "W" else 1
                c = g.c(x0) - 1 if side == "W" else g.c(x1)
                rows = range(g.r(y0), g.r(y1))
                n = 0
                while n < STRIP / CELL and sum(free(r, c + step * n) for r in rows) >= 0.9 * len(rows):
                    n += 1
                stop = sum(not (0 <= c + step * n < g.w) or barrier[r, c + step * n] or taken[r, c + step * n] > 0 for r in rows)
                if 0 < n < STRIP / CELL and stop >= 0.85 * len(rows):
                    f.rect[k] += step * n * CELL
            else:
                step = -1 if side == "S" else 1
                r = g.r(y0) - 1 if side == "S" else g.r(y1)
                cols = range(g.c(x0), g.c(x1))
                n = 0
                while n < STRIP / CELL and sum(free(r + step * n, c) for c in cols) >= 0.9 * len(cols):
                    n += 1
                stop = sum(not (0 <= r + step * n < g.h) or barrier[r + step * n, c] or taken[r + step * n, c] > 0 for c in cols)
                if 0 < n < STRIP / CELL and stop >= 0.85 * len(cols):
                    f.rect[k] += step * n * CELL
            i = res.rooms.index(f) + 1
            x0, y0, x1, y1 = f.rect
            sub = taken[g.r(y0):g.r(y1), g.c(x0):g.c(x1)]
            sub[(sub == 0) & inside[g.r(y0):g.r(y1), g.c(x0):g.c(x1)]] = i

    # what no label claimed: passages and lobbies
    for _ in range(12):
        left = inside & (taken == 0)
        if left.sum() * CELL * CELL < 1.5e6:
            break
        area, r0, c0, r1, c1 = _largest_rect(left)
        w, h = (c1 - c0) * CELL, (r1 - r0) * CELL
        if area * CELL * CELL < 1.5e6 or min(w, h) < 900:
            break
        rect = [g.x(c0), g.y(r0), g.x(c1), g.y(r1)]
        name = "Passage" if max(w, h) >= 2 * min(w, h) else "Lobby"
        claim(Found(name, rect, "leftover"))
        taken[r0:r1, c0:c1] = np.where(inside[r0:r1, c0:c1], len(res.rooms), taken[r0:r1, c0:c1])

    # rooms that meet with no wall (or overlap by a cell or two) share one edge exactly, so tidying them onto
    # wall centre lines later keeps them together
    for a in res.rooms:
        for b in res.rooms:
            if a is b:
                continue
            for k_hi, k_lo, o0, o1 in ((2, 0, 1, 3), (3, 1, 0, 2)):
                gap = b.rect[k_lo] - a.rect[k_hi]
                along = min(a.rect[o1], b.rect[o1]) - max(a.rect[o0], b.rect[o0])
                if -150 <= gap <= 60 and along > 300:
                    mid = (a.rect[k_hi] + b.rect[k_lo]) / 2
                    a.rect[k_hi] = b.rect[k_lo] = mid

    # ---- doors, openings and windows -----------------------------------------------------------
    def who(x, y):
        r, c = g.r(y), g.c(x)
        if not (0 <= r < g.h and 0 <= c < g.w) or outside[r, c]:
            return "outside"
        t = taken[r, c]
        return res.rooms[t - 1].name if t else None

    def sides(orient, c0, c1, centre):
        """Rooms on either side of a wall stretch: (low side, high side)."""
        probes = []
        for d in (-1, 1):
            hit = None
            for k in range(1, int(1200 / CELL)):
                p = (c0 - k * CELL if d < 0 else c1 + k * CELL)
                x, y = (centre, p) if orient == "H" else (p, centre)
                hit = who(x, y)
                if hit:
                    break
            probes.append(hit)
        return probes

    used = set()
    for gp in gaps:
        if gp.width < 500 or gp.glazed:
            continue
        lo, hi = sides(gp.orient, gp.c0, gp.c1, (gp.s + gp.e) / 2)
        if not lo or not hi or lo == hi or (lo == "outside" and hi == "outside"):
            continue
        kind = "door" if gp.door_block else "opening"
        a, b = (hi, lo) if lo == "outside" else (lo, hi)
        side = None
        if b == "outside":
            side = {("H", True): "N", ("H", False): "S", ("V", True): "E", ("V", False): "W"}[(gp.orient, hi == "outside")]
        res.doors.append({"a": a, "b": b, "orient": gp.orient, "centre": (gp.s + gp.e) / 2, "width": gp.width, "kind": kind,
                          "side": side, "why": "door block in a wall gap" if kind == "door" else "gap in a wall, no door drawn"})
        used.add(frozenset((a, b)))
    for o, c0, c1, s, e in windows:
        lo, hi = sides(o, c0, c1, (s + e) / 2)
        if (lo == "outside") == (hi == "outside") or not lo or not hi:
            continue  # glass between two rooms, or not on an outside wall
        room = hi if lo == "outside" else lo
        side = {("H", True): "S", ("H", False): "N", ("V", True): "W", ("V", False): "E"}[(o, lo == "outside")]
        res.windows.append({"room": room, "side": side, "orient": o, "centre": (s + e) / 2, "width": e - s})

    # rooms that meet with no wall between them: an opening as wide as the open stretch
    for i, a in enumerate(res.rooms):
        for b in res.rooms[i + 1:]:
            if frozenset((a.name, b.name)) in used:
                continue
            for orient, lo_r, hi_r in (("V", a, b), ("V", b, a), ("H", a, b), ("H", b, a)):
                k_hi, k_lo, o0, o1 = (2, 0, 1, 3) if orient == "V" else (3, 1, 0, 2)
                g0, g1 = lo_r.rect[k_hi], hi_r.rect[k_lo]
                if not -CELL <= g1 - g0 <= MAX_WALL:
                    continue
                s, e = max(lo_r.rect[o0], hi_r.rect[o0]), min(lo_r.rect[o1], hi_r.rect[o1])
                if e - s < 700:
                    continue
                # walk along the band between them: longest stretch with no wall and no glass
                mid = (g0 + g1) / 2
                best = cur = 0
                best_end = s
                n = int((e - s) / CELL)
                for k in range(n):
                    t = s + (k + 0.5) * CELL
                    lo_c, hi_c = min(g0, g1) - 150, max(g0, g1) + 150  # glass a little either side still divides them
                    cells = [(g.r(t), g.c(p)) if orient == "V" else (g.r(p), g.c(t)) for p in np.arange(lo_c, hi_c + 1, CELL)]
                    open_ = all(0 <= r < g.h and 0 <= c < g.w and not barrier[r, c] and not glass_arr[r, c] for r, c in cells)
                    cur = cur + 1 if open_ else 0
                    if cur > best:
                        best, best_end = cur, t + CELL / 2
                _ = mid
                if best * CELL >= 700:
                    width = best * CELL
                    res.doors.append({"a": lo_r.name, "b": hi_r.name, "orient": "V" if orient == "V" else "H",
                                      "centre": best_end - width / 2, "width": width, "kind": "opening", "side": None,
                                      "why": "the rooms are open to each other"})
                    used.add(frozenset((a.name, b.name)))
                    break

    th = sorted(w.thick for w in walls)
    if th:
        res.thickness = {"thinnest_mm": round(th[0]), "thickest_mm": round(th[-1]), "typical_mm": round(th[len(th) // 2])}
    return res


def _near_inside(inside: np.ndarray, g: Grid, x: float, y: float, reach: int = 8) -> bool:
    r, c = g.r(y), g.c(x)
    sub = inside[max(r - reach, 0):r + reach + 1, max(c - reach, 0):c + reach + 1]
    return bool(sub.size and sub.any())
