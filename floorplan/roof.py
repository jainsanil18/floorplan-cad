"""Pitched roofs over the top storey: gable, hip and shed, at any pitch, with an overhang, on any footprint.

The roof is worked out exactly, as flat sloping faces (no sampling):
- The wall plate is the outside face of the top storey's walls, at the top of its walls; the eaves are the
  overhang further out, and lower by overhang x tan(pitch).
- A convex footprint (a rectangle, a hexagon, a bay) is one block. An L, T or U footprint of square corners is
  split into its largest rectangles, which overlap; each block gets its own roof, and the roof is the highest of
  them at each point, so two wings meet in valleys as real intersecting roofs do. Any other footprint: the
  roof of its convex hull, cut off at the footprint with upright gable faces.
- In a block every eave edge carries a plane rising inward at the pitch, and each point of the block takes the
  lowest plane over it (a hip roof). A gable roof has eaves only along its ridge (the block's long way, or
  ridge=EW / NS); its other edges are gable ends, with a triangle of wall under them. A shed roof has one eave,
  on the side it falls to.
- Each face is the part of its block where its plane is the lowest, less wherever another block's roof is
  higher: convex half-plane cuts, so faces are exact polygons. Ridges, hips and valleys are where faces meet.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import trimesh
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from .model import Plan, elevation, level_text, storey_count, wall_height

KINDS = ("flat", "gable", "hip", "shed")
SIDES = {"N": (0, 1), "S": (0, -1), "E": (1, 0), "W": (-1, 0)}
EPS = 1e-6


@dataclass
class Face:
    poly: Polygon
    plane: tuple[float, float, float]  # z = a x + b y + c, the roof's underside
    block: int

    def z(self, x: float, y: float) -> float:
        a, b, c = self.plane
        return a * x + b * y + c


@dataclass
class RoofGeom:
    kind: str
    pitch: float  # degrees
    overhang: float
    thickness: float  # measured square to the slope
    storey: int
    plate_z: float  # top of the top storey's walls
    eave_z: float
    ridge_z: float
    plate: Polygon  # the walls' outside face
    eaves: Polygon  # the plate plus the overhang
    faces: list[Face]
    gables: list[tuple[tuple, tuple, list[tuple[float, float]], float]] = field(default_factory=list)  # (p, q, [(s, z)...] top profile, wall thickness)
    lines: list[tuple[str, tuple, tuple]] = field(default_factory=list)  # ("ridge" | "hip" | "valley", p, q)

    @property
    def top_z(self) -> float:
        """The top of the roof covering at the ridge."""
        slope = math.tan(math.radians(self.pitch))
        return self.ridge_z + self.thickness * math.sqrt(1 + slope * slope)

    def height(self, x: float, y: float) -> float | None:
        """The roof's underside over a point, or None outside the eaves."""
        p = Point(x, y)
        for f in self.faces:
            if f.poly.buffer(1).contains(p):
                return f.z(x, y)
        return None


def roof_settings(plan: Plan, rules: dict) -> dict | None:
    r = plan.roof
    if not r or r.get("kind", "flat") == "flat":
        return None
    d = rules.get("roof", {})
    return {
        "kind": r["kind"],
        "pitch": float(r.get("pitch_deg") or d.get("pitch_deg", 30)),
        "overhang": float(r["overhang_mm"]) if r.get("overhang_mm") is not None else float(d.get("overhang_mm", 450)),
        "thickness": float(r.get("thickness_mm") or d.get("thickness_mm", 150)),
        "ridge": (r.get("ridge") or "auto").upper(),
        "falls": (r.get("falls") or "S").upper(),
    }


def top_storey(plan: Plan) -> int:
    return max((r.storey for r in plan.rooms), default=0)


