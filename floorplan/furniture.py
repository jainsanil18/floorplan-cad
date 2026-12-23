"""Furniture and fixtures: what kinds there are, how they are drawn on plan and built in 3D, and how they are
read out of a CAD drawing.

A piece stands in one room. Its position is the centre of its footprint, measured from the room's inside
south-west corner (the inside faces of the walls), so it moves with the room. `facing` is the side its front
faces: a bed's foot, a sofa's seat, a WC's bowl. The back is the opposite side, usually against a wall.
Pieces read from a drawing keep the drawing's own linework (`outline`) and footprint (`shape`), so the plan
looks like the original; pieces Claude adds get a standard symbol for their kind.

Besides the built-in kinds, the rules' `furniture_kinds` section holds the user's own (a pooja unit, a bar
counter, a swing): a size, a label, a material slot, the 3D shape as `parts` (boxes and cylinders, in fractions of
the piece so it scales when resized) and optional plan `lines`. Being rules, a project can have its own.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from shapely.geometry import LineString, Polygon, box
from shapely.ops import polygonize, unary_union

from . import materials as MAT

# kind: width (along the front), depth, height, label, which material slot, words that name it
KINDS: dict[str, dict] = {
    "bed": {"w": 1800, "d": 2000, "h": 520, "label": "Double bed", "slot": "furniture", "words": r"bed(?!room|side)|double|queen|king"},
    "single_bed": {"w": 900, "d": 1950, "h": 520, "label": "Single bed", "slot": "furniture", "words": r"single|\bcot\b|bunk"},
    "sofa": {"w": 2000, "d": 900, "h": 800, "label": "Sofa", "slot": "furniture", "words": r"sofa|couch|settee|sectional"},
    "armchair": {"w": 850, "d": 850, "h": 800, "label": "Armchair", "slot": "furniture", "words": r"arm\s*chair|easy"},
    "coffee_table": {"w": 1100, "d": 550, "h": 420, "label": "Coffee table", "slot": "furniture", "words": r"coffee|centre table|center table"},
    "dining_table": {"w": 1600, "d": 900, "h": 750, "label": "Dining table", "slot": "furniture", "words": r"dining|dinner"},
    "table": {"w": 1200, "d": 750, "h": 750, "label": "Table", "slot": "furniture", "words": r"table"},
    "chair": {"w": 460, "d": 480, "h": 900, "label": "Chair", "slot": "furniture", "words": r"chair|seat|stool"},
    "desk": {"w": 1200, "d": 600, "h": 750, "label": "Desk", "slot": "furniture", "words": r"desk|study|work"},
    "wardrobe": {"w": 1800, "d": 600, "h": 2100, "label": "Wardrobe", "slot": "furniture", "words": r"wardrobe|closet|almirah|cupboard|robe|shelf|shelves"},
    "tv_unit": {"w": 1800, "d": 450, "h": 500, "label": "TV unit", "slot": "furniture", "words": r"\btv\b|tele|media|console"},
    "storage": {"w": 1000, "d": 450, "h": 900, "label": "Storage unit", "slot": "furniture", "words": r"storage|cabinet|sideboard|chest|drawer|dresser|unit"},
    "counter": {"w": 2400, "d": 600, "h": 900, "label": "Kitchen counter", "slot": "furniture", "words": r"counter|platform|worktop|kitchen|hob|sink"},
    "fridge": {"w": 700, "d": 700, "h": 1800, "label": "Fridge", "slot": "fixtures", "words": r"fridge|refrig"},
    "washing_machine": {"w": 600, "d": 600, "h": 850, "label": "Washing machine", "slot": "fixtures", "words": r"wash|laundry|\bwm\b|dryer"},
    "wc": {"w": 400, "d": 650, "h": 400, "label": "WC", "slot": "fixtures", "words": r"\bwc\b|w\.c|toilet|commode|pan\b|ewc|iwc"},
    "basin": {"w": 550, "d": 450, "h": 850, "label": "Wash basin", "slot": "fixtures", "words": r"basin|lav|vanity|wash\s*hand|whb"},
    "shower": {"w": 900, "d": 900, "h": 60, "label": "Shower", "slot": "fixtures", "words": r"shower"},
    "bathtub": {"w": 1700, "d": 750, "h": 550, "label": "Bathtub", "slot": "fixtures", "words": r"bath\s*tub|\btub\b"},
    "plant": {"w": 500, "d": 500, "h": 900, "label": "Plant", "slot": "furniture", "words": r"plant|pot|tree"},
    "furniture": {"w": 1000, "d": 600, "h": 750, "label": "Furniture", "slot": "furniture", "words": r"$^"},
}
FACINGS = ("N", "S", "E", "W")
TABLES = {"table", "dining_table", "coffee_table", "desk"}
SLOTS = ("furniture", "upholstery", "fixtures", "plants")
PART_SHAPES = ("box", "cylinder")


def all_kinds(rules: dict | None = None) -> dict[str, dict]:
    """The built-in kinds and the user's own (from the rules' furniture_kinds)."""
    own = (rules or {}).get("furniture_kinds") or {}
    out = dict(KINDS)
    for k, v in own.items():
        if isinstance(v, dict) and k not in KINDS:
            out[k] = {"label": k.replace("_", " ").capitalize(), "slot": "furniture", "words": r"$^", **v, "custom": True}
    return out


def kind_info(kind: str, rules: dict | None = None) -> dict:
    kinds = all_kinds(rules)
    if kind not in kinds:
        own = sorted(set(kinds) - set(KINDS))
        raise ValueError(f"kind must be one of {sorted(KINDS)}" + (f", or your own: {own}" if own else "")
                         + "; add_furniture_kind makes a new one")
    return kinds[kind]


def _frac(v, what: str, lo: float = 0.0, hi: float = 1.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{what} is a number") from None
    if not lo <= x <= hi:
        raise ValueError(f"{what} is a fraction of the piece, {lo} to {hi}")
    return x


def check_kind(entry: dict) -> dict:
    """Validate the user's own furniture kind; returns it cleaned. Sizes in mm; parts and lines in fractions of the
    piece: u along its front (0 = left as you face it from the front... its width), v from its back (0) to its
    front (1), z from the floor (0) to its top (1)."""
    if not isinstance(entry, dict):
        raise ValueError("a furniture kind is {label, width, depth, height, slot, parts, lines}")
    label = " ".join(str(entry.get("label") or "").split())
    if not label or len(label) > 60:
        raise ValueError("give the piece a label (up to 60 characters)")
    out: dict = {"label": label}
    for k, lo, hi in (("w", 50, 12000), ("d", 50, 12000), ("h", 10, 6000)):
        try:
            v = float(entry[k])
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"{k} (mm) is needed: w along its front, d front to back, h its height") from None
        if not lo <= v <= hi:
            raise ValueError(f"{k} must be between {lo} and {hi} mm")
        out[k] = v
    slot = entry.get("slot") or "furniture"
    if slot not in SLOTS:
        raise ValueError(f"slot (which material it takes) is one of {', '.join(SLOTS)}")
    out["slot"] = slot
    if entry.get("material"):
        out["material"] = str(entry["material"])
    parts = entry.get("parts") or []
    if not isinstance(parts, list) or len(parts) > 60:
        raise ValueError("parts is a list of up to 60 boxes and cylinders")
    out["parts"] = []
    for i, pt in enumerate(parts):
        what = f"part {i + 1}"
        if not isinstance(pt, dict) or pt.get("shape", "box") not in PART_SHAPES:
            raise ValueError(f"{what}: shape is box or cylinder")
        c = {"shape": pt.get("shape", "box")}
        for k in ("u", "v", "z"):
            c[k] = _frac(pt.get(k, 0), f"{what} {k}")
        for k, base in (("w", "u"), ("d", "v"), ("h", "z")):
            c[k] = _frac(pt.get(k, 1 - c[base]), f"{what} {k}")
            if c[k] <= 0 or c[base] + c[k] > 1.0001:
                raise ValueError(f"{what}: {base} + {k} must stay inside the piece (0 to 1), and {k} above 0")
        if pt.get("slot"):
            if pt["slot"] not in SLOTS:
                raise ValueError(f"{what}: slot is one of {', '.join(SLOTS)}")
            c["slot"] = pt["slot"]
        if pt.get("material"):
            c["material"] = str(pt["material"])
        out["parts"].append(c)
    lines = entry.get("lines") or []
    if not isinstance(lines, list) or len(lines) > 100:
        raise ValueError("lines is a list of up to 100 polylines [[u, v], ...]")
    out["lines"] = []
    for i, ln in enumerate(lines):
        if not isinstance(ln, list) or len(ln) < 2:
            raise ValueError(f"line {i + 1}: at least two points [[u, v], ...]")
        out["lines"].append([[_frac(q[0], f"line {i + 1} u"), _frac(q[1], f"line {i + 1} v")] for q in ln])
    return out


def footprint_size(kind: str, facing: str, width: float | None = None, depth: float | None = None,
                   rules: dict | None = None) -> tuple[float, float]:
    """Footprint along x and y for a piece of this kind facing that way."""
    k = kind_info(kind, rules)
    w, d = float(width or k["w"]), float(depth or k["d"])
    return (w, d) if facing in ("N", "S") else (d, w)


# ---- local coordinates: u along the front (0..w), v from the back (0) to the front (d) -------------------

class Frame:
    def __init__(self, x0: float, y0: float, x1: float, y1: float, facing: str):
        self.x0, self.y0, self.x1, self.y1, self.facing = x0, y0, x1, y1, facing
        self.w = (x1 - x0) if facing in ("N", "S") else (y1 - y0)
        self.d = (y1 - y0) if facing in ("N", "S") else (x1 - x0)

    def p(self, u: float, v: float) -> tuple[float, float]:
        f = self.facing
        if f == "N":
            return self.x0 + u, self.y0 + v
        if f == "S":
            return self.x1 - u, self.y1 - v
        if f == "E":
            return self.x0 + v, self.y1 - u
        return self.x1 - v, self.y0 + u

    def rect(self, u0, v0, u1, v1) -> list[tuple[float, float]]:
        return [self.p(u0, v0), self.p(u1, v0), self.p(u1, v1), self.p(u0, v1), self.p(u0, v0)]

    def poly(self, u0, v0, u1, v1) -> Polygon:
        return Polygon(self.rect(u0, v0, u1, v1)[:-1])

    def ellipse(self, cu, cv, ru, rv, n=24) -> list[tuple[float, float]]:
        pts = [self.p(cu + ru * math.cos(2 * math.pi * k / n), cv + rv * math.sin(2 * math.pi * k / n)) for k in range(n)]
        return pts + [pts[0]]


def symbol(kind: str, fr: Frame, info: dict | None = None) -> list[list[tuple[float, float]]]:
    """Plan symbol lines for a piece (closed polylines repeat their first point). info: a user's own kind."""
    w, d = fr.w, fr.d
    out = [fr.rect(0, 0, w, d)]
    if info and info.get("custom"):
        for pt in info.get("parts") or []:  # the outline of each part seen from above, unless it is the whole piece
            u0, v0, u1, v1 = pt["u"] * w, pt["v"] * d, (pt["u"] + pt["w"]) * w, (pt["v"] + pt["d"]) * d
            if (u1 - u0) < w * 0.99 or (v1 - v0) < d * 0.99:
                out.append(fr.ellipse((u0 + u1) / 2, (v0 + v1) / 2, (u1 - u0) / 2, (v1 - v0) / 2)
                           if pt["shape"] == "cylinder" else fr.rect(u0, v0, u1, v1))
        out += [[fr.p(u * w, v * d) for u, v in ln] for ln in info.get("lines") or []]
        return out
    if kind in ("bed", "single_bed"):
        n = 2 if w >= 1300 else 1
        pw = (w - 100 * (n + 1)) / n
        for i in range(n):
            u = 100 + i * (pw + 100)
            out.append(fr.rect(u, 80, u + pw, min(380, d * 0.2)))
        out.append([fr.p(0, d * 0.32), fr.p(w, d * 0.32)])  # turned-down cover
    elif kind in ("sofa", "armchair"):
        arm = min(160, w * 0.15)
        out.append([fr.p(arm, min(220, d * 0.3)), fr.p(w - arm, min(220, d * 0.3))])
        out.append([fr.p(arm, d), fr.p(arm, 0)])
        out.append([fr.p(w - arm, d), fr.p(w - arm, 0)])
    elif kind == "chair":
        out.append([fr.p(0, min(80, d * 0.2)), fr.p(w, min(80, d * 0.2))])
    elif kind == "wc":
        tank = min(180, d * 0.3)
        out.append(fr.rect(w * 0.08, 0, w * 0.92, tank))
        out.append(fr.ellipse(w / 2, tank + (d - tank) / 2, w * 0.4, (d - tank) * 0.47))
    elif kind == "basin":
        out.append(fr.ellipse(w / 2, d * 0.55, w * 0.36, d * 0.32))
    elif kind in ("wardrobe", "fridge", "washing_machine", "storage"):
        out.append([fr.p(0, d), fr.p(w, 0)])
    elif kind == "counter":
        out.append([fr.p(0, d - 40), fr.p(w, d - 40)])
    elif kind == "shower":
        out += [[fr.p(0, 0), fr.p(w, d)], [fr.p(w, 0), fr.p(0, d)]]
    elif kind == "bathtub":
        out.append(fr.rect(70, 70, w - 70, d - 70))
    elif kind == "plant":
        out = [fr.ellipse(w / 2, d / 2, w / 2, d / 2)]
    return out


