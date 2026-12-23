"""Element kinds: what a column, a chajja, a shaft, a beam or a light point is, as data.

Every kind names a bucket, and the bucket decides how its elements are placed and what they do to the rest of the
building. The buckets are code; the kinds are data, so Claude can define a new one in the middle of a chat
(define_element_kind) and it is drawn, built in 3D, exported to IFC and checked like the built-in ones.

Buckets:
- point:  one spot on the building's grid (a column, a pier, a pillar): a rectangle w x d or a circle of diameter w,
          rising from z above the floor, h tall or up to the floor above.
- wall:   along a wall, on its outside or inside face, often over a door or window (a chajja, a loft shelf, a sill
          band): d deep from the wall face, h thick, its base z above the floor or above the opening's head or sill.
- area:   a part of a floor (a sunken toilet, a raised platform, a shaft, a loft or roof slab, a ramp, a lift). mode
          'level' drops or raises the floor by offset; 'void' cuts a hole through the floors and slabs up to another
          storey; 'slab' adds a slab h thick at z above the floor (z_ref 'top': at the top of the walls, a roof);
          'ramp' slopes up by offset (0: from the ground outside up to the floor) towards its side; 'lift' is a shaft
          with walls wall_mm thick round it, a landing door on its side at every storey, overrun_mm above the top.
          An area with a usual size w x d can also be placed by its centre x, y.
- line:   a run between points (a beam, a parapet, a railing, a compound wall): w wide, h tall, its base at z above
          the floor (z_ref 'floor'), hanging under the floor above (z_ref 'soffit', a beam) or on top of the walls
          (z_ref 'top', a parapet on a roof slab).
- symbol: a mark on plan only (a north arrow, a light point, a tap, a floor trap): strokes and circles in fractions
          of its size, and optional text.

Besides the built-in kinds, the rules' `element_kinds` section holds the user's own. Being rules, a project can
have its own, or they can live in a rules file shared by a whole office.
"""

from __future__ import annotations

import re

BUCKETS = ("point", "wall", "area", "line", "symbol")
LATER_BUCKETS: tuple = ()
SHAPES = ("rect", "round")
PLAN_STYLES = ("solid", "hatch", "outline", "dashed")  # dashed: above the plan's cut, seen from below
SLOTS = ("walls", "floors", "doors", "glass", "stairs", "rails", "slabs", "furniture", "upholstery", "fixtures")
IFC_CLASSES = ("IfcColumn", "IfcBeam", "IfcSlab", "IfcRailing", "IfcWall", "IfcMember", "IfcPlate", "IfcCovering",
               "IfcShadingDevice", "IfcPile", "IfcFooting", "IfcFurniture", "IfcRamp", "IfcTransportElement",
               "IfcBuildingElementProxy", "none")
QUANTITIES = ("count", "length", "area", "volume")
RESERVED_TAGS = {"D", "W", "F", "ST", "SEC"}  # doors, windows, furniture, stairs and sections use these
WALL_FACES = ("outside", "inside")
Z_REFS = {"point": ("floor",), "wall": ("floor", "head", "sill"), "area": ("floor", "top", "ground"), "line": ("floor", "soffit", "top"),
          "symbol": ("floor",)}
AREA_MODES = ("level", "void", "slab", "ramp", "lift")
LINE_STYLES = ("solid", "rail")

# the checks a kind can ask for (a fixed menu: kinds hold settings, never code)
CHECKS = {
    "inside_building": "it stands inside the building's outside walls (error)",
    "clear_of_openings": "it does not stand in a door or window (error; point elements)",
    "clear_of_stair": "it does not stand on a stair flight or in a stairwell (error)",
    "no_overlap": "it does not overlap another element of its bucket (error)",
    "stacked": "on an upper storey, an element of a stacked kind stands under it (warning: a floating column needs a transfer beam)",
    "max_spacing_mm": "along each grid line, neighbours are at most this far apart, centre to centre (warning; null = no limit)",
    "clear_of_furniture": "no furniture stands in it (warning)",
    "inside_room": "an area stays inside its room (error; area elements)",
    "supported": "a beam's two ends sit on columns or walls (warning; line elements)",
    "max_span_mm": "a beam or other line runs at most this far between supports (warning; null = no limit)",
}
DEFAULT_CHECKS = {"inside_building": True, "clear_of_openings": True, "clear_of_stair": True, "no_overlap": True,
                  "stacked": False, "max_spacing_mm": None, "clear_of_furniture": True, "inside_room": True,
                  "supported": False, "max_span_mm": None}