def _halfplane(a: float, b: float, c: float, bound: Polygon) -> Polygon:
    """{p: a x + b y <= c} within bound (a big box)."""
    n = math.hypot(a, b)
    if n < 1e-12:
        return bound if c >= -EPS else Polygon()
    x0, y0, x1, y1 = bound.bounds
    R = 4 * max(x1 - x0, y1 - y0) + 1e5
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    ux, uy = a / n, b / n  # outward normal of the kept side
    d = (c - (a * cx + b * cy)) / n  # signed distance from the centre to the line, along u
    px, py = cx + ux * d, cy + uy * d  # a point on the line
    tx, ty = -uy, ux
    pts = [(px + tx * R, py + ty * R), (px - tx * R, py - ty * R),
           (px - tx * R - ux * R, py - ty * R - uy * R), (px + tx * R - ux * R, py + ty * R - uy * R)]
    return Polygon(pts).intersection(bound)


def _edges(poly: Polygon) -> list[tuple[tuple, tuple]]:
    """A convex polygon's edges anticlockwise, collinear runs merged."""
    p = poly.simplify(0.5)
    if not p.exterior.is_ccw:
        p = Polygon(list(p.exterior.coords)[::-1])
    cs = list(p.exterior.coords)[:-1]
    return [(cs[i], cs[(i + 1) % len(cs)]) for i in range(len(cs))]


def _plane(p, q, z0: float, slope: float) -> tuple[float, float, float]:
    """The plane through the line p -> q at height z0, rising at `slope` to its left (inward, anticlockwise)."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    L = math.hypot(dx, dy)
    nx, ny = -dy / L, dx / L
    # z = z0 + slope * ((x - p) . n)
    return (slope * nx, slope * ny, z0 - slope * (p[0] * nx + p[1] * ny))


def _max_rectangles(poly: Polygon) -> list[Polygon]:
    """The largest rectangles inside a rectilinear polygon (none inside another), from its vertices' grid."""
    xs = sorted({round(x, 1) for x, _ in poly.exterior.coords})
    ys = sorted({round(y, 1) for _, y in poly.exterior.coords})
    inside = np.zeros((len(xs) - 1, len(ys) - 1), dtype=bool)
    shrunk = poly.buffer(0.5)
    for i in range(len(xs) - 1):
        for j in range(len(ys) - 1):
            inside[i, j] = shrunk.contains(Point((xs[i] + xs[i + 1]) / 2, (ys[j] + ys[j + 1]) / 2))
    rects = []
    for i0 in range(len(xs) - 1):
        for j0 in range(len(ys) - 1):
            if not inside[i0, j0]:
                continue
            for i1 in range(i0, len(xs) - 1):
                if not inside[i0:i1 + 1, j0].all():
                    break
                for j1 in range(j0, len(ys) - 1):
                    if not inside[i0:i1 + 1, j0:j1 + 1].all():
                        break
                    rects.append((i0, j0, i1, j1))
    maximal = [r for r in rects if not any(o != r and o[0] <= r[0] and o[1] <= r[1] and o[2] >= r[2] and o[3] >= r[3] for o in rects)]
    return [box(xs[a], ys[b], xs[c + 1], ys[d + 1]) for a, b, c, d in maximal]