SOFT = {"sofa", "armchair"}


def solids(kind: str, fr: Frame, height: float | None = None, shape: Polygon | None = None,
           info: dict | None = None) -> list[tuple[Polygon, float, float, str]]:
    """3D parts as (footprint, z0, z1, slot) above the floor; slot is furniture, upholstery or fixtures.
    info: a user's own kind (its parts)."""
    info = info or kind_info(kind)
    h = float(height or info["h"])
    w, d = fr.w, fr.d
    hard = info["slot"]
    if info.get("custom"):
        if shape is not None:
            return [(shape, 0, h, hard)]
        out = []
        for pt in info.get("parts") or [{"shape": "box", "u": 0, "v": 0, "z": 0, "w": 1, "d": 1, "h": 1}]:
            u0, v0, u1, v1 = pt["u"] * w, pt["v"] * d, (pt["u"] + pt["w"]) * w, (pt["v"] + pt["d"]) * d
            foot = (Polygon(fr.ellipse((u0 + u1) / 2, (v0 + v1) / 2, (u1 - u0) / 2, (v1 - v0) / 2)[:-1])
                    if pt["shape"] == "cylinder" else fr.poly(u0, v0, u1, v1))
            out.append((foot, pt["z"] * h, (pt["z"] + pt["h"]) * h, pt.get("slot") or hard))
        return out
    soft = "upholstery" if kind in SOFT else hard
    if shape is not None and kind not in TABLES | {"chair"}:
        return [(shape, 0, h, soft)]  # the drawing's own footprint: an L-shaped sofa stays L-shaped
    if kind in ("bed", "single_bed"):
        return [(fr.poly(0, 0, w, d), 0, h - 200, hard), (fr.poly(25, 60, w - 25, d - 25), h - 200, h, "upholstery"),
                (fr.poly(0, 0, w, 60), 0, h + 450, hard)]
    if kind in SOFT:
        arm = min(160, w * 0.15)
        back = min(220, d * 0.3)
        return [(fr.poly(0, 0, w, d), 0, 430, soft), (fr.poly(0, 0, w, back), 430, h, soft),
                (fr.poly(0, back, arm, d), 430, 620, soft), (fr.poly(w - arm, back, w, d), 430, 620, soft)]
    if kind in TABLES:
        leg = 50
        return [(fr.poly(0, 0, w, d), h - 35, h, hard)] + [(fr.poly(u, v, u + leg, v + leg), 0, h - 35, hard)
                                                           for u in (40, w - 40 - leg) for v in (40, d - 40 - leg)]
    if kind == "chair":
        leg = 35
        return [(fr.poly(0, 0, w, d), 420, 460, hard), (fr.poly(0, 0, w, 50), 460, h, hard)] + \
               [(fr.poly(u, v, u + leg, v + leg), 0, 420, hard) for u in (20, w - 20 - leg) for v in (20, d - 20 - leg)]
    if kind == "wc":
        tank = min(180, d * 0.3)
        bowl = Polygon(fr.ellipse(w / 2, tank + (d - tank) / 2, w * 0.4, (d - tank) * 0.47)[:-1])
        return [(fr.poly(w * 0.08, 0, w * 0.92, tank), 0, 780, hard), (bowl, 0, h, hard)]
    if kind == "plant":
        return [(Polygon(fr.ellipse(w / 2, d / 2, w * 0.3, d * 0.3)[:-1]), 0, 350, "fixtures"),
                (Polygon(fr.ellipse(w / 2, d / 2, w / 2, d / 2)[:-1]), 350, h, "plants")]
    return [(fr.poly(0, 0, w, d), 0, h, hard)]