_COL_CHECKS = {**DEFAULT_CHECKS, "stacked": True, "max_spacing_mm": 5000}

KINDS: dict[str, dict] = {
    # ---- point
    "column": {"bucket": "point", "label": "Column", "tag": "C", "shape": "rect", "w": 230, "d": 450, "h": None, "z": 0,
               "plan": "solid", "layer": "S-COLS", "slot": "walls", "ifc": "IfcColumn", "quantity": "count",
               "joins_walls": True, "checks": _COL_CHECKS},
    "round_column": {"bucket": "point", "label": "Round column", "tag": "C", "shape": "round", "w": 300, "d": 300, "h": None,
                     "z": 0, "plan": "solid", "layer": "S-COLS", "slot": "walls", "ifc": "IfcColumn", "quantity": "count",
                     "joins_walls": True, "checks": _COL_CHECKS},
    # ---- wall
    "chajja": {"bucket": "wall", "label": "Chajja", "tag": "CH", "face": "outside", "d": 600, "h": 100, "z": 150,
               "z_ref": "head", "overhang": 150, "plan": "dashed", "layer": "A-CHAJ", "slot": "slabs",
               "ifc": "IfcShadingDevice", "quantity": "length", "checks": DEFAULT_CHECKS},
    "loft": {"bucket": "wall", "label": "Loft", "tag": "L", "face": "inside", "d": 600, "h": 75, "z": 2100, "z_ref": "floor",
             "overhang": 0, "plan": "dashed", "layer": "A-LOFT", "slot": "slabs", "ifc": "IfcSlab", "quantity": "area",
             "checks": DEFAULT_CHECKS},
    "sill_band": {"bucket": "wall", "label": "Sill band", "tag": "SB", "face": "outside", "d": 50, "h": 75, "z": -75,
                  "z_ref": "sill", "overhang": 0, "plan": "outline", "layer": "A-ELEV", "slot": "walls",
                  "ifc": "IfcCovering", "quantity": "length", "checks": DEFAULT_CHECKS},
    # ---- area
    "sunken_slab": {"bucket": "area", "label": "Sunken slab", "tag": "SK", "mode": "level", "offset": -300, "z": 0, "h": 0,
                    "z_ref": "floor", "plan": "hatch", "layer": "A-FLOR-LEVL", "slot": "floors", "ifc": "IfcSlab",
                    "quantity": "area", "checks": DEFAULT_CHECKS},
    "raised_platform": {"bucket": "area", "label": "Raised platform", "tag": "RP", "mode": "level", "offset": 450, "z": 0,
                        "h": 0, "z_ref": "floor", "plan": "outline", "layer": "A-FLOR-LEVL", "slot": "floors",
                        "ifc": "IfcSlab", "quantity": "area", "checks": DEFAULT_CHECKS},
    "shaft": {"bucket": "area", "label": "Shaft", "tag": "SH", "mode": "void", "offset": 0, "z": 0, "h": 0, "z_ref": "floor",
              "plan": "outline", "layer": "A-FLOR-SHFT", "slot": "slabs", "ifc": "none", "quantity": "area",
              "checks": {**DEFAULT_CHECKS, "inside_room": False}},
    "ramp": {"bucket": "area", "label": "Ramp", "tag": "RA", "mode": "ramp", "offset": 0, "z": 0, "h": 0, "z_ref": "ground",
             "w": 1200, "d": 5400, "plan": "outline", "layer": "A-RAMP", "slot": "floors", "ifc": "IfcRamp",
             "quantity": "area", "checks": {**DEFAULT_CHECKS, "inside_building": False, "inside_room": False,
                                            "clear_of_furniture": False}},
    "lift": {"bucket": "area", "label": "Lift", "tag": "LF", "mode": "lift", "offset": 0, "z": 0, "h": 0, "z_ref": "floor",
             "w": 1500, "d": 1700, "wall_mm": 150, "overrun_mm": 1200, "plan": "outline", "layer": "A-LIFT",
             "slot": "walls", "ifc": "IfcTransportElement", "quantity": "count",
             "checks": {**DEFAULT_CHECKS, "inside_room": False}},
    "loft_slab": {"bucket": "area", "label": "Loft slab", "tag": "LS", "mode": "slab", "offset": 0, "z": 2100, "h": 75,
                  "z_ref": "floor", "plan": "dashed", "layer": "A-LOFT", "slot": "slabs", "ifc": "IfcSlab",
                  "quantity": "area", "checks": DEFAULT_CHECKS},
    "roof_slab": {"bucket": "area", "label": "Roof slab", "tag": "RS", "mode": "slab", "offset": 0, "z": 0, "h": 150,
                  "z_ref": "top", "plan": "dashed", "layer": "A-ROOF", "slot": "slabs", "ifc": "IfcSlab",
                  "quantity": "area", "checks": {**DEFAULT_CHECKS, "inside_room": False, "clear_of_stair": False}},
    # ---- line
    "beam": {"bucket": "line", "label": "Beam", "tag": "B", "w": 230, "h": 450, "z": 0, "z_ref": "soffit", "style": "solid",
             "plan": "dashed", "layer": "S-BEAM", "slot": "walls", "ifc": "IfcBeam", "quantity": "length",
             "checks": {**DEFAULT_CHECKS, "supported": True, "max_span_mm": 6000}},
    "parapet": {"bucket": "line", "label": "Parapet", "tag": "PA", "w": 115, "h": 1000, "z": 150, "z_ref": "top",
                "style": "solid", "plan": "outline", "layer": "A-ROOF-PRPT", "slot": "walls", "ifc": "IfcWall",
                "quantity": "length", "checks": {**DEFAULT_CHECKS, "clear_of_stair": False}},
    "railing": {"bucket": "line", "label": "Railing", "tag": "R", "w": 50, "h": 1000, "z": 0, "z_ref": "floor", "style": "rail",
                "plan": "outline", "layer": "A-RAIL", "slot": "rails", "ifc": "IfcRailing", "quantity": "length",
                "checks": {**DEFAULT_CHECKS, "clear_of_stair": False}},
    "compound_wall": {"bucket": "line", "label": "Compound wall", "tag": "CW", "w": 230, "h": 1500, "z": 0, "z_ref": "floor",
                      "style": "solid", "plan": "solid", "layer": "A-SITE-WALL", "slot": "walls", "ifc": "IfcWall",
                      "quantity": "length", "checks": {**DEFAULT_CHECKS, "inside_building": False, "clear_of_stair": False}},
    # ---- symbol (strokes and circles in fractions of the size, centred on the point; +v is north before turning)
    "north_arrow": {"bucket": "symbol", "label": "North arrow", "tag": "N", "size": 1500, "text": "N", "layer": "A-ANNO-SYMB",
                    "strokes": [[[-0.25, -0.4], [0, 0.4], [0.25, -0.4], [0, -0.2], [-0.25, -0.4]]], "circles": [[0, 0, 0.5]],
                    "plan": "outline", "ifc": "none", "quantity": "count", "slot": "walls", "checks": {**DEFAULT_CHECKS, "inside_building": False}},
    "light_point": {"bucket": "symbol", "label": "Light point", "tag": "LP", "size": 300, "text": "", "layer": "E-LITE",
                    "strokes": [[[-0.35, -0.35], [0.35, 0.35]], [[-0.35, 0.35], [0.35, -0.35]]], "circles": [[0, 0, 0.5]],
                    "plan": "outline", "ifc": "none", "quantity": "count", "slot": "walls", "checks": DEFAULT_CHECKS},
    "ceiling_fan": {"bucket": "symbol", "label": "Ceiling fan", "tag": "FN", "size": 1200, "text": "", "layer": "E-LITE",
                    "strokes": [[[0, 0.08], [0.12, 0.5], [-0.12, 0.5], [0, 0.08]], [[0.07, -0.04], [0.37, -0.35], [0.49, -0.15], [0.07, -0.04]],
                                [[-0.07, -0.04], [-0.37, -0.35], [-0.49, -0.15], [-0.07, -0.04]]], "circles": [[0, 0, 0.08]],
                    "plan": "outline", "ifc": "none", "quantity": "count", "slot": "walls", "checks": DEFAULT_CHECKS},
    "switch_board": {"bucket": "symbol", "label": "Switch board", "tag": "SW", "size": 300, "text": "S", "layer": "E-POWR",
                     "strokes": [[[-0.5, -0.3], [0.5, -0.3], [0.5, 0.3], [-0.5, 0.3], [-0.5, -0.3]]], "circles": [],
                     "plan": "outline", "ifc": "none", "quantity": "count", "slot": "walls", "checks": DEFAULT_CHECKS},
    "socket": {"bucket": "symbol", "label": "Power socket", "tag": "SO", "size": 250, "text": "", "layer": "E-POWR",
               "strokes": [[[-0.5, 0], [0.5, 0]], [[-0.15, 0], [-0.15, 0.3]], [[0.15, 0], [0.15, 0.3]]], "circles": [[0, 0, 0.5]],
               "plan": "outline", "ifc": "none", "quantity": "count", "slot": "walls", "checks": DEFAULT_CHECKS},
    "tap": {"bucket": "symbol", "label": "Tap", "tag": "T", "size": 250, "text": "", "layer": "P-FIXT",
            "strokes": [[[0, 0], [0, 0.5]]], "circles": [[0, 0, 0.25]],
            "plan": "outline", "ifc": "none", "quantity": "count", "slot": "fixtures", "checks": DEFAULT_CHECKS},
    "floor_trap": {"bucket": "symbol", "label": "Floor trap", "tag": "FT", "size": 200, "text": "", "layer": "P-DRAN",
                   "strokes": [[[-0.5, -0.5], [0.5, -0.5], [0.5, 0.5], [-0.5, 0.5], [-0.5, -0.5]], [[-0.3, -0.3], [0.3, 0.3]], [[-0.3, 0.3], [0.3, -0.3]]],
                   "circles": [], "plan": "outline", "ifc": "none", "quantity": "count", "slot": "fixtures", "checks": DEFAULT_CHECKS},
}