def roof_geom(plan: Plan, rules: dict) -> RoofGeom | None:
    cfg = roof_settings(plan, rules)
    if cfg is None:
        return None
    s = top_storey(plan)
    rooms = [r for r in plan.rooms if r.storey == s]
    if not rooms:
        return None
    ext = rules["walls"]["exterior_mm"]
    plate = unary_union([r.poly() for r in rooms]).buffer(ext / 2, join_style="mitre")
    if plate.geom_type != "Polygon":
        plate = max(plate.geoms, key=lambda g: g.area)
    plate = Polygon(plate.exterior)  # a courtyard is roofed over (no holes in a roof)
    o = cfg["overhang"]
    eaves = plate.buffer(o, join_style="mitre") if o > 0 else plate
    slope = math.tan(math.radians(cfg["pitch"]))
    plate_z = elevation(plan, rules, s) + wall_height(plan, rules, s)
    eave_z = plate_z - o * slope

    hull = eaves.convex_hull
    rectilinear = all(abs(a[0] - b[0]) < 0.5 or abs(a[1] - b[1]) < 0.5 for a, b in zip(eaves.exterior.coords, list(eaves.exterior.coords)[1:]))
    if eaves.area > 0.995 * hull.area:
        blocks, clip = [hull], None
    elif rectilinear:
        blocks, clip = _max_rectangles(eaves), None
    else:
        blocks, clip = [hull], eaves
    bound = box(*hull.buffer(o + 1000).bounds)

    # each block: its eave planes, and the region each is lowest over
    per_block: list[list[tuple[Polygon, tuple]]] = []
    gable_ends: list[tuple[int, tuple, tuple]] = []
    for bi, blk in enumerate(blocks):
        es = _edges(blk)
        if cfg["kind"] == "hip":
            eave_edges = es
        elif cfg["kind"] == "gable":
            mrr = blk.minimum_rotated_rectangle
            cs = list(mrr.exterior.coords)
            s1 = (cs[1][0] - cs[0][0], cs[1][1] - cs[0][1])
            s2 = (cs[2][0] - cs[1][0], cs[2][1] - cs[1][1])
            along = s1 if math.hypot(*s1) >= math.hypot(*s2) else s2
            if cfg["ridge"] == "EW":
                along = (1, 0)
            elif cfg["ridge"] == "NS":
                along = (0, 1)
            al = math.hypot(*along)
            eave_edges = []
            for p, q in es:
                d = (q[0] - p[0], q[1] - p[1])
                cos = abs(d[0] * along[0] + d[1] * along[1]) / (math.hypot(*d) * al)
                (eave_edges if cos > math.cos(math.radians(45)) else []).append((p, q))
                if cos <= math.cos(math.radians(45)):
                    gable_ends.append((bi, p, q))
        else:  # shed: the one edge whose outward side faces the way it falls
            fx, fy = SIDES.get(cfg["falls"], (0, -1))
            best = max(es, key=lambda e: ((e[1][1] - e[0][1]) * fx - (e[1][0] - e[0][0]) * fy) / math.hypot(e[1][0] - e[0][0], e[1][1] - e[0][1]))
            eave_edges = [best]
            gable_ends += [(bi, p, q) for p, q in es if (p, q) != best]
        planes = [_plane(p, q, eave_z, slope) for p, q in eave_edges]
        regions = []
        for k, pk in enumerate(planes):
            reg = blk
            for m, pm in enumerate(planes):
                if m != k:  # pk <= pm
                    reg = reg.intersection(_halfplane(pk[0] - pm[0], pk[1] - pm[1], pm[2] - pk[2], bound))
            if reg.area > 1:
                regions.append((reg, pk))
        per_block.append(regions)

    def higher(j: int, plane: tuple, strict: bool) -> Polygon:
        """Where block j's roof is above (or level with, if not strict) the given plane."""
        parts = []
        planes_j = [pl for _, pl in per_block[j]]
        reg = blocks[j]
        tol = 0.5 if strict else -0.5
        for pl in planes_j:  # pl(p) - plane(p) > tol for every face plane of block j
            reg = reg.intersection(_halfplane(plane[0] - pl[0], plane[1] - pl[1], pl[2] - plane[2] - tol, bound))
            if reg.is_empty:
                break
        parts.append(reg)
        return unary_union(parts)

    faces: list[Face] = []
    for bi, regions in enumerate(per_block):
        for reg, pl in regions:
            vis = reg
            for j in range(len(blocks)):
                if j != bi:
                    vis = vis.difference(higher(j, pl, strict=j > bi))
            if clip is not None:
                vis = vis.intersection(clip)
            for g in getattr(vis, "geoms", [vis]):
                if g.geom_type == "Polygon" and g.area > 100:
                    faces.append(Face(g.buffer(0), pl, bi))

    # two wings' faces on one plane (along a shared eave) are one face: no line between them
    merged: dict[tuple, list[Face]] = {}
    for f in faces:
        merged.setdefault((round(f.plane[0], 6), round(f.plane[1], 6), round(f.plane[2], 1)), []).append(f)
    faces = []
    for grp in merged.values():
        u = unary_union([f.poly.buffer(0.5, join_style="mitre") for f in grp]).buffer(-0.5, join_style="mitre")
        for pg in getattr(u, "geoms", [u]):
            if pg.geom_type == "Polygon" and pg.area > 100:
                faces.append(Face(pg.simplify(0.5), grp[0].plane, grp[0].block))

    g = RoofGeom(cfg["kind"], cfg["pitch"], o, cfg["thickness"], s, plate_z, eave_z, eave_z, plate, eaves, faces)
    g.ridge_z = max((f.z(*c) for f in faces for c in f.poly.exterior.coords), default=plate_z)

    # gable walls: under each gable end on the outside, from the wall plate up to the roof
    t_ext = ext
    for bi, p, q in gable_ends:
        seg = LineString([p, q])
        if seg.distance(eaves.exterior) > 1 or seg.difference(eaves.exterior.buffer(1)).length > 1:
            continue  # inside another wing
        dx, dy = q[0] - p[0], q[1] - p[1]
        L = math.hypot(dx, dy)
        nx, ny = -dy / L, dx / L  # inward
        a = (p[0] + nx * o, p[1] + ny * o)
        b = (q[0] + nx * o, q[1] + ny * o)
        wall = LineString([a, b]).intersection(plate.buffer(0.5))
        for piece in getattr(wall, "geoms", [wall]):
            if piece.geom_type != "LineString" or piece.length < 10:
                continue
            (ax, ay), (bx, by) = piece.coords[0], piece.coords[-1]
            n = 24
            prof = []
            for k in range(n + 1):
                x, y = ax + (bx - ax) * k / n, ay + (by - ay) * k / n
                h = min((pl[0] * x + pl[1] * y + pl[2] for _, pl in per_block[bi]), default=plate_z)
                prof.append((piece.length * k / n, max(h, plate_z)))
            if max(z for _, z in prof) - plate_z > 10:
                g.gables.append(((ax, ay), (bx, by), prof, t_ext))

    # ridges, hips and valleys: where two faces meet
    for i, fa in enumerate(faces):
        for fb in faces[i + 1:]:
            if fa.poly.distance(fb.poly) > 1:
                continue
            shared = fa.poly.boundary.intersection(fb.poly.buffer(1))
            for ln in getattr(shared, "geoms", [shared]):
                if ln.geom_type != "LineString" or ln.length < 50:
                    continue
                (x0, y0), (x1, y1) = ln.coords[0], ln.coords[-1]
                za, zb = fa.z(x0, y0), fa.z(x1, y1)
                mx, my = (x0 + x1) / 2, (y0 + y1) / 2
                # a ridge is level. Otherwise: at a hip the roof is the lower of the two planes (each, carried past
                # the line, rises above the other face), at a valley the higher. Test just inside face a.
                if abs(za - zb) < 5:
                    kind = "ridge"
                else:
                    L = math.hypot(x1 - x0, y1 - y0)
                    nx, ny = -(y1 - y0) / L, (x1 - x0) / L
                    pa = min(((mx + nx * 60, my + ny * 60), (mx - nx * 60, my - ny * 60)),
                             key=lambda q: fa.poly.distance(Point(q)))
                    kind = "hip" if fb.z(*pa) > fa.z(*pa) else "valley"
                g.lines.append((kind, (x0, y0), (x1, y1)))
    return g


