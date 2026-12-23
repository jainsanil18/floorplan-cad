"""3D model of a plan: walls with real door and window openings, floors, slabs, door leaves, glass, stairs.

Built in millimetres, z up, from the same 2D wall outline the DXF uses, so the two always agree.
Storeys stack at their elevations; each upper floor slab has a hole where a stair comes up.
`cut_height` (mm above ground floor level) builds the model as if sliced there (a dollhouse view).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import trimesh
from shapely.geometry import LineString, Polygon, box
from shapely.ops import unary_union

from . import materials as MAT
from .geometry2d import door_leaves, polys, sliding_panels, wall_geometry
from .lines import at as line_at
from .lines import band
from .roof import roof_geom, roof_meshes
from .model import (
    Door, Plan, Window, clear_area_m2, door_height, label_point, elevation, plinth, room_type_rules, storey_count, storey_name,
    storey_plan, wall_height, window_span,
)
from .elements.geom import geoms, joined, levels, placed
from .furniture import plan_solids
from .stairs import openings_above, stair_geoms

LEAF_MM = 40
GLASS_MM = 12
FLOOR_MM = 15
RAIL_R = 22
BALUSTER_MM = 20
NEWEL_MM = 70


@dataclass
class Part:
    name: str
    kind: str  # wall, wall_cut, floor, slab, door, glass, stair, rail (stair handrail), guard (round a stairwell),
    #            furniture, upholstery, fixture, plant, column (point elements), element (other elements), plinth
    mesh: trimesh.Trimesh
    rgba: tuple[int, int, int, int]
    room: str | None = None
    storey: int = 0
    material: str | None = None  # id in rules['materials'], or None for a plain colour
    slot: str | None = None  # whose finish it takes when it has no material of its own
    own: bool = False  # material is its own (an element's or a piece's), not its slot's finish
    plain: tuple[int, int, int, int] | None = None  # its colour without a material
    item: str | None = None  # the id of the furniture or element it belongs to


@dataclass
class Model3D:
    parts: list[Part]
    rooms: list[dict] = field(default_factory=list)  # label anchors: name, type, area, x, y, z (mm), storey
    top: float = 3000.0  # highest point built, mm
    storeys: list[dict] = field(default_factory=list)  # index, name, elevation, wall_height, cut/solid wall outlines
    cut: float | None = None

    @property
    def bounds(self) -> np.ndarray:
        b = np.array([p.mesh.bounds for p in self.parts if len(p.mesh.faces)])
        if b.ndim != 3:  # nothing built (a plan with no rooms): an empty box, not an array error
            return np.zeros((2, 3))
        return np.array([b[:, 0].min(axis=0), b[:, 1].max(axis=0)])

    def label_storey(self) -> int:
        """The storey whose rooms a view should label: the highest one the cut reaches."""
        cut = self.cut if self.cut else math.inf
        visible = [s["index"] for s in self.storeys if s["elevation"] < cut]
        return max(visible) if visible else 0


SLOT = {"wall": "walls", "plinth": "walls", "floor": "floors", "door": "doors", "glass": "glass", "stair": "stairs",
        "rail": "rails", "guard": "rails", "slab": "slabs", "furniture": "furniture", "upholstery": "upholstery",
        "fixture": "fixtures", "roof": "roofs"}
PART_KIND = {"furniture": "furniture", "upholstery": "upholstery", "fixtures": "fixture", "plants": "plant"}


def rgba(c) -> tuple[int, int, int, int]:
    c = [int(v) for v in c]
    return tuple(c + [255]) if len(c) == 3 else tuple(c)  # type: ignore[return-value]


def prism(geom, z0: float, z1: float) -> trimesh.Trimesh | None:
    if z1 - z0 <= 0.5:
        return None
    meshes = []
    for p in polys(geom):
        if p.area < 1:
            continue
        m = trimesh.creation.extrude_polygon(p, z1 - z0)
        m.apply_translation((0, 0, z0))
        meshes.append(m)
    return trimesh.util.concatenate(meshes) if meshes else None


def stepped_mesh(steps, z0: float) -> trimesh.Trimesh | None:
    """One closed solid from steps of any outline that tile part of the plan (winders and flights): a top face per
    step at its height, a bottom at z0, and upright faces only where a step is higher than its neighbour (or the
    floor). Edges are split where another step's corner lies on them, so neighbours share whole edges."""
    from shapely.geometry.polygon import orient

    rings = []
    for st in steps:
        if st.z <= 0.5:
            continue
        p = orient(st.poly.simplify(0.01), 1.0)
        rings.append((list(p.exterior.coords)[:-1], st.z, p))
    if not rings:
        return None
    corners = np.array([c for pts, _, _ in rings for c in pts])
    edges = {}  # (rounded a, rounded b) -> height on its left (inside) side
    levels: dict = {}  # corner -> every step height there: upright faces are split at them, so they meet edge to edge
    split_rings = []
    for pts, z, p in rings:
        out = []
        for i in range(len(pts)):
            a, b = np.array(pts[i]), np.array(pts[(i + 1) % len(pts)])
            d = b - a
            L2 = float(d @ d)
            if L2 < 1e-6:
                continue
            t = ((corners - a) @ d) / L2
            off = np.abs((corners[:, 0] - a[0]) * d[1] - (corners[:, 1] - a[1]) * d[0]) / math.sqrt(L2)
            ts = sorted({0.0, *[float(v) for v in t[(off < 0.05) & (t > 1e-6) & (t < 1 - 1e-6)]]})
            for k in range(len(ts)):
                q = a + d * ts[k]
                out.append((round(float(q[0]), 2), round(float(q[1]), 2)))
        out = [q for k, q in enumerate(out) if q != out[k - 1]]  # rounding can make neighbours one point
        split_rings.append((out, z))
        for i in range(len(out)):
            edges[(out[i], out[(i + 1) % len(out)])] = z
            levels.setdefault(out[i], {0.0}).add(z)
    tris: list = []
    for out, z in split_rings:
        poly = Polygon(out)
        if not poly.is_valid or poly.area < 1:
            continue
        verts, faces = trimesh.creation.triangulate_polygon(poly)
        top = [(x, y, z0 + z) for x, y in verts]
        bot = [(x, y, z0) for x, y in verts]
        for f in faces:
            tri = [top[f[0]], top[f[1]], top[f[2]]]
            tris.append(tri if _up(tri) else tri[::-1])
            tri = [bot[f[0]], bot[f[1]], bot[f[2]]]
            tris.append(tri[::-1] if _up(tri) else tri)
        for i in range(len(out)):
            a, b = out[i], out[(i + 1) % len(out)]
            other = edges.get((b, a), 0.0)  # the step on the far side of this edge, or the floor
            if other >= z - 0.5:
                continue
            # the inside is on the left of a -> b (counter-clockwise), so this face looks to the right: outward. Each
            # upright edge is split at the heights of the other steps at that corner, then the face is laddered up.
            A = [h for h in sorted(levels[a]) if other - 0.5 <= h <= z + 0.5]
            B = [h for h in sorted(levels[b]) if other - 0.5 <= h <= z + 0.5]
            i_, j_ = 0, 0
            while i_ < len(A) - 1 or j_ < len(B) - 1:
                pa, pb = (a[0], a[1], z0 + A[i_]), (b[0], b[1], z0 + B[j_])
                if j_ < len(B) - 1 and (i_ == len(A) - 1 or B[j_ + 1] <= A[i_ + 1]):
                    j_ += 1
                    tris.append([pa, pb, (b[0], b[1], z0 + B[j_])])
                else:
                    i_ += 1
                    tris.append([pa, pb, (a[0], a[1], z0 + A[i_])])
    tri = np.array(tris, dtype=float)
    return trimesh.Trimesh(tri.reshape(-1, 3), np.arange(len(tri) * 3).reshape(-1, 3), process=True)