# ---- reading furniture from a drawing --------------------------------------------------------------

FURN_LAYER = re.compile(r"furn|fixt|sanit|plumb|equip|appl|kitchen|bath|interior|loose|fittings|^i-|^ff", re.I)
NOT_FURN_LAYER = re.compile(r"wall|window|glaz|door|stair|step|dim|text|anno|grid|axis|centre|center|hatch|site|plot|"
                            r"title|border|defpoints|column|beam|struct|ceiling|roof|elev", re.I)
DASHED = re.compile(r"dash|hidden|center|phantom|dot", re.I)


@dataclass
class Piece:
    rect: tuple[float, float, float, float]  # drawing mm
    lines: list[list[tuple[float, float]]]  # drawing mm
    shape: Polygon | None
    name: str  # block name or layer, for guessing the kind
    from_block: bool


def _flat(e, scale: float) -> list[list[tuple[float, float]]]:
    from ezdxf import path as ezpath

    try:
        p = ezpath.make_path(e)
    except (TypeError, ValueError, AttributeError):
        return []
    out = []
    for sub in p.sub_paths() if p.has_sub_paths else [p]:
        pts = [(v[0] * scale, v[1] * scale) for v in sub.flattening(distance=1.0 / max(scale, 1e-9) * 10)]
        if len(pts) >= 2:
            out.append(pts)
    return out


