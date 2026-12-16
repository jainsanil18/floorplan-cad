"""Elevations and sections, worked out from the 3D model so they always agree with it.

An elevation looks at the building from one side: every face of the model that faces the viewer is projected onto
a vertical plane, and the faces are taken nearest first, each keeping only what the nearer ones leave uncovered
(hidden-line removal by area). A section does the same with the model cut along a line: what is beyond the line
is seen as in an elevation, and what the line cuts through (walls, slabs, columns, beams, the stair) is drawn as cut
faces, filled. Everything lands in a DXF of its own, the views side by side with ground line, floor levels and
titles."""

from __future__ import annotations

import math

import logging
from dataclasses import dataclass, field

import ezdxf
import numpy as np
import trimesh
from ezdxf import units
from shapely.geometry import LineString, Polygon, box
from shapely.ops import polygonize, unary_union

from .geometry2d import polys
from .roof import draw_roof_plan, roof_geom
from .model import Plan, Section, elevation, footprint, level_text, plinth, storey_count, storey_name, wall_height
from .model3d import build_model3d

log = logging.getLogger(__name__)

# looking direction (into the drawing) and the drawing's left-to-right axis, both in plan x/y
LOOK = {"N": ((0, 1), (1, 0)), "S": ((0, -1), (-1, 0)), "E": ((1, 0), (0, -1)), "W": ((-1, 0), (0, 1))}
ELEVATIONS = {"south": "N", "north": "S", "west": "E", "east": "W"}  # a side's elevation looks at it from outside
LEAVE_OUT = {"furniture", "upholstery", "fixture", "plant"}
CUT_FILLED = {"wall", "plinth", "wall_cut", "slab", "column", "element", "stair", "floor", "roof"}
MIN_AREA = 50.0  # mm²: slivers left over by the hidden-face pass are dropped
SITE_MM = 1500.0  # elements further than this outside the building's footprint are site works, not in elevations

SMOOTH_DEG = 15.0  # facets meeting at less than this read as one curved surface in elevations and sections


@dataclass
class View:
    title: str
    look: str = "N"
    section: bool = False
    faces: list = field(default_factory=list)  # (polygon in (u, z), part kind)
    cut: list = field(default_factory=list)  # (polygon, part kind): what a section cuts through
    u0: float = 0.0
    u1: float = 0.0
    z1: float = 0.0
    levels: list = field(default_factory=list)  # (z, text)
    shade: list = field(default_factory=list)  # (polygon, part kind, depth from the viewer, rgba): for a rendered view


def _project(points: np.ndarray, d: tuple, u: tuple) -> np.ndarray:
    return np.column_stack([points[:, 0] * u[0] + points[:, 1] * u[1], points[:, 2]])