def _up(tri) -> bool:
    (ax, ay, _), (bx, by, _), (cx, cy, _) = tri
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax) > 0


def spiral_mesh(g, E: float) -> trimesh.Trimesh:
    """A spiral stair: its column, floor to the top tread, and each tread a plate on it."""
    from .stairs import TREAD_MM

    parts = [prism(g.column, E, E + g.floor_to_floor)]
    parts += [prism(st.poly, E + st.z - TREAD_MM, E + st.z) for st in g.steps]
    return trimesh.util.concatenate([p for p in parts if p is not None])


def heightfield_mesh(xs: list[float], ys: list[float], h: np.ndarray, z0: float) -> trimesh.Trimesh | None:
    """Solid from a height field: a top face per cell, and walls only where neighbouring cells differ.
    Faces wind outward, so the mesh is closed with nothing hidden inside it."""
    tris: list = []

    def quad(a, b, c, d):
        tris.extend([(a, b, c), (a, c, d)])

    nx, ny = h.shape
    H = lambda i, j: h[i, j] if 0 <= i < nx and 0 <= j < ny else 0.0  # noqa: E731
    for i in range(nx):
        for j in range(ny):
            z = h[i, j]
            if z <= 0.5:
                continue
            x1, x2, y1, y2, top = xs[i], xs[i + 1], ys[j], ys[j + 1], z0 + z
            quad((x1, y1, top), (x2, y1, top), (x2, y2, top), (x1, y2, top))
            quad((x1, y2, z0), (x2, y2, z0), (x2, y1, z0), (x1, y1, z0))
            for (di, dj) in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                lo = z0 + min(H(i + di, j + dj), z)
                if lo >= top - 0.5:
                    continue
                if di == 1:
                    quad((x2, y1, lo), (x2, y2, lo), (x2, y2, top), (x2, y1, top))
                elif di == -1:
                    quad((x1, y2, lo), (x1, y1, lo), (x1, y1, top), (x1, y2, top))
                elif dj == 1:
                    quad((x2, y2, lo), (x1, y2, lo), (x1, y2, top), (x2, y2, top))
                else:
                    quad((x1, y1, lo), (x2, y1, lo), (x2, y1, top), (x1, y1, top))
    if not tris:
        return None
    tri = np.array(tris, dtype=float)
    return trimesh.Trimesh(tri.reshape(-1, 3), np.arange(len(tri) * 3).reshape(-1, 3), process=True)