def _linetype(e, doc) -> str:
    lt = e.dxf.get("linetype", "BYLAYER")
    if lt.upper() == "BYLAYER":
        layer = doc.layers.get(e.dxf.get("layer", "0")) if doc else None
        lt = layer.dxf.get("linetype", "CONTINUOUS") if layer is not None else "CONTINUOUS"
    return lt


def read_pieces(msp, scale: float, door_boxes: list[tuple[float, float, float, float]]) -> list[Piece]:
    """Furniture-like geometry: block inserts that are not doors, and loose linework on furniture layers
    (or on layers that are not walls, doors, windows, stairs, text or dimensions), grouped into pieces."""
    doc = msp.doc
    pieces: list[Piece] = []
    loose: list[tuple[str, list]] = []
    for e in msp:
        t = e.dxftype()
        layer = e.dxf.get("layer", "0")
        if t in ("TEXT", "MTEXT", "DIMENSION", "HATCH", "LEADER", "MULTILEADER", "ATTRIB", "POINT", "VIEWPORT", "IMAGE"):
            continue
        if DASHED.search(_linetype(e, doc)):
            continue  # overhead lines, voids, cut lines: not furniture
        if t == "INSERT":
            try:
                ents = [v for v in e.virtual_entities() if v.dxftype() not in ("TEXT", "MTEXT", "ATTRIB", "HATCH")]
            except Exception:  # noqa: BLE001
                continue
            lines = [ln for v in ents for ln in _flat(v, scale)]
            if not lines:
                continue
            xs = [p[0] for ln in lines for p in ln]
            ys = [p[1] for ln in lines for p in ln]
            r = (min(xs), min(ys), max(xs), max(ys))
            if any(box(*r).intersection(box(*b)).area > 0.6 * box(*r).area for b in door_boxes):
                continue  # a door
            if re.search(r"door|window|win\b|^dr\b|^d\d|^w\d|floor-\d|north|arrow|title|grid", e.dxf.name, re.I):
                continue
            if NOT_FURN_LAYER.search(layer) and not re.search(r"furn|bed|sofa|chair|table|wc|basin|bath|sink", e.dxf.name, re.I):
                continue
            pieces.append(Piece(r, lines, _shape(lines), e.dxf.name, True))
            continue
        if FURN_LAYER.search(layer) or not NOT_FURN_LAYER.search(layer):
            loose.append((layer, _flat(e, scale)))
    # loose linework: group what touches into pieces
    geoms = [(layer, LineString(ln)) for layer, lns in loose for ln in lns if len(ln) >= 2 and LineString(ln).length > 0]
    if geoms:
        blobs = unary_union([g.buffer(25) for _, g in geoms])
        for blob in getattr(blobs, "geoms", [blobs]):
            members = [(layer, g) for layer, g in geoms if blob.intersects(g)]
            lines = [list(g.coords) for _, g in members]
            x0, y0, x1, y1 = blob.bounds
            r = (x0 + 25, y0 + 25, x1 - 25, y1 - 25)
            layers = sorted({layer for layer, _ in members})
            pieces.append(Piece(r, lines, _shape(lines), layers[0], False))
    return [p for p in pieces if max(p.rect[2] - p.rect[0], p.rect[3] - p.rect[1]) >= 250]  # soap dishes, taps, crumbs


