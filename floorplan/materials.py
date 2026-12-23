"""Materials and finishes for the 3D model: what walls, floors, doors, glass, stairs and rails look like.

A material is drawn by code from a pattern and a few colours (wood, planks, tiles, bricks, marble, speckle,
brushed metal, noise, solid), drawn from shapes (a `drawing`: one repeat of the texture as rectangles, circles,
polygons and lines, which is how Claude designs a texture of its own, such as herringbone or hexagon tiles), or an
image file (an uploaded photo of a texture). All live in the rules' `materials` section; `finishes` says which material each part of the building uses. The textures
repeat every `size_mm`, so a 600 mm tile looks 600 mm wide in 3D whatever the room size.

Patterns are deterministic and tile seamlessly, so the same rules always give the same look.
"""

from __future__ import annotations

import base64
import functools
import hashlib
import io
import re
from pathlib import Path

import numpy as np
from PIL import Image

from .paths import studio_dir

PATTERNS = ("solid", "noise", "wood", "planks", "tiles", "bricks", "marble", "speckle", "brushed", "roof_tiles")
SLOTS = {
    "walls": "Walls (both faces)",
    "floors": "Floors",
    "doors": "Door leaves",
    "glass": "Window glass",
    "stairs": "Stairs",
    "rails": "Railings and handrails",
    "slabs": "Floor slab edges",
    "roofs": "Pitched roof",
    "furniture": "Furniture (wood, tables, cabinets)",
    "upholstery": "Sofas and mattresses",
    "fixtures": "Fixtures (WC, basin, bath, appliances)",
}
PX = 512  # texture size in pixels


# ---- colours -----------------------------------------------------------------------------------
def to_rgb(c) -> tuple[int, int, int]:
    """'#aabbcc', 'aabbcc', [r, g, b] or [r, g, b, a] -> (r, g, b)."""
    if isinstance(c, str):
        h = c.strip().lstrip("#")
        if not re.fullmatch(r"[0-9a-fA-F]{6}", h):
            raise ValueError(f"colour {c!r}: use '#rrggbb'")
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]
    v = [int(x) for x in c][:3]
    if len(v) != 3 or not all(0 <= x <= 255 for x in v):
        raise ValueError(f"colour {c!r}: use '#rrggbb' or [r, g, b] with 0..255")
    return tuple(v)  # type: ignore[return-value]


def to_hex(c) -> str:
    return "#%02x%02x%02x" % to_rgb(c)


# ---- seamless pattern generators (float images 0..1, shape (PX, PX)) ---------------------------
def _rng(seed: str) -> np.random.Generator:
    return np.random.default_rng(int(hashlib.sha1(seed.encode()).hexdigest()[:12], 16))