def _lift(poly: Polygon, plane: tuple, dz: float) -> trimesh.Trimesh | None:
    """A sloping slab: the polygon, its underside on the plane, dz thick (measured upright)."""
    try:
        m = trimesh.creation.extrude_polygon(poly, dz)
    except Exception:  # noqa: BLE001 (a degenerate sliver)
        return None
    v = m.vertices.copy()
    v[:, 2] += plane[0] * v[:, 0] + plane[1] * v[:, 1] + plane[2]
    m.vertices = v
    return m


def _seamless(m: trimesh.Trimesh, edge) -> trimesh.Trimesh:
    """A roof face's slab without its upright sides where it meets the next face: only the sides along the roof's
    edge (eaves and verges) stay. Between two faces at different slopes a side would poke up through the other."""
    upright = np.abs(m.face_normals[:, 2]) < 1e-3
    cx, cy = m.triangles_center[:, 0], m.triangles_center[:, 1]
    inner = np.array([u and edge.distance(Point(x, y)) > 1.0 for u, x, y in zip(upright, cx, cy)])
    if inner.any():
        m.update_faces(~inner)
        m.remove_unreferenced_vertices()
    return m


def roof_meshes(g: RoofGeom, seamless: bool = False) -> dict[str, list[trimesh.Trimesh]]:
    """The roof as 3D parts: 'roof' (its sloping faces, thick), 'gable' (the walls under its gable ends).
    seamless: leave out each face's sides where it meets the next, for one continuous roof to look at (a viewer,
    an elevation); without it each face is a closed solid of its own (an IFC slab)."""
    slope = math.tan(math.radians(g.pitch))
    dz = g.thickness * math.sqrt(1 + slope * slope)
    out: dict[str, list] = {"roof": [], "gable": []}
    edge = g.eaves.boundary
    for f in g.faces:
        m = _lift(f.poly, f.plane, dz)
        if m is not None:
            out["roof"].append(_seamless(m, edge) if seamless else m)
    for p, q, prof, t in g.gables:
        dx, dy = q[0] - p[0], q[1] - p[1]
        L = math.hypot(dx, dy)
        ux, uy = dx / L, dy / L
        nx, ny = -uy, ux
        shape = Polygon([(0, g.plate_z), *prof, (L, g.plate_z)]).buffer(0)
        if shape.is_empty or shape.area < 1:
            continue
        m = trimesh.creation.extrude_polygon(shape, t)
        v = m.vertices.copy()
        s_, z_, w_ = v[:, 0].copy(), v[:, 1].copy(), v[:, 2].copy()  # w: from the wall's outside face inward
        v[:, 0] = p[0] + ux * s_ + nx * w_
        v[:, 1] = p[1] + uy * s_ + ny * w_
        v[:, 2] = z_
        m.vertices = v
        m.invert()  # (s, z, w) -> (u, up, n) is a mirror image: turn the faces back outward
        out["gable"].append(m)
    return out