def _shape(lines) -> Polygon | None:
    """The footprint a piece's own lines enclose, if they enclose most of its box."""
    ls = [LineString(ln) for ln in lines if len(ln) >= 2]
    if not ls:
        return None
    faces = unary_union(list(polygonize(unary_union(ls))))
    if faces.is_empty:
        return None
    x0, y0, x1, y1 = unary_union(ls).bounds
    if faces.area < 0.3 * max((x1 - x0) * (y1 - y0), 1):
        return None
    hull = faces.buffer(5).buffer(-5)
    if hull.geom_type == "MultiPolygon":
        hull = max(hull.geoms, key=lambda g: g.area)
    return Polygon(hull.exterior) if hull.geom_type == "Polygon" else None


def guess_kind(name: str, w: float, d: float, room_type: str, fill: float) -> str:
    """A piece's kind from its block name, its size (mm, w >= d) and the room it is in."""
    low = name.lower()
    for kind, k in KINDS.items():
        if kind != "furniture" and re.search(k["words"], low):
            if kind == "bed" and w < 1300:
                return "single_bed"
            return kind
    big, small = max(w, d), min(w, d)
    if room_type in ("bathroom", "toilet"):
        if big >= 1500 and small >= 650:
            return "bathtub"
        if big <= 800 and small >= 300:
            return "wc" if big / max(small, 1) > 1.25 else "basin"
        if small <= 700 and big > 800:
            return "counter"
        return "furniture"
    if room_type in ("kitchen", "utility"):
        if 450 <= small <= 750 and big >= 900:
            return "counter"
        if 550 <= small <= 800 and big <= 800:
            return "fridge" if room_type == "kitchen" else "washing_machine"
        return "storage"
    if 350 <= small and big <= 650:
        return "chair"
    if room_type == "bedroom" and small >= 1300 and big >= 1800:
        return "bed"
    if room_type == "bedroom" and 800 <= small < 1300 and big >= 1800:
        return "single_bed"
    if room_type in ("living", "foyer", "corridor") and big >= 1400 and (fill < 0.75 or 650 <= small <= 1100):
        return "sofa"
    if room_type in ("living",) and 650 <= small <= 1000 and big <= 1100:
        return "armchair"
    if 300 <= small <= 700 and big >= 900:
        if room_type == "living" and small <= 600:
            return "tv_unit"
        return "wardrobe" if room_type in ("bedroom", "store") else "storage"
    if room_type == "dining" and big >= 900:
        return "dining_table"
    if room_type == "living" and big >= 700:
        return "coffee_table"
    return "furniture"