def balustrade(rails, bars, posts, E: float, cut: float) -> trimesh.Trimesh | None:
    """Handrail (round, clipped at the cut), thin square balusters and chunkier newel posts.
    Heights are above the storey floor at elevation E."""
    parts = []
    for (x0, y0, z0), (x1, y1, z1) in rails:
        z0, z1 = E + z0, E + z1
        if min(z0, z1) >= cut:
            continue
        if max(z0, z1) > cut:  # trim the rail where it crosses the cut
            if z1 > z0:
                t = (cut - z0) / (z1 - z0)
                x1, y1, z1 = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, cut
            else:
                t = (cut - z1) / (z0 - z1)
                x0, y0, z0 = x1 + (x0 - x1) * t, y1 + (y0 - y1) * t, cut
        parts.append(trimesh.creation.cylinder(RAIL_R, segment=np.array([[x0, y0, z0], [x1, y1, z1]]), sections=12))
    for size, items in ((BALUSTER_MM, bars), (NEWEL_MM, posts)):
        for x, y, zb, zt in items:
            zb, zt = E + zb, min(E + zt, cut)
            if zt - zb > 1:
                parts.append(prism(box(x - size / 2, y - size / 2, x + size / 2, y + size / 2), zb, zt))
    parts = [p for p in parts if p is not None]
    return trimesh.util.concatenate(parts) if parts else None


FRAME_MM = 50  # window frame bars, as seen from the room


def sliding_panes(o, t: float) -> list[tuple[tuple, float]]:
    """A sliding window's two panes: ((start point, end point), offset across the wall)."""
    mid = (o.start + o.end) / 2
    out = []
    for (a, b), off in (((o.start, mid + 40), -t / 8), ((mid - 40, o.end), t / 8)):
        out.append(((line_at(o, a, off), line_at(o, b, off)), off))
    return out


def window_frame(o, t: float, z0: float, z1: float) -> list:
    """A frame bar under the glass, and a mullion between two sashes (a casement or French window wider than
    900 mm, and every sliding window). Kept to these two so the 3D files stay small."""
    w = o.end - o.start
    th = min(t, 90.0)
    bars = []

    def bar(a0: float, a1: float, lo: float, hi: float):
        return prism(band(o, o.start + a0, o.start + a1, -th / 2, th / 2), lo, hi)

    f = FRAME_MM
    bars.append(bar(0, w, z0, z0 + f))
    if o.pieces == 1 and (o.item.style == "sliding" or (o.item.style in ("casement", "french") and w > 900)):
        bars.append(bar(w / 2 - f / 2, w / 2 + f / 2, z0, z1))
    return [b for b in bars if b is not None]