def check_roof(plan: Plan, rules: dict) -> list[tuple[str, str, str]]:
    """(severity, rule, message) for the roof."""
    out = []
    r = plan.roof or {}
    if not r or r.get("kind", "flat") == "flat":
        return out
    if r.get("kind") not in KINDS:
        out.append(("error", "roof", f"roof kind {r.get('kind')!r} is not one of {', '.join(KINDS)}"))
        return out
    cfg = roof_settings(plan, rules)
    lo, hi = rules.get("roof", {}).get("min_pitch_deg", 5), rules.get("roof", {}).get("max_pitch_deg", 60)
    if not lo <= cfg["pitch"] <= hi:
        out.append(("error", "roof-pitch", f"a {cfg['pitch']:g}° pitch is outside {lo}-{hi}°"))
    if storey_count(plan) and top_storey(plan) < storey_count(plan) - 1:
        out.append(("warning", "roof", "the top storey has no rooms; the roof sits on the highest storey that has"))
    return out


def draw_roof_plan(msp, plan: Plan, rules: dict, g: RoofGeom, dx: float, L: dict, lay: dict) -> None:
    """The roof seen from above, its lowest eave at y = 0 of the sheet and shifted dx along it: the walls below
    dashed, the eaves, ridges, hips and valleys, a downhill arrow with the pitch on each face, the eaves' overall
    sizes and the title."""
    from .export import _draw_chain
    from .dims import Chain

    scale = rules["drawing"]["scale"]
    small = 2.0 * scale
    th = rules["text"]["title_height_mm"] * scale
    x0, y0, x1, y1 = g.eaves.bounds
    dy = -y0

    def P(x, y):
        return (x + dx, y + dy)

    msp.add_lwpolyline([P(*c) for c in g.plate.exterior.coords], close=True, dxfattribs={"layer": lay["far"][0], "linetype": "DASHED"})
    msp.add_lwpolyline([P(*c) for c in g.eaves.exterior.coords], close=True, dxfattribs={"layer": lay["line"][0], "lineweight": 35})
    for kind, a, b in g.lines:
        msp.add_line(P(*a), P(*b), dxfattribs={"layer": lay["line"][0], "lineweight": 35 if kind != "valley" else 25,
                                               **({"linetype": "DASHED2"} if kind == "valley" else {})})
    for f in g.faces:  # an arrow down the slope from the face's middle, with the pitch
        if f.poly.area < 1.5e6:
            continue
        c = f.poly.representative_point() if not f.poly.contains(f.poly.centroid) else f.poly.centroid
        gx, gy = f.plane[0], f.plane[1]
        n = math.hypot(gx, gy) or 1.0
        ux, uy = -gx / n, -gy / n  # downhill
        L_ = min(1500.0, math.sqrt(f.poly.area) * 0.35)
        a = (c.x - ux * L_ / 2, c.y - uy * L_ / 2)
        b = (c.x + ux * L_ / 2, c.y + uy * L_ / 2)
        msp.add_line(P(*a), P(*b), dxfattribs={"layer": lay["level"][0]})
        hx, hy = -uy * small * 0.5, ux * small * 0.5
        msp.add_solid([P(*b), P(b[0] - ux * small * 1.2 + hx, b[1] - uy * small * 1.2 + hy), P(b[0] - ux * small * 1.2 - hx, b[1] - uy * small * 1.2 - hy)],
                      dxfattribs={"layer": lay["level"][0]})
        mt = msp.add_mtext(f"{g.pitch:g}°", dxfattribs={"layer": lay["level"][0], "style": "PLAN", "char_height": small})
        mt.set_location(P(a[0] - hx * 2.2, a[1] - hy * 2.2), attachment_point=5)
    off = 8 * scale  # the eaves' overall width and depth, outside them
    _draw_chain(msp, Chain("overall", 0, [x0 + dx, x1 + dx], y0 + dy - off, [y0 + dy, y0 + dy], "S"), L, rules)
    _draw_chain(msp, Chain("overall", 90, [y0 + dy, y1 + dy], x0 + dx - off, [x0 + dx, x0 + dx], "W"), L, rules)
    note = f"{g.kind.upper()} ROOF  ·  {g.pitch:g}° PITCH  ·  {g.overhang:.0f} MM OVERHANG  ·  EAVES {level_text(g.eave_z)}  ·  RIDGE {level_text(g.top_z)}"
    mt = msp.add_mtext("ROOF PLAN", dxfattribs={"layer": L["title"], "style": "PLAN", "char_height": th})
    mt.set_location((x0 + dx, -off - th * 2.5), attachment_point=7)
    mt = msp.add_mtext(f"{plan.name.upper()}   ·   SCALE 1:{scale}   ·   {note}", dxfattribs={"layer": L["title"], "style": "PLAN", "char_height": th * 0.45})
    mt.set_location((x0 + dx, -off - th * 3.2), attachment_point=7)