HEAD_ON = {"wc", "basin"}  # their back is a short side: a WC's cistern (beds: drawn with side tables, any way)
LONG_BACK = {"sofa", "counter", "storage", "wardrobe", "tv_unit", "desk", "bathtub", "fridge", "washing_machine"}


def facing_from_room(rect: tuple[float, float, float, float], room: tuple[float, float, float, float], kind: str = "") -> str:
    """Which way a piece faces: away from the wall it stands closest to, back to the wall the way its kind stands."""
    x0, y0, x1, y1 = rect
    rx0, ry0, rx1, ry1 = room
    gaps = {"N": y0 - ry0, "S": ry1 - y1, "E": x0 - rx0, "W": rx1 - x1}  # facing N means its back is to the south wall
    w, d = x1 - x0, y1 - y0
    long_x = w > 1.1 * d if kind in LONG_BACK else d > 1.1 * w if kind in HEAD_ON else None
    long_y = d > 1.1 * w if kind in LONG_BACK else w > 1.1 * d if kind in HEAD_ON else None
    if long_x:  # the back runs along x: it backs onto the north or south wall
        gaps = {k: gaps[k] for k in ("N", "S")}
    elif long_y:
        gaps = {k: gaps[k] for k in ("E", "W")}
    return min(gaps, key=gaps.get)