def build_model3d(plan: Plan, rules: dict, cut_height: float | None = None) -> Model3D:
    m3 = rules["model3d"]
    col = m3["colors"]
    ext = rules["walls"]["exterior_mm"]
    slab = float(m3["slab_mm"])
    cut = float(cut_height) if cut_height else math.inf
    n = storey_count(plan)
    parts: list[Part] = []
    rooms: list[dict] = []
    storeys: list[dict] = []

    for s in range(n):
        sub = storey_plan(plan, s)
        if not sub.rooms:
            continue
        E = elevation(plan, rules, s)
        H = wall_height(plan, rules, s)
        pre = f"{storey_name(plan, s)}: " if n > 1 else ""

        def add(name, kind, mesh, color, room=None, rtype=None, _s=s, _pre=pre, slot=None, own=None, item=None):
            if mesh is not None and len(mesh.faces):
                slot = slot or SLOT.get(kind)
                mid = own or (MAT.finish(rules, slot, rtype) if slot else None)
                parts.append(Part(_pre + name, kind, mesh, MAT.rgba(rules, mid) if mid else rgba(color), room, _s, mid,
                                  slot, bool(own), rgba(color), item))

        geo = wall_geometry(sub, rules)
        holes = openings_above(plan, rules, s)
        void = unary_union(holes) if holes else None
        gs = placed(geoms(plan, rules, s))  # columns, chajjas, shafts, beams ... of this storey
        cols = joined(gs)
        lv = levels(gs)
        lv_mat = [MAT.own(rules, g.el.material, g.info.get("material")) for g in gs if g.level is not None]
        sunk = unary_union([reg for reg, off in lv if off < 0]) if any(off < 0 for _, off in lv) else None
        foot = unary_union([r.poly() for r in sub.rooms]).buffer(ext / 2, join_style="mitre")
        if void is not None:
            foot = foot.difference(void)
        add("slab", "slab", prism(foot.difference(sunk) if sunk is not None else foot, E - slab, min(E, cut)), col["slab"])
        if s == 0 and plinth(rules) > slab:  # the plinth: the ground floor stands on it, above the ground outside
            add("plinth", "plinth", prism(foot, -plinth(rules), E - slab), col["wall"])
        for reg, off in lv:  # a sunken floor: its slab dropped by the offset
            if off < 0:
                add("sunken slab", "slab", prism(reg, E + off - slab, min(E + off, cut)), col["slab"])
        storeys.append({"index": s, "name": storey_name(plan, s), "elevation": E, "wall_height": H, "cut": geo.cut, "solid": geo.solid})
        if cut <= E:
            break
        top = min(H, cut - E)  # wall top above this floor

        # --- walls: full-height pieces between openings, plus the bits below sills and above heads
        # (less the columns, which are their own parts: no two faces in the same place)
        wall_meshes = [prism(geo.cut.difference(cols) if cols is not None else geo.cut, E, E + top)]
        for o in geo.openings:
            if o.piece:
                continue  # a window round a curve: its whole gap comes with its first piece
            gap = geo.opening_box(o, extra=2)
            if isinstance(o.item, Window):  # each window its own sill and head
                sill, head = window_span(o.item, rules)
                wall_meshes.append(prism(gap, E, E + min(sill, top)))
                wall_meshes.append(prism(gap, E + min(head, top), E + top))
            else:
                wall_meshes.append(prism(gap, E + min(door_height(o.item, rules), top), E + top))
        wall_meshes = [m for m in wall_meshes if m is not None]
        if wall_meshes:
            walls = trimesh.util.concatenate(wall_meshes)
            walls.merge_vertices()
            up = (walls.face_normals[:, 2] > 0.9) & (np.abs(walls.triangles_center[:, 2] - (E + top)) < 1)
            add("walls", "wall", walls.submesh([np.where(~up)[0]], append=True), col["wall"])
            add("wall tops", "wall_cut", walls.submesh([np.where(up)[0]], append=True), col["wall_cut"])

        # --- floors
        lv_all = unary_union([reg for reg, _ in lv]) if lv else None
        for r in sub.rooms:
            fill = room_type_rules(rules, r.type).get("fill", [230, 230, 230])
            area = r.poly().difference(geo.solid)
            if void is not None:
                area = area.difference(void)
            if cols is not None:
                area = area.difference(cols)
            if lv_all is not None:  # a sunken or raised part: its floor at its own level
                for (reg, off), own in zip(lv, lv_mat):
                    part = area.intersection(reg)
                    if not part.is_empty:
                        add(f"floor: {r.name} ({'+' if off > 0 else ''}{off:.0f})", "floor", prism(part, E + off, E + off + FLOOR_MM), fill, r.name, r.type, own=own)
                area = area.difference(lv_all)
            add(f"floor: {r.name}", "floor", prism(area, E, E + FLOOR_MM), fill, r.name, r.type)
            lx, ly = label_point(plan, r, rules)
            rooms.append({"name": r.name, "type": r.type, "area_m2": round(clear_area_m2(plan, r, rules), 2),
                          "x": lx, "y": ly, "z": E, "storey": s, "color": list(rgba(fill))})

        # --- door leaves (open at 90°, like the plan symbol) and glass
        for o in geo.openings:
            t = geo.thickness[o.id]
            if isinstance(o.item, Door) and o.item.kind == "door":
                dh = E + min(door_height(o.item, rules), top)
                if o.item.style == "sliding":  # two panels in the wall, one slid open behind the other
                    for a, b in sliding_panels(o, t):
                        add(f"door {o.id}", "door", prism(LineString([a, b]).buffer(LEAF_MM / 2, cap_style="flat"), E + FLOOR_MM, dh), col["door"])
                    continue
                for P, Q, _ in door_leaves(sub, o, t):  # open at 90°, like the plan symbol
                    leaf = LineString([P, Q]).buffer(LEAF_MM / 2, cap_style="flat")
                    if o.item.style == "french":  # glazed leaves: glass between a bottom and a top rail
                        add(f"door {o.id}", "glass", prism(leaf, E + FLOOR_MM + 150, dh - 90), col["glass"])
                        add(f"door {o.id} rails", "door", prism(leaf, E + FLOOR_MM, E + FLOOR_MM + 150), col["door"])
                        add(f"door {o.id} rails", "door", prism(leaf, dh - 90, dh), col["door"])
                    else:
                        add(f"door {o.id}", "door", prism(leaf, E + FLOOR_MM, dh), col["door"])
            elif isinstance(o.item, Window):
                sill, head = window_span(o.item, rules)
                z0, z1 = E + max(sill, FLOOR_MM), E + min(head, top)
                if z1 <= z0:
                    continue
                a, b = line_at(o, o.start), line_at(o, o.end)
                if o.item.style == "sliding" and o.pieces == 1:  # two panes side by side, one in front of the other
                    for (p0, p1), _ in sliding_panes(o, t):
                        add(f"window {o.id}", "glass", prism(LineString([p0, p1]).buffer(GLASS_MM / 2, cap_style="flat"), z0, z1), col["glass"])
                else:
                    add(f"window {o.id}", "glass", prism(LineString([a, b]).buffer(GLASS_MM / 2, cap_style="flat"), z0, z1), col["glass"])
                bars = window_frame(o, t, z0, z1)
                if bars:  # one part per window frame, to keep the files small
                    add(f"window {o.id} frame", "frame", trimesh.util.concatenate(bars), col.get("rail", [70, 70, 70]))

        # --- elements: columns, chajjas, lofts, platforms, slabs, beams, parapets, railings (symbols are plan only).
        # Cut like the walls; a cut face is dark like the walls' tops.
        for g in gs:
            info = g.info
            kind = "column" if info["bucket"] == "point" else "rail" if info.get("style") == "rail" else "element"
            color = info.get("color") or col.get("column" if kind == "column" else kind, col["wall"])
            name = f"{info['label'].lower()} {g.el.id}"
            meshes, caps = [], []
            for poly, z0, z1 in g.solids:
                lo, hi = E + z0, min(E + z1, cut)
                mesh = prism(poly, lo, hi) if hi > lo else None
                if mesh is None:
                    continue
                if E + z1 > cut and kind != "rail":
                    up = (mesh.face_normals[:, 2] > 0.9) & (np.abs(mesh.triangles_center[:, 2] - hi) < 1)
                    caps.append(mesh.submesh([np.where(up)[0]], append=True))
                    mesh = mesh.submesh([np.where(~up)[0]], append=True)
                meshes.append(mesh)
            for m in g.meshes:  # a ramp's sloping solid
                if E + float(m.bounds[0][2]) < cut:
                    mm = m.copy()
                    mm.apply_translation((0, 0, E))
                    meshes.append(mm)
            if meshes:
                add(name, kind, trimesh.util.concatenate(meshes), color, slot=info["slot"], item=g.el.id,
                    own=MAT.own(rules, g.el.material, info.get("material")))
            if caps:
                add(name + " cut", "wall_cut", trimesh.util.concatenate(caps), col["wall_cut"], item=g.el.id)

        # --- furniture and fixtures, standing on the floor finish; cut like the walls
        for f in sub.furniture:
            if not sub.has_room(f.room):
                continue
            by_kind: dict[tuple, list] = {}
            for poly, z0, z1, slot, own in plan_solids(sub, rules, f):
                lo, hi = E + FLOOR_MM + z0, min(E + FLOOR_MM + z1, cut)
                m = prism(poly, lo, hi) if hi > lo else None
                if m is not None:
                    by_kind.setdefault((PART_KIND.get(slot, "furniture"), own), []).append(m)
            rtype = sub.room(f.room).type
            for (kind, own), ms in by_kind.items():
                color = col.get(kind, col.get("furniture", [176, 138, 98]))
                add(f"{f.label or f.kind.replace('_', ' ')} {f.id}", kind, trimesh.util.concatenate(ms), color, f.room, rtype, own=own, item=f.id)

        # --- stairs that start on this storey: one solid stepped block, then the balustrade.
        # They are never cut: a dollhouse view of this floor shows its whole stair, as plans do.
        for g in stair_geoms(plan, rules):
            if g.storey == s:
                body = (heightfield_mesh(*g.height_grid(), E) if g.solid == "grid" else
                        stepped_mesh(g.steps, E) if g.solid == "steps" else spiral_mesh(g, E))
                add(f"stair {g.stair.id}", "stair", body, col.get("stair", [214, 208, 196]))
                add(f"handrail {g.stair.id}", "rail", balustrade(g.rails, g.balusters(), g.newels(), E, math.inf), col.get("rail", [70, 70, 70]))
            elif g.storey == s - 1:  # guard rail round the stairwell coming up into this floor
                gz = rules["stairs"].get("guard_mm", 1000)
                rails, bars = [], []
                for (ax, ay), (bx, by) in g.guard():
                    rails.append(((ax, ay, gz), (bx, by, gz)))
                    n = max(1, round(math.hypot(bx - ax, by - ay) / 120))
                    bars += [(ax + (bx - ax) * k / n, ay + (by - ay) * k / n, FLOOR_MM, gz) for k in range(n + 1)]
                add(f"guard rail {g.stair.id}", "guard", balustrade(rails, bars, [], E, cut), col.get("rail", [70, 70, 70]))

    # --- a pitched roof over the top storey (not in a cut-away view: it would hide the floor being looked at)
    rg = roof_geom(plan, rules) if cut == math.inf else None
    if rg is not None:
        rm = roof_meshes(rg, seamless=True)
        if rm["roof"]:
            rmid = MAT.finish(rules, "roofs", None)
            parts.append(Part("roof", "roof", trimesh.util.concatenate(rm["roof"]),
                              MAT.rgba(rules, rmid) if rmid else rgba(col.get("roof", [158, 82, 62])), None, rg.storey, rmid))
        if rm["gable"]:
            mid = MAT.finish(rules, "walls", None)
            parts.append(Part("gable walls", "wall", trimesh.util.concatenate(rm["gable"]),
                              MAT.rgba(rules, mid) if mid else rgba(col["wall"]), None, rg.storey, mid))

    model = Model3D(parts, rooms, 0.0, storeys, cut_height)
    model.top = float(model.bounds[1][2]) if parts else 0.0
    return model