_BUILT_IN: dict[str, dict] = {}  # the built-in kinds, cleaned once


def kind_id(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name).lower()).strip("_")


def all_kinds(rules: dict | None = None) -> dict[str, dict]:
    """The built-in kinds and the user's own (the rules' element_kinds), each cleaned and marked custom or not."""
    if not _BUILT_IN:
        _BUILT_IN.update({k: {**check_kind(v), "custom": False} for k, v in KINDS.items()})
    out = {k: dict(v) for k, v in _BUILT_IN.items()}
    for k, v in ((rules or {}).get("element_kinds") or {}).items():
        if isinstance(v, dict) and k not in KINDS:
            try:
                out[k] = {**check_kind(v), "custom": True}
            except ValueError:
                continue  # a kind edited by hand into something broken: left out, and the elements say so
    return out


def kind_info(kind: str, rules: dict | None = None) -> dict:
    kinds = all_kinds(rules)
    if kind not in kinds:
        own = sorted(k for k, v in kinds.items() if v["custom"])
        raise ValueError(f"no element kind {kind!r}: built-in kinds are {sorted(KINDS)}"
                         + (f", the user's own are {own}" if own else "") + "; define_element_kind makes a new one")
    return kinds[kind]


def _num(entry: dict, key: str, lo: float, hi: float, what: str, default=None, none_ok: bool = False):
    v = entry.get(key, default)
    if v is None and none_ok:
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{what} is a number of mm") from None
    if not lo <= x <= hi:
        raise ValueError(f"{what} must be between {lo:g} and {hi:g} mm")
    return x