def close_against_room(lines, room: tuple[float, float, float, float]) -> Polygon | None:
    """Counters, shelves and built-in wardrobes are often drawn as just their front line(s), with the room's
    walls closing them off. Their footprint is the space between those lines and the walls."""
    ls = [LineString(ln) for ln in lines if len(ln) >= 2]
    if not ls:
        return None
    rb = box(*room)
    edge = rb.exterior
    ties = []  # the drawing's walls and ours differ by a few mm: join ends that stop just short of a wall
    for ln in ls:
        for end in (ln.coords[0], ln.coords[-1]):
            from shapely.geometry import Point

            pt = Point(end)
            if 0 < edge.distance(pt) <= 150:
                ties.append(LineString([end, edge.interpolate(edge.project(pt)).coords[0]]))
    faces = list(polygonize(unary_union(ls + ties + [edge])))
    near = unary_union(ls).buffer(30)
    # a band along the walls (counter, shelves) is thin: area over half its perimeter is about its depth
    keep = [f for f in faces if f.area < 0.5 * rb.area and f.intersects(near) and f.buffer(30).intersects(rb.exterior)
            and 250 <= 2 * f.area / f.length <= 900]
    if not keep:
        return None
    u = unary_union(keep).buffer(5).buffer(-5)
    if u.geom_type == "MultiPolygon":
        u = max(u.geoms, key=lambda g: g.area)
    return Polygon(u.exterior) if u.geom_type == "Polygon" and u.area > 0 else None


# ---- a stored piece in plan coordinates --------------------------------------------------------------

def placed(plan, rules, f) -> tuple[tuple[float, float, float, float], Frame]:
    """A piece's footprint rectangle in plan coordinates, and its local frame."""
    from .model import clear_rect

    x1, y1, _, _ = clear_rect(plan, plan.room(f.room), rules)
    cx, cy = x1 + f.x, y1 + f.y
    rect = (cx - f.w / 2, cy - f.d / 2, cx + f.w / 2, cy + f.d / 2)
    return rect, Frame(*rect, f.facing)


def plan_lines(plan, rules, f) -> list[list[tuple[float, float]]]:
    rect, fr = placed(plan, rules, f)
    if f.outline:
        cx, cy = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
        return [[(cx + p[0], cy + p[1]) for p in ln] for ln in f.outline]
    kinds = all_kinds(rules)
    kind = f.kind if f.kind in kinds else "furniture"  # a kind the rules no longer have: a plain piece
    return symbol(kind, fr, kinds[kind])