def _smooth(grid: np.ndarray, size: int) -> np.ndarray:
    """Upsample a small random grid to size x size, wrapping at the edges so the result tiles."""
    gy, gx = grid.shape
    big = np.tile(grid, (3, 3)).astype(np.float32)
    im = Image.fromarray(big, mode="F").resize((gx * 3 * size // gx, gy * 3 * size // gy), Image.BICUBIC)
    a = np.asarray(im)
    return a[size:2 * size, size:2 * size]


def fbm(seed: str, size: int = PX, base: int = 4, octaves: int = 5, aspect: tuple[int, int] = (1, 1)) -> np.ndarray:
    """Fractal noise in 0..1. aspect=(ky, kx) stretches it (e.g. wood grain runs along x)."""
    rng, out, amp, tot = _rng(seed), np.zeros((size, size), np.float32), 1.0, 0.0
    for o in range(octaves):
        f = base * 2 ** o
        out += amp * _smooth(rng.random((max(1, f * aspect[0]), max(1, f * aspect[1]))), size)
        tot += amp
        amp *= 0.5
    out /= tot
    return (out - out.min()) / max(1e-6, out.max() - out.min())


def _mix(a: tuple, b: tuple, t: np.ndarray) -> np.ndarray:
    a, b = np.array(a, np.float32), np.array(b, np.float32)
    return a + (b - a) * np.clip(t, 0, 1)[..., None]


def _pattern(pattern: str, colors: list, seed: str) -> np.ndarray:
    """RGB float image (PX, PX, 3), 0..255."""
    c = [to_rgb(x) for x in colors] or [(200, 200, 200)]
    c1 = c[0]
    c2 = c[1] if len(c) > 1 else tuple(int(v * 0.85) for v in c1)
    y, x = np.mgrid[0:PX, 0:PX].astype(np.float32) / PX
    if pattern == "solid":
        return np.broadcast_to(np.array(c1, np.float32), (PX, PX, 3)).copy()
    if pattern == "noise":  # plaster, concrete, paint
        return _mix(c1, c2, fbm(seed, base=4) * 0.8 + fbm(seed + "f", base=32, octaves=3) * 0.2)
    if pattern == "brushed":  # metal: fine streaks along x
        return _mix(c1, c2, fbm(seed, base=2, octaves=6, aspect=(16, 1)))
    if pattern == "wood":  # one board of grain, running along x
        warp = fbm(seed + "w", base=1, octaves=3, aspect=(4, 1))  # slow wander across the board
        rings = 0.5 + 0.5 * np.sin((y * 14 + warp * 1.2) * 2 * np.pi)
        fine = fbm(seed + "g", base=2, octaves=6, aspect=(32, 1))  # long thin streaks along x
        return _mix(c1, c2, rings ** 2.2 * 0.45 + fine * 0.55)
    if pattern == "planks":  # 4 rows of boards, staggered ends, each board its own tone
        rows, rng = 4, _rng(seed + "p")
        row = np.minimum((y * rows).astype(int), rows - 1)
        offs = rng.random(rows)
        u = (x + offs[row]) % 1.0
        board = row * 2 + (u >= 0.5)
        tone = rng.uniform(-0.18, 0.18, rows * 2)[board]
        grain = fbm(seed, base=2, octaves=6, aspect=(32, 1))
        img = _mix(c1, c2, (grain - 0.5) * 1.4 + 0.5 + tone)
        joint = (np.abs((y * rows) % 1.0) < 0.012) | (np.abs((u % 0.5)) < 0.004)
        img[joint] *= 0.55
        return img
    if pattern == "tiles":  # 2 x 2 tiles with grout (colour 2)
        n, g = 2, 0.008
        fx, fy = (x * n) % 1.0, (y * n) % 1.0
        grout = (fx < g) | (fx > 1 - g) | (fy < g) | (fy > 1 - g)
        cell = (y * n).astype(int) * n + (x * n).astype(int)
        tone = _rng(seed + "t").uniform(-0.05, 0.05, n * n)[cell]
        img = _mix(c1, tuple(v * 0.9 for v in c1), fbm(seed, base=8, octaves=4) * 0.5 + 0.25 + tone * 4)
        img[grout] = np.array(c2, np.float32)
        return img
    if pattern == "roof_tiles":  # staggered courses, each tile lit along its length and shadowed where the next laps it
        rows, cols = 8, 5
        row = (y * rows).astype(int)
        u = (x * cols + 0.5 * (row % 2)) % cols
        fy = (y * rows) % 1.0
        tile = row * cols + u.astype(int)
        rng = _rng(seed + "t")
        tone = rng.uniform(-0.14, 0.14, rows * cols)[tile % (rows * cols)]
        lap = np.clip(fy / 0.18, 0, 1) ** 0.6  # the shadow under the course above
        joint = np.minimum(u % 1.0, 1 - (u % 1.0)) < 0.018
        t = np.clip(fbm(seed, base=10, octaves=4) * 0.35 + 0.35 + tone + 0.25 * fy, 0, 1)
        img = _mix(c2, c1, t)
        img = img * (0.55 + 0.45 * lap)[..., None]
        img[joint] *= 0.6
        return img
    if pattern == "bricks":  # stretcher bond: 4 bricks a row, 11 courses
        rows, cols, m = 11, 4, 0.012
        row = (y * rows).astype(int)
        u = (x * cols + 0.5 * (row % 2)) % cols
        fy = (y * rows) % 1.0
        mortar = (fy < m * rows) | ((u % 1.0) < m * cols)
        brick = row * cols + u.astype(int)
        rng = _rng(seed + "b")
        tone = rng.uniform(-0.12, 0.12, rows * cols)[brick % (rows * cols)]
        img = _mix(c1, tuple(v * 0.7 for v in c1), fbm(seed, base=8, octaves=5) * 0.6 + 0.2 + tone)
        img[mortar] = _mix(c2, tuple(v * 0.9 for v in c2), fbm(seed + "m", base=16, octaves=3))[mortar]
        return img
    if pattern == "marble":
        turb = fbm(seed, base=2, octaves=6)
        veins = np.abs(np.sin((x * 2 + y * 3 + turb * 2.2) * np.pi)) ** 0.12  # thin dark lines where sin ~ 0
        cloud = fbm(seed + "s", base=4, octaves=4)
        return _mix(c2, c1, veins * 0.8 + cloud * 0.2)
    if pattern == "speckle":  # granite, terrazzo, kota stone
        img = _mix(c1, tuple(v * 0.92 for v in c1), fbm(seed, base=8, octaves=4))
        rng = _rng(seed + "d")
        dots = rng.random((PX, PX)) > 0.93
        img[dots] = _mix(c2, c1, rng.random(int(dots.sum())) * 0.4)
        for extra in c[2:]:
            more = rng.random((PX, PX)) > 0.97
            img[more] = np.array(to_rgb(extra), np.float32)
        return img
    raise ValueError(f"pattern must be one of {', '.join(PATTERNS)}")


@functools.lru_cache(maxsize=64)
def _pattern_jpeg(pattern: str, colors: tuple, seed: str) -> bytes:
    img = Image.fromarray(np.clip(_pattern(pattern, list(colors), seed), 0, 255).astype(np.uint8), "RGB")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return buf.getvalue()


# ---- textures drawn from shapes ----------------------------------------------------------------------
SHAPES = ("rect", "circle", "ellipse", "polygon", "line")
MAX_SHAPES = 600


def _xy(v, what: str) -> tuple[float, float]:
    try:
        x, y = (float(a) for a in v)
    except (TypeError, ValueError):
        raise ValueError(f"{what}: give a point as [x, y]") from None
    return x, y


def check_drawing(d) -> dict:
    """Validate a drawing and return it in a clean form. A drawing is one repeat of the texture on a square from
    0 to 1 (x to the right, y down): {"background": "#rrggbb", "shapes": [...], "noise": 0..0.5}. Each shape has a
    type and its colours: rect {x, y, w, h}, circle {cx, cy, r}, ellipse {cx, cy, rx, ry}, polygon {points: [[x, y],
    ...]}, line {points: [[x, y], ...]}, with fill, stroke ('#rrggbb') and width (stroke width, a fraction of the
    square). Shapes may cross the edges: what goes off one side comes back on the other, so the texture tiles."""
    if not isinstance(d, dict):
        raise ValueError("a drawing is {background, shapes: [...]}")
    unknown = set(d) - {"background", "shapes", "noise"}
    if unknown:
        raise ValueError(f"a drawing has background, shapes and noise; not {', '.join(sorted(unknown))}")
    shapes = d.get("shapes") or []
    if not isinstance(shapes, list):
        raise ValueError("shapes is a list")
    if len(shapes) > MAX_SHAPES:
        raise ValueError(f"at most {MAX_SHAPES} shapes in a drawing")
    noise = float(d.get("noise", 0.08))
    if not 0 <= noise <= 0.5:
        raise ValueError("noise (a little variation over the flat colours) is between 0 and 0.5")
    out = {"background": to_hex(d.get("background") or "#cccccc"), "shapes": [], "noise": noise}
    for i, sh in enumerate(shapes):
        what = f"shape {i + 1}"
        if not isinstance(sh, dict) or sh.get("type") not in SHAPES:
            raise ValueError(f"{what}: type is one of {', '.join(SHAPES)}")
        t, c = sh["type"], {"type": sh["type"]}
        for k in ("fill", "stroke"):
            if sh.get(k):
                c[k] = to_hex(sh[k])
        if "width" in sh:
            c["width"] = float(sh["width"])
            if not 0 < c["width"] <= 0.5:
                raise ValueError(f"{what}: width is a fraction of the square, above 0 and at most 0.5")
        keys = {"rect": ("x", "y", "w", "h"), "circle": ("cx", "cy", "r"), "ellipse": ("cx", "cy", "rx", "ry")}.get(t)
        if keys:
            try:
                c.update({k: float(sh[k]) for k in keys})
            except (KeyError, TypeError, ValueError):
                raise ValueError(f"{what}: a {t} needs {', '.join(keys)} (numbers, 0..1 is the square)") from None
        else:
            pts = sh.get("points")
            if not isinstance(pts, list) or len(pts) < (3 if t == "polygon" else 2):
                raise ValueError(f"{what}: a {t} needs points [[x, y], ...]")
            c["points"] = [list(_xy(q, what)) for q in pts]
        if t == "line" and "stroke" not in c:
            c["stroke"] = c.pop("fill", None) or "#000000"
        if t != "line" and "fill" not in c and "stroke" not in c:
            raise ValueError(f"{what}: give it a fill or a stroke colour")
        out["shapes"].append(c)
    return out


def draw_texture(drawing: dict, px: int = PX) -> bytes:
    """Draw a (checked) drawing as a seamless PNG, px square."""
    from PIL import ImageDraw

    d = check_drawing(drawing)
    ss = px * 2  # drawn at twice the size, then scaled down: smooth edges
    im = Image.new("RGB", (ss, ss), to_rgb(d["background"]))
    g = ImageDraw.Draw(im)
    for sh in d["shapes"]:
        fill, stroke = sh.get("fill"), sh.get("stroke")
        w = max(1, round(sh.get("width", 0.004) * ss)) if stroke else 0
        for ox in (-1, 0, 1):  # every shape is drawn in the 8 squares around too, so edges wrap
            for oy in (-1, 0, 1):
                f = lambda x, y: ((x + ox) * ss, (y + oy) * ss)  # noqa: E731
                t = sh["type"]
                if t == "rect":
                    box = [*f(sh["x"], sh["y"]), *f(sh["x"] + sh["w"], sh["y"] + sh["h"])]
                    g.rectangle([min(box[0], box[2]), min(box[1], box[3]), max(box[0], box[2]), max(box[1], box[3])],
                                fill=fill, outline=stroke, width=w)
                elif t in ("circle", "ellipse"):
                    rx, ry = (sh["r"], sh["r"]) if t == "circle" else (sh["rx"], sh["ry"])
                    g.ellipse([*f(sh["cx"] - abs(rx), sh["cy"] - abs(ry)), *f(sh["cx"] + abs(rx), sh["cy"] + abs(ry))],
                              fill=fill, outline=stroke, width=w)
                elif t == "polygon":
                    g.polygon([f(*q) for q in sh["points"]], fill=fill, outline=stroke, width=w)
                else:
                    g.line([f(*q) for q in sh["points"]], fill=stroke, width=w, joint="curve")
    im = im.resize((px, px), Image.LANCZOS)
    if d["noise"]:
        a = np.asarray(im, np.float32)
        n = (fbm("drawing", size=px, base=8, octaves=4) - 0.5) * 2 * d["noise"]
        im = Image.fromarray(np.clip(a * (1 + n[..., None]), 0, 255).astype(np.uint8), "RGB")
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


# ---- the library ------------------------------------------------------------------------------
def texture_dirs() -> list[Path]:
    return [studio_dir() / "textures", Path(__file__).parent / "textures"]


def texture_file(name: str) -> Path:
    p = Path(name)
    if p.is_absolute():
        if p.exists():
            return p
        raise FileNotFoundError(f"texture {name} not found")
    for d in texture_dirs():
        if (d / name).exists():
            return d / name
    raise FileNotFoundError(f"texture {name} not found in {', '.join(str(d) for d in texture_dirs())}")


def library(rules: dict) -> dict[str, dict]:
    return rules.get("materials") or {}


def material(rules: dict, mid: str) -> dict:
    lib = library(rules)
    if mid not in lib:
        raise KeyError(f"no material {mid!r}; there are: {', '.join(sorted(lib))}")
    return lib[mid]


def image_bytes(rules: dict, mid: str) -> tuple[bytes, str] | None:
    """The texture image of a material as (bytes, mime), or None for a plain colour."""
    m = material(rules, mid)
    if m.get("texture"):
        p = texture_file(m["texture"])
        return p.read_bytes(), "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
    pat = m.get("pattern") or "solid"
    if pat == "solid":
        return None
    return _pattern_jpeg(pat, tuple(to_hex(c) for c in m.get("colors") or [m.get("color", "#cccccc")]), mid), "image/jpeg"


def swatch(rules: dict, mid: str, tile_px: int = 256) -> Path:
    """A picture of a material as Claude and the person see it: 2 x 2 repeats (so the seams show) of its texture,
    or its plain colour. Saved in the Studio's cache; returns the file."""
    b = image_bytes(rules, mid)
    im = (Image.open(io.BytesIO(b[0])).convert("RGB") if b else Image.new("RGB", (8, 8), base_color(rules, mid)))
    im = im.resize((tile_px, tile_px), Image.LANCZOS)
    out = Image.new("RGB", (tile_px * 2, tile_px * 2))
    for x in (0, tile_px):
        for y in (0, tile_px):
            out.paste(im, (x, y))
    f = studio_dir() / "cache" / f"swatch-{mid}.png"
    f.parent.mkdir(parents=True, exist_ok=True)
    out.save(f)
    return f


def data_url(rules: dict, mid: str) -> str | None:
    b = image_bytes(rules, mid)
    return f"data:{b[1]};base64,{base64.b64encode(b[0]).decode()}" if b else None


@functools.lru_cache(maxsize=256)
def _mean(data: bytes) -> tuple[int, int, int]:
    im = Image.open(io.BytesIO(data)).convert("RGB").resize((32, 32))
    return tuple(int(v) for v in np.asarray(im, np.float32).reshape(-1, 3).mean(axis=0))  # type: ignore[return-value]


def base_color(rules: dict, mid: str) -> tuple[int, int, int]:
    """The colour a material reads as from a distance: the texture's average, or its colour."""
    m = material(rules, mid)
    b = image_bytes(rules, mid)
    if b:
        return _mean(b[0])
    return to_rgb(m.get("color") or (m.get("colors") or ["#cccccc"])[0])


def rgba(rules: dict, mid: str) -> tuple[int, int, int, int]:
    m = material(rules, mid)
    return (*base_color(rules, mid), int(round(255 * float(m.get("opacity", 1.0)))))


def finish(rules: dict, slot: str, room_type: str | None = None) -> str | None:
    """Which material a part uses, or None to fall back to the plain colours in model3d.colors
    (for floors: the room type's fill colour, as in the 2D plan)."""
    f = (rules.get("finishes") or {}).get(slot)
    if isinstance(f, dict):
        f = f.get(room_type) if room_type in f and f.get(room_type) else f.get("default")
    if f and f not in library(rules):
        return None  # a finish naming a material that is gone: fall back rather than fail a whole export
    return f or None


def own(rules: dict, *ids) -> str | None:
    """The first of these material ids that is in the library: a piece's own, else its kind's. One that has been
    deleted is passed over, so the part goes back to its slot's finish."""
    lib = library(rules)
    return next((m for m in ids if m and m in lib), None)


def check_id(rules: dict, mid: str | None) -> str | None:
    """A material id as given to a tool: '' or None is no material of its own; an unknown one is refused."""
    if not mid:
        return None
    if mid not in library(rules):
        raise ValueError(f"no material {mid!r}: list_materials shows them, add_material makes one")
    return mid


def describe(rules: dict) -> dict:
    """Everything a UI or Claude needs: the library and what each part uses."""
    from .rules import defaults

    lib, builtin = library(rules), set(defaults().get("materials") or {})
    out = {}
    for mid, m in lib.items():
        out[mid] = {"name": m.get("name", mid), "kind": m.get("kind", "any"),
                    "source": (f"drawing ({len((m['drawing'] or {}).get('shapes') or [])} shapes)" if m.get("drawing")
                               else "image " + m["texture"] if m.get("texture") else f"pattern {m.get('pattern') or 'solid'}"),
                    "color": to_hex(base_color(rules, mid)), "size_mm": m.get("size_mm", 1000),
                    "roughness": m.get("roughness", 0.8), "metalness": m.get("metalness", 0.0),
                    "opacity": m.get("opacity", 1.0), "builtin": mid in builtin}
    return {"materials": out, "finishes": rules.get("finishes") or {}, "slots": SLOTS, "patterns": list(PATTERNS)}


# ---- making new ones --------------------------------------------------------------------------
def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "material"


def import_image(src: bytes | str | Path, mid: str) -> str:
    """Copy an image into the studio's texture folder (at most 1024 px, JPEG or PNG). Returns the file name."""
    data = Path(src).read_bytes() if isinstance(src, (str, Path)) else src
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except Exception as e:  # noqa: BLE001 - PIL raises many types for a bad file
        raise ValueError("that file is not an image this program can read; use a JPG or PNG") from e
    im.thumbnail((1024, 1024))
    keep_alpha = im.mode in ("RGBA", "LA") or "transparency" in im.info
    out_dir = studio_dir() / "textures"
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"{mid}.png" if keep_alpha else f"{mid}.jpg"
    if keep_alpha:
        im.convert("RGBA").save(out_dir / name)
    else:
        im.convert("RGB").save(out_dir / name, quality=90)
    return name


KINDS = ("any", "walls", "floors", "doors", "glass", "stairs", "rails", "roofs")


def _check_numbers(size_mm=None, roughness=None, metalness=None, opacity=None, kind=None) -> None:
    if size_mm is not None and not 10 <= float(size_mm) <= 20000:
        raise ValueError("size_mm (how wide one repeat of the texture is) must be between 10 and 20000")
    for k, v in (("roughness", roughness), ("metalness", metalness), ("opacity", opacity)):
        if v is not None and not 0 <= float(v) <= 1:
            raise ValueError(f"{k} must be between 0 and 1")
    if opacity is not None and float(opacity) < 0.05:
        raise ValueError("opacity below 0.05 makes the part invisible")
    if kind is not None and kind not in KINDS:
        raise ValueError(f"kind is one of {', '.join(KINDS)}")


def _source(mid: str, pattern=None, colors=None, image=None, drawing=None) -> dict:
    """The part of an entry that says how the texture is made (exactly one of pattern, image, drawing)."""
    if sum(x is not None for x in (pattern, image, drawing)) != 1:
        raise ValueError("give one of: a pattern (with colours), a drawing, or an image")
    if image is not None:
        return {"texture": import_image(image, mid)}
    if drawing is not None:
        d = check_drawing(drawing)
        out_dir = studio_dir() / "textures"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / f"{mid}.png").write_bytes(draw_texture(d))
        return {"texture": f"{mid}.png", "drawing": d}
    if pattern not in PATTERNS:
        raise ValueError(f"pattern must be one of {', '.join(PATTERNS)}")
    cols = [to_hex(c) for c in (colors or [])]
    if not cols:
        raise ValueError("a pattern needs colours, e.g. ['#b8895a', '#d4ad7d']")
    return {"pattern": pattern, "colors": cols}


def new_material(name: str, *, pattern: str | None = None, colors: list | None = None, image: bytes | str | Path | None = None,
                 drawing: dict | None = None, size_mm: float = 1000, roughness: float = 0.8, metalness: float = 0.0,
                 opacity: float = 1.0, kind: str = "any", existing: dict | None = None) -> tuple[str, dict]:
    """Validate and build a material entry (and copy or draw its image). Returns (id, entry)."""
    if not name.strip():
        raise ValueError("give the material a name")
    if sum(x is not None for x in (pattern, image, drawing)) != 1:
        raise ValueError("give one of: a pattern (with colours), a drawing, or an image")
    _check_numbers(size_mm, roughness, metalness, opacity, kind)
    mid, base, n = slug(name), slug(name), 2
    while existing and mid in existing:
        mid, n = f"{base}_{n}", n + 1
    entry: dict = {"name": name.strip(), "kind": kind, "size_mm": float(size_mm), "roughness": float(roughness),
                   "metalness": float(metalness), "opacity": float(opacity)}
    entry.update(_source(mid, pattern, colors, image, drawing))
    return mid, entry


def changed_material(old: dict, mid: str, *, name=None, pattern=None, colors=None, image=None, drawing=None,
                     size_mm=None, roughness=None, metalness=None, opacity=None, kind=None) -> dict:
    """A material with some things changed (None = keep). Colours alone recolour its pattern; a new pattern,
    drawing or image replaces how the texture is made. The returned entry names every key, with None for the
    ones that no longer apply, so it replaces a built-in material's values too."""
    _check_numbers(size_mm, roughness, metalness, opacity, kind)
    if name is not None and not str(name).strip():
        raise ValueError("give the material a name")
    new = {**old}
    for k, v in (("name", name and str(name).strip()), ("size_mm", size_mm), ("roughness", roughness),
                 ("metalness", metalness), ("opacity", opacity), ("kind", kind)):
        if v is not None:
            new[k] = float(v) if k in ("size_mm", "roughness", "metalness", "opacity") else v
    if colors is not None and pattern is None and image is None and drawing is None:
        if not old.get("pattern") or old.get("texture"):
            raise ValueError("only a pattern material can be recoloured; give a new pattern, drawing or image instead")
        pattern = old["pattern"]
    if pattern is not None or image is not None or drawing is not None:
        for k in ("texture", "pattern", "colors", "drawing", "color"):
            new[k] = None
        new.update(_source(mid, pattern, colors if colors is not None else old.get("colors"), image, drawing))
    return new


# ---- UV mapping ------------------------------------------------------------------------------
def box_uv(triangles: np.ndarray, size: float) -> np.ndarray:
    """Per-corner UVs for (n, 3, 3) triangles by box projection: each face takes the two axes it is
    most nearly flat in, so walls, floors and step faces all show the texture at its true size."""
    t = np.asarray(triangles, float)
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    ax = np.abs(n).argmax(axis=1)
    p = t.reshape(-1, 3)
    a = np.repeat(ax, 3)
    u = np.where(a == 0, p[:, 1], p[:, 0])
    v = np.where(a == 2, p[:, 1], p[:, 2])
    return np.column_stack([u, v]) / float(size)