def _choice(entry: dict, key: str, options: tuple, default: str, what: str) -> str:
    v = entry.get(key) or default
    if v not in options:
        raise ValueError(f"{what} is one of {', '.join(options)}")
    return v


def _frac_pts(pts, what: str) -> list[list[float]]:
    if not isinstance(pts, list) or len(pts) < 2:
        raise ValueError(f"{what}: at least two points [[u, v], ...]")
    out = []
    for q in pts:
        try:
            u, v = float(q[0]), float(q[1])
        except (TypeError, ValueError, IndexError):
            raise ValueError(f"{what}: each point is [u, v]") from None
        if not (-0.5 <= u <= 0.5 and -0.5 <= v <= 0.5):
            raise ValueError(f"{what}: points are fractions of the symbol's size, -0.5 to 0.5 from its centre")
        out.append([u, v])
    return out


def check_kind(entry: dict) -> dict:
    """Validate an element kind; returns it cleaned, with every field its bucket uses filled in. Raises ValueError
    saying what is wrong, so Claude can correct it."""
    if not isinstance(entry, dict):
        raise ValueError("an element kind is a group of settings: bucket, label, tag, sizes ...")
    bucket = entry.get("bucket") or "point"
    if bucket not in BUCKETS:
        raise ValueError(f"bucket is one of {', '.join(BUCKETS)}")
    label = " ".join(str(entry.get("label") or "").split())
    if not label or len(label) > 60:
        raise ValueError("give the kind a label (up to 60 characters), such as 'Pier'")
    tag = str(entry.get("tag") or label[0]).upper()
    if not re.fullmatch(r"[A-Z]{1,4}", tag):
        raise ValueError("tag is 1 to 4 letters, the start of every element's id (C for C1, C2 ...)")
    if tag in RESERVED_TAGS:
        raise ValueError(f"tag {tag!r} is taken by doors, windows, furniture, stairs or sections; pick another")
    out = {"bucket": bucket, "label": label, "tag": tag,
           "plan": _choice(entry, "plan", PLAN_STYLES, "outline" if bucket in ("symbol", "area") else "solid", "plan (how it is drawn on plan)"),
           "layer": str(entry.get("layer") or {"point": "S-COLS", "wall": "A-ELEM", "area": "A-FLOR-LEVL", "line": "S-BEAM",
                                                 "symbol": "A-ANNO-SYMB"}[bucket]).strip(),
           "slot": _choice(entry, "slot", SLOTS, "walls", "slot (which material it takes in 3D)"),
           "ifc": _choice(entry, "ifc", IFC_CLASSES, "none" if bucket == "symbol" else "IfcBuildingElementProxy", "ifc (its IFC class)"),
           "quantity": _choice(entry, "quantity", QUANTITIES, {"point": "count", "wall": "length", "area": "area", "line": "length",
                                                               "symbol": "count"}[bucket], "quantity (how a schedule counts it)")}
    if not re.fullmatch(r"[A-Za-z0-9_\-$]{1,60}", out["layer"]):
        raise ValueError("layer is a CAD layer name: letters, digits, - and _ (such as S-COLS)")
    color = entry.get("color")
    if color is not None:
        if not (isinstance(color, list) and len(color) in (3, 4) and all(isinstance(c, (int, float)) and 0 <= c <= 255 for c in color)):
            raise ValueError("color is [r, g, b] (0-255), its plain 3D colour when no material is set")
        out["color"] = [int(c) for c in color]
    if entry.get("material"):
        out["material"] = str(entry["material"])  # its own, whatever the slot's finish is
    z_refs = Z_REFS[bucket]
    if bucket == "point":
        out["shape"] = _choice(entry, "shape", SHAPES, "rect", "shape")
        out["w"] = _num(entry, "w", 50, 3000, "w (the width along x, or the diameter of a round one)")
        out["d"] = out["w"] if out["shape"] == "round" else _num(entry, "d", 50, 3000, "d (the depth along y)", default=out["w"])
        out["h"] = _num(entry, "h", 50, 30000, "h (its height; null = up to the floor above)", none_ok=True)
        out["z"] = _num(entry, "z", 0, 30000, "z (how far above the floor it starts)", default=0)
        out["joins_walls"] = bool(entry.get("joins_walls", True))
    elif bucket == "wall":
        out["face"] = _choice(entry, "face", WALL_FACES, "outside", "face (which side of the wall it is on)")
        out["d"] = _num(entry, "d", 10, 3000, "d (how far it sticks out from the wall face)")
        out["h"] = _num(entry, "h", 10, 6000, "h (its thickness, top to bottom)")
        out["z_ref"] = _choice(entry, "z_ref", z_refs, "floor", "z_ref (what z is measured from)")
        out["z"] = _num(entry, "z", -6000, 30000, "z (its underside above z_ref)", default=0)
        out["overhang"] = _num(entry, "overhang", 0, 3000, "overhang (how far past each side of an opening it runs)", default=0)
    elif bucket == "area":
        out["mode"] = _choice(entry, "mode", AREA_MODES, "level", "mode")
        out["offset"] = _num(entry, "offset", -3000, 3000, "offset (how far the floor drops, negative, or rises)", default=0)
        if out["mode"] == "level" and not out["offset"]:
            raise ValueError("a 'level' area needs an offset: -300 for a sunken toilet, 450 for a raised platform")
        out["z_ref"] = _choice(entry, "z_ref", z_refs, "floor", "z_ref (what z is measured from)")
        out["z"] = _num(entry, "z", -3000, 30000, "z (the slab's underside above z_ref)", default=0)
        out["h"] = _num(entry, "h", 0, 3000, "h (the slab's thickness)", default=150 if out["mode"] == "slab" else 0)
        if out["mode"] == "slab" and out["h"] < 10:
            raise ValueError("a 'slab' area needs h, its thickness (10 mm or more)")
        for key in ("w", "d"):  # a usual size: then it can be placed by its centre
            if entry.get(key) is not None:
                out[key] = _num(entry, key, 100, 100000, f"{key} (its usual size)")
        if out["mode"] == "lift":
            out["wall_mm"] = _num(entry, "wall_mm", 0, 1000, "wall_mm (the shaft's walls)", default=150)
            out["overrun_mm"] = _num(entry, "overrun_mm", 0, 6000, "overrun_mm (the shaft above the top floor)", default=1200)
    elif bucket == "line":
        out["w"] = _num(entry, "w", 10, 3000, "w (its width)")
        out["h"] = _num(entry, "h", 10, 30000, "h (its height or depth)")
        out["z_ref"] = _choice(entry, "z_ref", z_refs, "floor", "z_ref (what z is measured from)")
        out["z"] = _num(entry, "z", -6000, 30000, "z (its base above z_ref)", default=0)
        out["style"] = _choice(entry, "style", LINE_STYLES, "solid", "style (solid, or rail: posts and a top rail)")
    else:  # symbol
        out["size"] = _num(entry, "size", 50, 10000, "size (how big it is drawn)")
        strokes = entry.get("strokes") or []
        circles = entry.get("circles") or []
        if not isinstance(strokes, list) or len(strokes) > 60 or not isinstance(circles, list) or len(circles) > 20:
            raise ValueError("strokes is a list of up to 60 polylines [[u, v], ...]; circles up to 20 [u, v, r]")
        out["strokes"] = [_frac_pts(s, f"stroke {i + 1}") for i, s in enumerate(strokes)]
        out["circles"] = []
        for i, c in enumerate(circles):
            try:
                u, v, r = (float(c[0]), float(c[1]), float(c[2]))
            except (TypeError, ValueError, IndexError):
                raise ValueError(f"circle {i + 1} is [u, v, r] in fractions of the size") from None
            if not (-0.5 <= u <= 0.5 and -0.5 <= v <= 0.5 and 0 < r <= 0.5):
                raise ValueError(f"circle {i + 1}: centre -0.5..0.5 and radius up to 0.5 of the size")
            out["circles"].append([u, v, r])
        if not out["strokes"] and not out["circles"]:
            raise ValueError("a symbol needs strokes or circles to draw")
        text = str(entry.get("text") or "")
        if len(text) > 12:
            raise ValueError("a symbol's text is up to 12 characters")
        out["text"] = text
    checks = entry.get("checks") or {}
    if not isinstance(checks, dict):
        raise ValueError(f"checks is a group of settings; the menu is: {CHECKS}")
    unknown = set(checks) - set(CHECKS)
    if unknown:
        raise ValueError(f"no check {sorted(unknown)[0]!r}; the menu is: {CHECKS}")
    out["checks"] = dict(DEFAULT_CHECKS)
    for k, v in checks.items():
        if k in ("max_spacing_mm", "max_span_mm"):
            out["checks"][k] = None if v in (None, 0) else _num(checks, k, 500, 60000, f"checks.{k}")
        elif not isinstance(v, bool):
            raise ValueError(f"checks.{k} is true or false")
        else:
            out["checks"][k] = v
    return out