def plan_solids(plan, rules, f) -> list[tuple[Polygon, float, float, str, str | None]]:
    """The piece's 3D parts in plan coordinates: (footprint, z0, z1, slot, its own material's id or None)."""
    rect, fr = placed(plan, rules, f)
    shape = None
    if f.shape:
        cx, cy = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
        shape = Polygon([(cx + p[0], cy + p[1]) for p in f.shape]).buffer(0)
        if shape.is_empty or shape.area > 0.9 * f.w * f.d:
            shape = None  # (nearly) its own box: the kind's usual shape looks better than a plain block
    kinds = all_kinds(rules)
    kind = f.kind if f.kind in kinds else "furniture"
    out = solids(kind, fr, f.height, shape, kinds[kind])
    info = kinds[kind]
    own = [pt.get("material") for pt in info.get("parts") or []] if info.get("custom") else []
    own = own if len(own) == len(out) else [None] * len(out)
    soft = any(slot == "upholstery" for *_, slot in out)  # a sofa's or a bed's material is its fabric, not its frame

    def mat(slot: str, part: str | None) -> str | None:
        main = slot == "upholstery" or not soft
        return MAT.own(rules, f.material if main else None, part, info.get("material") if main else None)

    return [(p, z0, z1, slot, mat(slot, pm)) for (p, z0, z1, slot), pm in zip(out, own)]


def footprint_poly(plan, rules, f) -> Polygon:
    return unary_union([p for p, *_ in plan_solids(plan, rules, f)])


def face_chairs(plan, rules) -> None:
    """Chairs face the table (or desk) they are drawn round, not the nearest wall."""
    for c in plan.furniture:
        if c.kind != "chair":
            continue
        tables = [t for t in plan.furniture if t.room == c.room and t.kind in TABLES]
        if not tables:
            continue
        t = min(tables, key=lambda t: math.hypot(t.x - c.x, t.y - c.y))
        vx, vy = t.x - c.x, t.y - c.y  # towards the table, in units of its half sizes
        ux, uy = vx / max(t.w / 2, 1), vy / max(t.d / 2, 1)
        if max(abs(ux), abs(uy)) > 1 + 1200 / max(min(t.w, t.d) / 2, 1):
            continue  # too far away to be one of its chairs
        c.facing = ("E" if vx > 0 else "W") if abs(ux) >= abs(uy) else ("N" if vy > 0 else "S")


ANGLE = {"N": 0, "W": 90, "S": 180, "E": 270}  # a piece facing N turned a quarter anticlockwise faces W


def turn(points: list, old: str, new: str) -> list:
    """Points (relative to the centre) turned so a piece facing `old` faces `new`."""
    a = math.radians((ANGLE[new] - ANGLE[old]) % 360)
    c, s = round(math.cos(a)), round(math.sin(a))
    return [(round(x * c - y * s, 1), round(x * s + y * c, 1)) for x, y in points]


def face(f, facing: str) -> None:
    """Turn a placed piece to face another way, on the spot, with the drawing's own lines."""
    if facing == f.facing:
        return
    if (f.facing in ("N", "S")) != (facing in ("N", "S")):
        f.w, f.d = f.d, f.w
    f.outline = [turn(ln, f.facing, facing) for ln in f.outline]
    f.shape = turn(f.shape, f.facing, facing)
    f.facing = facing


def against_wall(side: str, position: float, fw: float, fd: float, cw: float, cd: float, gap: float = 0) -> tuple[float, float]:
    """Centre (from the room's inside south-west corner) of a footprint fw x fd with its back to wall `side`,
    `position` 0..1 along that wall (from west or south), inside a clear room cw x cd."""
    position = min(max(position, 0.0), 1.0)
    if side in ("N", "S"):
        x = fw / 2 + position * max(cw - fw, 0)
        y = cd - fd / 2 - gap if side == "N" else fd / 2 + gap
    else:
        y = fd / 2 + position * max(cd - fd, 0)
        x = cw - fw / 2 - gap if side == "E" else fw / 2 + gap
    return round(x, 1), round(y, 1)