def _faces_toward(mesh: trimesh.Trimesh, d: tuple, u: tuple, kind: str, beyond: float | None = None) -> list[tuple[float, Polygon, str]]:
    """The mesh's faces that face the viewer, merged into one polygon per plane (same normal, same offset), with
    how far away each is. (Grouping by plane, not by trimesh's facets, needs no graph library.) beyond: only faces
    past this depth (a section's cut); the model's faces toward a viewer are upright and flat, so each face is
    wholly on one side of an upright cut."""
    dv = np.array([d[0], d[1], 0.0])
    normals = mesh.face_normals
    keep = normals @ dv < -0.05
    if beyond is not None:
        keep &= mesh.triangles_center @ dv > beyond - 0.5
    facing = np.where(keep)[0]
    if not len(facing):
        return []
    offs = np.einsum("ij,ij->i", normals[facing], mesh.triangles_center[facing])
    keys = np.column_stack([np.round(normals[facing], 3), np.round(offs, 0)])
    groups: dict[tuple, list[int]] = {}
    for i, key in zip(facing, map(tuple, keys)):
        groups.setdefault(key, []).append(i)
    planes = []
    for idx in groups.values():
        tris = [Polygon(_project(mesh.vertices[mesh.faces[i]], d, u)) for i in idx]
        poly = unary_union([t for t in tris if t.area > 1e-6])
        if not poly.is_empty:
            planes.append((idx, poly, normals[idx[0]]))
    # a curved wall is many flat facets: planes that meet at a shallow angle along an edge are one smooth surface
    # (drawn without a line at each facet), while a corner between walls stays a line. They must share the edge in
    # 3D (two corners), not just touch in the drawing: a wall far behind can line up with one in front.
    corners = [set(map(tuple, np.round(mesh.vertices[mesh.faces[pl[0]]].reshape(-1, 3), 0))) for pl in planes]
    parent = list(range(len(planes)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    smooth = math.cos(math.radians(SMOOTH_DEG))
    for i in range(len(planes)):
        for j in range(i + 1, len(planes)):
            ni, nj = planes[i][2], planes[j][2]
            if 0.9999 > float(ni @ nj) > smooth and len(corners[i] & corners[j]) >= 2:
                parent[root(i)] = root(j)
    merged: dict[int, list] = {}
    for k, pl in enumerate(planes):
        merged.setdefault(root(k), []).append(pl)
    out = []
    for grp in merged.values():
        idx = [i for g in grp for i in g[0]]
        poly = grp[0][1] if len(grp) == 1 else unary_union([g[1].buffer(0.05) for g in grp]).buffer(-0.05)
        nrm = np.mean([g[2] for g in grp], axis=0)
        unit = tuple(float(c) for c in nrm / (np.linalg.norm(nrm) or 1))
        # a smooth surface keeps its facets, so a rendered view can shade it facet by facet (a curve reads as one)
        facets = [(g[1], tuple(float(c) for c in g[2])) for g in grp] if len(grp) > 1 else None
        out.append((float(np.mean(mesh.triangles_center[idx] @ dv)), poly, kind, unit, facets))
    return out


def _hide(faces: list[tuple]) -> list[tuple]:
    """Nearest first: each face keeps what nearer faces don't cover. Faces at the same depth go in together.
    faces: (depth, polygon, kind, colour); returns (polygon, kind, depth, colour)."""
    faces.sort(key=lambda f: f[0])
    covered = None
    out = []
    k = 0
    while k < len(faces):
        depth = faces[k][0]
        group = []
        while k < len(faces) and faces[k][0] - depth < 1.0:
            group.append(faces[k])
            k += 1
        for dep, poly, kind, colour in group:
            vis = poly if covered is None else poly.difference(covered)
            for p in polys(vis):
                if p.area > MIN_AREA:
                    out.append((p, kind, dep, colour))
        layer = unary_union([g[1] for g in group])
        covered = layer if covered is None else covered.union(layer)
    return out


def _cut_region(mesh: trimesh.Trimesh, dv: np.ndarray, at: float, d: tuple, u: tuple):
    """Where the plane (dv · p = at) cuts the mesh, as polygons in (u, z): each triangle that crosses the plane
    gives a segment; the segments are polygonised, and a face is inside the solid when a ray from it crosses the
    segments an odd number of times. (trimesh's own section needs scipy, which is not shipped.)"""
    dist = mesh.vertices @ dv - at
    tri = dist[mesh.faces]
    cross = np.where((tri.min(axis=1) < -1e-6) & (tri.max(axis=1) > 1e-6))[0]
    if not len(cross):
        return None
    segs = []
    for f in cross:
        idx = mesh.faces[f]
        pts = []
        for a, b in ((0, 1), (1, 2), (2, 0)):
            da, db = tri[f, a], tri[f, b]
            if (da < 0) != (db < 0) and abs(da - db) > 1e-12:
                t = da / (da - db)
                pts.append(mesh.vertices[idx[a]] + t * (mesh.vertices[idx[b]] - mesh.vertices[idx[a]]))
        if len(pts) == 2:
            q = _project(np.array(pts), d, u)
            if np.hypot(*(q[1] - q[0])) > 1e-3:
                segs.append(((round(q[0][0], 2), round(q[0][1], 2)), (round(q[1][0], 2), round(q[1][1], 2))))
    if not segs:
        return None
    lines = unary_union([LineString(sg) for sg in segs])
    faces = [f for f in polygonize(lines) if f.area > 1]
    if not faces:
        return None
    arr = np.array(segs)  # (n, 2, 2)
    inside = []
    for f in faces:
        px, pz = f.representative_point().coords[0]
        z0, z1 = arr[:, 0, 1], arr[:, 1, 1]
        hit = (z0 > pz) != (z1 > pz)
        with np.errstate(divide="ignore", invalid="ignore"):
            xs = arr[hit, 0, 0] + (pz - z0[hit]) * (arr[hit, 1, 0] - arr[hit, 0, 0]) / (z1[hit] - z0[hit])
        if int(np.sum(xs > px)) % 2:
            inside.append(f)
    return unary_union(inside) if inside else None


def _levels(plan: Plan, rules: dict) -> list[tuple[float, str]]:
    out = []
    if plinth(rules):
        out.append((-plinth(rules), f"GROUND  {level_text(-plinth(rules))}"))
    for s in range(storey_count(plan)):
        E = elevation(plan, rules, s)
        out.append((E, f"{storey_name(plan, s).upper()}  FFL {level_text(E)}"))
    top = storey_count(plan) - 1
    rg = roof_geom(plan, rules)
    if rg is not None:  # a pitched roof: its eaves and ridge instead of the top of the walls
        out.append((rg.eave_z, f"EAVES  {level_text(rg.eave_z)}"))
        out.append((rg.top_z, f"RIDGE  {level_text(rg.top_z)}"))
        return out
    out.append((elevation(plan, rules, top) + wall_height(plan, rules, top), f"TOP OF WALLS  {level_text(elevation(plan, rules, top) + wall_height(plan, rules, top))}"))
    return out


def _view(model, plan: Plan, rules: dict, look: str, title: str, cut_at: float | None = None) -> View:
    d, u = LOOK[look]
    faces, cut = [], []
    to_cut: dict[tuple, list] = {}
    dv = np.array([d[0], d[1], 0.0])
    fp = footprint(plan)
    for part in model.parts:
        if part.kind in LEAVE_OUT or not len(part.mesh.faces):
            continue
        if cut_at is None and fp and part.kind in ("element", "rail"):  # an elevation is of the building: site works
            (x0, y0, _), (x1, y1, _) = part.mesh.bounds  # (a compound wall on the plot line) are left out
            if x1 < fp[0] - SITE_MM or x0 > fp[2] + SITE_MM or y1 < fp[1] - SITE_MM or y0 > fp[3] + SITE_MM or \
                    (x1 - x0 > fp[2] - fp[0] + 2 * SITE_MM) or (y1 - y0 > fp[3] - fp[1] + 2 * SITE_MM):
                continue
        mesh = part.mesh
        if cut_at is not None:
            lo, hi = (mesh.bounds @ dv).min(), (mesh.bounds @ dv).max()
            if hi < cut_at - 0.5:
                continue  # all of it is behind the viewer
            if lo < cut_at - 0.5:  # walls are cut together with their tops, which are parts of their own
                key = ("wall", part.storey) if part.kind in ("wall", "wall_cut") else (id(part),)
                to_cut.setdefault(key, ["wall" if key[0] == "wall" else part.kind, []])[1].append(mesh)
        faces += [(dep, poly, kind, (part.rgba, nrm, facets)) for dep, poly, kind, nrm, facets in _faces_toward(mesh, d, u, part.kind, cut_at)]
    for kind, meshes in to_cut.values():
        region = _cut_region(trimesh.util.concatenate(meshes) if len(meshes) > 1 else meshes[0], dv, cut_at, d, u)
        if region is not None:
            cut.append((region, kind))
    if cut:  # what is cut is nearest of all, and hides what is beyond it
        faces += [(-1e9, p, "cut", None) for p, _ in cut]
    v = View(title, look, cut_at is not None)
    v.shade = [f for f in _hide(faces) if f[1] != "cut"]
    if cut_at is None:  # an elevation stops at the ground
        above = box(-1e7, -plinth(rules), 1e7, 1e6)
        v.shade = [(q, k, dep, c) for p, k, dep, c in v.shade for q in polys(p.intersection(above)) if q.area > MIN_AREA]
    v.faces = [(p, k) for p, k, _, _ in v.shade]
    v.cut = [(p, k) for p, k in cut]
    allp = [p for p, _ in v.faces] + [p for p, _ in v.cut]
    if allp:
        x1, _, x2, z2 = unary_union(allp).bounds
        v.u0, v.u1, v.z1 = x1, x2, z2
    v.levels = _levels(plan, rules)
    return v


def section_line(plan: Plan, sec: Section) -> tuple[str, float]:
    """(look, where along the look direction the cut is) for a section."""
    d, _ = LOOK[sec.look]
    at = sec.y if sec.x is None else sec.x
    return sec.look, at * (d[0] + d[1])


def views(plan: Plan, rules: dict, which: list[str]) -> list[View]:
    """which: 'north', 'south', 'east', 'west' (elevations), or a section's id or label."""
    model = build_model3d(plan, rules, None)
    out = []
    for w in which:
        key = w.lower()
        if key == "roof":
            rg = roof_geom(plan, rules)
            if rg is None:
                raise ValueError("the roof is flat: set_roof first for a roof plan")
            x0, _, x1, _ = rg.eaves.bounds
            out.append(View("ROOF PLAN", look="roof", u0=x0, u1=x1))
            continue
        if key in ELEVATIONS:
            out.append(_view(model, plan, rules, ELEVATIONS[key], f"{key.upper()} ELEVATION"))
            continue
        sec = next((s for s in plan.sections if s.id.lower() == key or s.label.lower() == key), None)
        if sec is None:
            raise ValueError(f"no view {w!r}: give north, south, east, west, roof or a section ({', '.join(s.label for s in plan.sections) or 'none yet: add_section'})")
        look, at = section_line(plan, sec)
        out.append(_view(model, plan, rules, look, f"SECTION {sec.label}-{sec.label}", cut_at=at))
    return out


DIMS_ROOM = 40  # paper mm left of each view for its height dimensions


def height_chains(plan: Plan, rules: dict, v: View, x: float):
    """Height dimensions down the left of a view, nearest first: openings (sills and heads of the windows and
    outside doors on the face seen, elevations only), levels (ground, each floor, top) and the overall height."""
    from .dims import Chain, _uniq
    from .elements.geom import geoms, placed
    from .model import Door, OUTSIDE, door_height, window_span

    cfg = rules["dimensions"]
    scale = rules["drawing"]["scale"]
    n = storey_count(plan)
    gl = -plinth(rules)
    top = elevation(plan, rules, n - 1) + wall_height(plan, rules, n - 1)
    high = top
    for s in range(n):
        for g in placed(geoms(plan, rules, s)):
            if g.info["bucket"] in ("line", "area") and g.info.get("z_ref") == "top":
                high = max(high, elevation(plan, rules, s) + max(z1 for _, _, z1 in g.solids) if g.solids else high)
    rg = roof_geom(plan, rules)
    if rg is not None:
        high = max(high, rg.top_z)
    levels = _uniq([gl] + [elevation(plan, rules, s) for s in range(n)] + [top, high])
    rows = []
    if not v.section:
        face = {"N": "S", "S": "N", "E": "W", "W": "E"}[v.look]  # the side of the building this elevation shows
        zs = set(levels)
        for w in plan.windows:
            if w.side.upper() == face and plan.has_room(w.room):
                E = elevation(plan, rules, plan.room(w.room).storey)
                sill, head = window_span(w, rules)
                zs |= {E + sill, E + head}
        for d in plan.doors:
            if isinstance(d, Door) and d.room_b.lower() == OUTSIDE and (d.side or "").upper() == face and plan.has_room(d.room_a):
                E = elevation(plan, rules, plan.room(d.room_a).storey)
                zs |= {E + door_height(d, rules)}
        ops = _uniq(zs)
        if len(ops) > len(levels):
            rows.append(ops)
    rows.append(levels)
    if len(levels) > 2:
        rows.append([levels[0], levels[-1]])
    out = []
    for k, at in enumerate(rows):
        line = x - (cfg["first_offset_mm"] + k * cfg["row_gap_mm"]) * scale
        out.append(Chain("height", 90, at, line, [x] * len(at), "W"))
    return out


SHADOW_RGB = (52, 56, 70)
SHADOW_ALPHA = 0.45  # how much of what's behind a shadow still shows (DXF transparency)
TONE_TINT = 0.18  # how far each material's colour is lifted toward white, for a soft drawing
TONE_DEPTH = 0.22  # the furthest faces this much darker than the nearest


def _square_on(colour, look) -> bool:
    """Whether a face is square to the viewer (a wall, a fascia), not a slope or a face seen at an angle."""
    d, _ = LOOK[look]
    n = colour[1] if colour else (0, 0, 1)
    return -(n[0] * d[0] + n[1] * d[1]) > 0.98


def _sweep(poly: Polygon, dx: float, dz: float):
    """Everything a shape passes over slid by (dx, dz): the shadow of a solid that reaches back that far."""
    from shapely.affinity import translate

    parts = [poly, translate(poly, dx, dz)]
    for ring in [poly.exterior, *poly.interiors]:
        cs = list(ring.coords)
        for a, b in zip(cs, cs[1:]):
            q = Polygon([a, b, (b[0] + dx, b[1] + dz), (a[0] + dx, a[1] + dz)])
            if q.area > 1:
                parts.append(q)
    return unary_union(parts)


def cast_shadows(shade: list[tuple], look: str, ratio: float = 1.0) -> list[Polygon]:
    """Shadows on an elevation by the draughtsman's convention: light from over the viewer's left shoulder at 45°,
    so whatever stands proud of a face by d throws a shadow d to the right and d * ratio down on it: the sweep of
    its outline that far, as the solid behind it (an eave's soffit, a chajja, a window's reveal) reaches back to
    the face. Faces are (polygon, kind, depth, colour) from the viewer. Only faces square to the viewer cast and
    take shadows: a slope has no one depth (its tone shows its light instead)."""
    by_depth: dict[float, list[Polygon]] = {}
    for p, kind, dep, colour in shade:
        if kind != "glass" and _square_on(colour, look):  # glass casts no shadow of its own (its frame and reveals do)
            by_depth.setdefault(round(dep, -1), []).append(p)
    levels = sorted((d, unary_union(ps)) for d, ps in by_depth.items())
    out = []
    for p, kind, dep, colour in shade:
        if not _square_on(colour, look):
            continue
        hits = []
        for d, caster in levels:
            gap = dep - d
            if gap < 15:
                break  # nearer faces only (sorted, so the rest are level with this face or behind it)
            moved = _sweep(caster, gap, -gap * ratio) if caster.geom_type == "Polygon" else \
                unary_union([_sweep(c, gap, -gap * ratio) for c in polys(caster)])
            if moved.bounds[0] > p.bounds[2] or moved.bounds[2] < p.bounds[0] or moved.bounds[1] > p.bounds[3] or moved.bounds[3] < p.bounds[1]:
                continue
            hit = moved.intersection(p)
            if not hit.is_empty and hit.area > MIN_AREA:
                hits.append(hit)
        if hits:
            out += [q for q in polys(unary_union(hits)) if q.area > MIN_AREA]
    return out


def _tone(colour, depth: float, near: float, far: float, look: str, normal=None) -> tuple[int, int, int]:
    """A face's fill: its material's colour lifted toward white, lit by the 45° light over the viewer's left
    shoulder by its angle to it (so a hip's two slopes differ, and a curved wall's facets), and darker the further
    back it is. normal: one facet's, to shade a smooth surface facet by facet."""
    rgba, n = (colour[0], colour[1]) if colour else ((200, 200, 200, 255), (0, 0, 1))
    if normal is not None:
        n = normal
    r, g, b = rgba[:3]
    d, u = LOOK[look]
    lx, ly, lz = -u[0] - d[0], -u[1] - d[1], 1.0  # toward the light: left, behind the viewer, up
    ln = math.sqrt(lx * lx + ly * ly + lz * lz)
    facing = -(n[0] * d[0] + n[1] * d[1])  # a wall square to the viewer: 1
    lit = max(0.0, (n[0] * lx + n[1] * ly + n[2] * lz) / ln)
    ref = 1 / math.sqrt(3)  # a face square to the viewer, in this light
    light = 1.0 if facing > 0.995 else min(1.12, 0.72 + 0.28 * lit / ref)
    lift = [c + (255 - c) * TONE_TINT for c in (r, g, b)]
    k = light * (1.0 - TONE_DEPTH * ((depth - near) / (far - near) if far > near else 0.0))
    return tuple(int(max(0, min(255, c * k))) for c in lift)


def _fill(msp, poly: Polygon, layer: str, rgb, dx: float, alpha: float | None = None) -> None:
    h = msp.add_hatch(color=256, dxfattribs={"layer": layer})
    h.rgb = rgb
    if alpha is not None:
        h.transparency = alpha
    for k, ring in enumerate([poly.exterior, *poly.interiors]):
        h.paths.add_polyline_path([(px + dx, pz) for px, pz in list(ring.coords)[:-1]], is_closed=True, flags=1 if k == 0 else 0)


def build_views_dxf(plan: Plan, rules: dict, which: list[str], style: str = "line"):
    """The views side by side. style 'render': each face filled in its material's colour, darker with depth
    (layer A-ELEV-TONE), with cast shadows (A-ELEV-SHAD), under the line work."""
    from .export import _dimstyle, _draw_chain, _setup_layers

    doc = ezdxf.new("R2018", setup=True, units=units.MM)
    doc.header["$MEASUREMENT"] = 1
    doc.header["$LWDISPLAY"] = 1
    scale = rules["drawing"]["scale"]
    doc.header["$LTSCALE"] = 5 * scale
    msp = doc.modelspace()
    L = _setup_layers(doc, rules)
    text_style = doc.styles.add("PLAN", font=rules["text"]["font"])
    text_style.dxf.height = 0
    _dimstyle(doc, rules)
    lay = {"line": ("A-ELEV", 7, 25), "far": ("A-ELEV-FAR", 8, 13), "glass": ("A-ELEV-GLAZ", 5, 18), "cut": ("A-SECT-CUT", 7, 50),
           "ground": ("A-ELEV-GRND", 7, 70), "level": ("A-ELEV-LEVL", 3, 18),
           "tone": ("A-ELEV-TONE", 9, 0), "shadow": ("A-ELEV-SHAD", 250, 0)}
    for name, color, lw in lay.values():
        doc.layers.add(name, color=color, lineweight=lw)
    th = rules["text"]["title_height_mm"] * scale
    small = 2.0 * scale
    x = 0.0
    for v in views(plan, rules, which):
        dx = x - v.u0
        width = v.u1 - v.u0
        if v.look == "roof":
            draw_roof_plan(msp, plan, rules, roof_geom(plan, rules), dx, L, lay)
            pad = 1500
            x += width + pad * 2 + small * 40 + DIMS_ROOM * scale
            continue
        render = style == "render" and v.shade
        if render:  # tones first, shadows over them, the lines on top
            near = min(dep for _, _, dep, _ in v.shade)
            far = max(dep for _, _, dep, _ in v.shade)
            for poly, kind, dep, colour in v.shade:
                facets = colour[2] if colour and len(colour) > 2 else None
                if kind == "glass":
                    _fill(msp, poly, lay["tone"][0], (150, 178, 200), dx)
                elif facets:  # a curved surface: each facet its own light, under the one outline
                    for fpoly, fn in facets:
                        for q in polys(fpoly.intersection(poly)):
                            if q.area > MIN_AREA:
                                _fill(msp, q, lay["tone"][0], _tone(colour, dep, near, far, v.look, fn), dx)
                else:
                    _fill(msp, poly, lay["tone"][0], _tone(colour, dep, near, far, v.look), dx)
            for poly in cast_shadows(v.shade, v.look):
                _fill(msp, poly, lay["shadow"][0], SHADOW_RGB, dx, SHADOW_ALPHA)
        for poly, kind in v.faces:
            layer = lay["glass"][0] if kind == "glass" else lay["line"][0]
            for ring in [poly.exterior, *poly.interiors]:
                msp.add_lwpolyline([(px + dx, pz) for px, pz in ring.coords], close=True, dxfattribs={"layer": layer})
            if kind == "glass" and not render:
                h = msp.add_hatch(color=254, dxfattribs={"layer": layer})
                for k, ring in enumerate([poly.exterior, *poly.interiors]):
                    h.paths.add_polyline_path([(px + dx, pz) for px, pz in list(ring.coords)[:-1]], is_closed=True, flags=1 if k == 0 else 0)
        for poly, kind in v.cut:
            for p in polys(poly):
                rings = [p.exterior, *p.interiors]
                if kind in CUT_FILLED:
                    h = msp.add_hatch(color=256, dxfattribs={"layer": lay["cut"][0]})
                    h.rgb = (60, 60, 60)
                    for k, ring in enumerate(rings):
                        h.paths.add_polyline_path([(px + dx, pz) for px, pz in list(ring.coords)[:-1]], is_closed=True, flags=1 if k == 0 else 0)
                for ring in rings:
                    msp.add_lwpolyline([(px + dx, pz) for px, pz in ring.coords], close=True, dxfattribs={"layer": lay["cut"][0]})
        pad = 1500
        gz = -plinth(rules)
        msp.add_line((x - pad, gz), (x + width + pad, gz), dxfattribs={"layer": lay["ground"][0]})
        for z, text in v.levels:  # a level mark on the right: a short line, a triangle and the level
            xr = x + width + pad * 0.4
            msp.add_line((x + width + 100, z), (xr + small * 4, z), dxfattribs={"layer": lay["level"][0]})
            tri = small * 0.8
            msp.add_solid([(xr, z), (xr - tri / 2, z + tri), (xr + tri / 2, z + tri)], dxfattribs={"layer": lay["level"][0]})
            mt = msp.add_mtext(text, dxfattribs={"layer": lay["level"][0], "style": "PLAN", "char_height": small})
            mt.set_location((xr + small * 4.5, z), attachment_point=4)
        for c in height_chains(plan, rules, v, x):
            _draw_chain(msp, c, L, rules)
        mt = msp.add_mtext(v.title, dxfattribs={"layer": L["title"], "style": "PLAN", "char_height": th})
        mt.set_location((x, -plinth(rules) - th * 2.5), attachment_point=7)
        mt = msp.add_mtext(f"{plan.name.upper()}   ·   SCALE 1:{scale}", dxfattribs={"layer": L["title"], "style": "PLAN", "char_height": th * 0.45})
        mt.set_location((x, -plinth(rules) - th * 3.2), attachment_point=7)
        x += width + pad * 2 + small * 40 + DIMS_ROOM * scale
    return doc


def render_views_png(plan: Plan, rules: dict, which: list[str], path, dpi: int = 110, style: str = "line"):
    import matplotlib

    matplotlib.use("Agg")
    from ezdxf.addons.drawing import matplotlib as mpl_draw

    from .export import _ensure_fonts

    _ensure_fonts()
    doc = build_views_dxf(plan, rules, which, style)
    mpl_draw.qsave(doc.modelspace(), str(path), bg="#FFFFFF", dpi=dpi, size_inches=(14, 8 if len(which) <= 2 else 6))
    return path
