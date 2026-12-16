"""Sun study: where the sun is at given hours of a day, and the shadow the whole building (walls, roof, chajjas,
balconies, site works) casts on the ground then, drawn as a site plan with one shadow per hour.

The sun's position is NOAA's general solar position formulae (fractional-year series for declination and the
equation of time): good to a fraction of a degree, plenty for shadows. Shadows are the 3D model's sun-facing
triangles projected along the sun's rays onto the ground (finished ground level, below the plinth) and merged.
"""

from __future__ import annotations

import datetime as dt
import logging
import math

import ezdxf
import numpy as np
import shapely
from ezdxf import units
from shapely.geometry import Polygon, box
from shapely.ops import unary_union

from .geometry2d import polys
from .model import Plan, plinth
from .model3d import build_model3d

log = logging.getLogger(__name__)

LEAVE_OUT = {"furniture", "upholstery", "fixture", "plant"}  # indoors: never in the sun
# morning cool to evening warm, each its own hue
HOUR_COLOURS = [(59, 111, 182), (42, 157, 143), (122, 170, 90), (214, 172, 60), (232, 128, 58), (206, 76, 82),
                (150, 86, 170), (90, 90, 150)]
SITE_MM = 1500  # works further than this outside the building (a compound wall on the plot line) cast no shadow here


def sun_position(lat: float, lon: float, when: dt.datetime, utc_offset: float) -> tuple[float, float]:
    """(altitude, azimuth) in degrees: azimuth clockwise from true north. when is the local clock time at
    utc_offset hours from UTC."""
    n = when.timetuple().tm_yday
    hour = when.hour + when.minute / 60 + when.second / 3600
    leap = 366 if (when.year % 4 == 0 and (when.year % 100 != 0 or when.year % 400 == 0)) else 365
    g = 2 * math.pi / leap * (n - 1 + (hour - utc_offset - 12) / 24)
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                       - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    tst = hour * 60 + eqtime + 4 * lon - 60 * utc_offset  # true solar time, minutes
    ha = math.radians(tst / 4 - 180)
    phi = math.radians(lat)
    cos_zen = math.sin(phi) * math.sin(decl) + math.cos(phi) * math.cos(decl) * math.cos(ha)
    alt = 90 - math.degrees(math.acos(max(-1.0, min(1.0, cos_zen))))
    az = math.degrees(math.atan2(math.sin(ha), math.cos(ha) * math.sin(phi) - math.tan(decl) * math.cos(phi))) + 180
    return alt, az % 360


def toward_sun(alt: float, az: float, north_deg: float) -> np.ndarray:
    """Unit vector toward the sun in plan coordinates (x east, y up the drawing, z up). north_deg: where true
    north is, clockwise from the top of the drawing."""
    a, b = math.radians(alt), math.radians(az + north_deg)
    return np.array([math.sin(b) * math.cos(a), math.cos(b) * math.cos(a), math.sin(a)])


def cast(meshes, s: np.ndarray, ground: float):
    """The shadow on the ground (z = ground) of meshes lit along s (toward the sun): the union of their
    sun-facing triangles slid down the rays."""
    out = []
    for m in meshes:
        lit = m.face_normals @ s > 1e-6
        if not lit.any():
            continue
        tri = m.triangles[lit].copy()
        h = np.maximum(tri[:, :, 2] - ground, 0.0)  # below the ground stays where it is
        tri[:, :, 0] -= h * s[0] / s[2]
        tri[:, :, 1] -= h * s[1] / s[2]
        xy = tri[:, :, :2]
        e1, e2 = xy[:, 1] - xy[:, 0], xy[:, 2] - xy[:, 0]
        area = 0.5 * np.abs(e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0])
        xy = xy[area > 1.0]
        if len(xy):
            out.append(shapely.union_all(shapely.polygons(np.concatenate([xy, xy[:, :1]], axis=1))))
    return unary_union(out) if out else Polygon()


def building_ground(plan: Plan, rules: dict):
    """What the building stands on: its ground-floor rooms out to the outer face of the walls."""
    ext = rules["walls"]["exterior_mm"]
    rooms = [r.poly() for r in plan.rooms if r.storey == 0]
    return unary_union(rooms).buffer(ext / 2, join_style=2) if rooms else Polygon()


def _times(times: list[str]) -> list[tuple[int, int]]:
    out = []
    for t in times:
        try:
            hh, mm = (t.strip().split(":") + ["0"])[:2]
            h, m = int(hh), int(mm)
            assert 0 <= h <= 23 and 0 <= m <= 59
        except (ValueError, AssertionError):
            raise ValueError(f"time {t!r}: use 24-hour HH:MM, like 09:00 or 15:30") from None
        out.append((h, m))
    if not out:
        raise ValueError("give at least one time, like ['09:00', '12:00', '15:00']")
    return out


def sun_study(plan: Plan, rules: dict, latitude: float, longitude: float, date: str, times: list[str],
              utc_offset: float | None = None, north_deg: float = 0.0) -> dict:
    """The sun and the building's ground shadow at each time. Returns {"hours": [...], "doc": ezdxf document,
    "clock": what the times mean}. utc_offset None: the times are local mean solar time at that longitude."""
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ValueError("latitude is -90..90 (north positive), longitude -180..180 (east positive)")
    try:
        day = dt.date.fromisoformat(date)
    except ValueError:
        raise ValueError(f"date {date!r}: use YYYY-MM-DD, like 2026-12-21") from None
    if not plan.rooms:
        raise ValueError("the plan has no rooms yet")
    off = longitude / 15 if utc_offset is None else float(utc_offset)
    model = build_model3d(plan, rules)
    ground = -plinth(rules)
    base = building_ground(plan, rules)
    reach = base.buffer(SITE_MM)
    meshes = []
    for p in model.parts:
        if p.kind in LEAVE_OUT or not len(p.mesh.faces):
            continue
        (x0, y0, _), (x1, y1, _) = p.mesh.bounds
        if p.kind in ("element", "rail") and not reach.contains(box(x0, y0, x1, y1)):
            continue  # site works out on the plot: the study is of the building
        meshes.append(p.mesh)
    hours = []
    for h, m in _times(times):
        alt, az = sun_position(latitude, longitude, dt.datetime(day.year, day.month, day.day, h, m), off)
        row = {"time": f"{h:02d}:{m:02d}", "altitude_deg": round(alt, 1), "azimuth_deg": round(az, 1)}
        if alt <= 0.5:
            row.update(shadow_area_m2=None, note="the sun is down")
            hours.append((row, None, None))
            continue
        s = toward_sun(alt, az, north_deg)
        shadow = cast(meshes, s, ground)
        on_ground = shadow.difference(base)
        far = max((math.hypot(x - base.centroid.x, y - base.centroid.y) for q in polys(shadow)
                   for x, y in q.exterior.coords), default=0)
        row.update(shadow_area_m2=round(on_ground.area / 1e6, 1),
                   shadow_length_m=round(max(0.0, far - math.sqrt(base.area / math.pi)) / 1000, 1))
        log.debug("[sun] %s alt %.1f az %.1f shadow %.1f m2", row["time"], alt, az, row["shadow_area_m2"])
        hours.append((row, shadow, s))
    clock = (f"times are local mean solar time at {longitude:.2f}° (noon ≈ the sun at its highest)" if utc_offset is None
             else f"times are clock time at UTC{off:+g}")
    doc = _draw(plan, rules, base, model, hours, latitude, longitude, day, north_deg, clock)
    return {"hours": [r for r, _, _ in hours], "doc": doc, "clock": clock}


def _draw(plan, rules, base, model, hours, lat, lon, day, north_deg, clock):
    """The site plan: the building, then each hour's shadow (translucent, its own colour and layer), a ray toward
    the sun from the building's middle with the time, altitude and azimuth, and a true-north arrow."""
    from .roof import roof_geom

    doc = ezdxf.new("R2018", setup=True)
    doc.units = units.MM
    doc.styles.add("PLAN", font=rules["text"]["font"])
    msp = doc.modelspace()
    for name, colour, lw in (("A-SUN-BLDG", 7, 50), ("A-SUN-ROOF", 8, 18), ("A-SUN-RAYS", 2, 18), ("A-SUN-TEXT", 7, 18)):
        doc.layers.add(name, color=colour, lineweight=lw)
    cx, cy = base.centroid.x, base.centroid.y
    size = max(base.bounds[2] - base.bounds[0], base.bounds[3] - base.bounds[1])
    shown = [shadow for _, shadow, _ in hours if shadow is not None]
    labels = []  # drawn last, over every shadow
    ex = unary_union([base, *shown]).bounds if shown else base.bounds
    th = max(250.0, size / 40, max(ex[2] - ex[0], ex[3] - ex[1]) / 70)  # text to suit the sheet the shadows make
    for k, (row, shadow, s) in enumerate(hours):
        if shadow is None:
            continue
        rgb = HOUR_COLOURS[k % len(HOUR_COLOURS)]
        layer = f"A-SUN-SHAD-{row['time'].replace(':', '')}"
        doc.layers.add(layer, color=8)
        for q in polys(shadow.difference(base)):
            h = msp.add_hatch(dxfattribs={"layer": layer})
            h.rgb = rgb
            h.transparency = 0.55
            for j, ring in enumerate([q.exterior, *q.interiors]):
                h.paths.add_polyline_path(list(ring.coords)[:-1], is_closed=True, flags=1 if j == 0 else 0)
            msp.add_lwpolyline(list(q.exterior.coords), close=True, dxfattribs={"layer": layer, "color": 256})
        hx, hy = -s[0], -s[1]  # the shadow's way: away from the sun
        n = math.hypot(hx, hy) or 1
        reach = max([size * 0.6] + [math.hypot(x - cx, y - cy) for q in polys(shadow) for x, y in q.exterior.coords])
        tip = (cx + hx / n * (reach + th * 0.8), cy + hy / n * (reach + th * 0.8))
        sun = (cx - hx / n * (size * 0.75 + th * 2), cy - hy / n * (size * 0.75 + th * 2))
        ray = msp.add_line((cx, cy), sun, dxfattribs={"layer": "A-SUN-RAYS"})
        ray.rgb = (214, 140, 24)
        disc = msp.add_circle(sun, th * 0.45, dxfattribs={"layer": "A-SUN-RAYS"})
        disc.rgb = (214, 140, 24)
        labels.append((f"{row['time']}  ·  ALT {row['altitude_deg']:.0f}°  ·  AZ {row['azimuth_deg']:.0f}°", "A-SUN-TEXT",
                       None, (sun[0], sun[1] - th * 0.7), 2, 0.5))
        labels.append((f"{row['time']}  {row['shadow_area_m2']} m²", layer, rgb, tip, 5, 0.5))
    for q in polys(base):
        msp.add_lwpolyline(list(q.exterior.coords), close=True, dxfattribs={"layer": "A-SUN-BLDG"})
        h = msp.add_hatch(color=9, dxfattribs={"layer": "A-SUN-BLDG"})
        h.paths.add_polyline_path(list(q.exterior.coords)[:-1], is_closed=True)
    rg = roof_geom(plan, rules)
    if rg is not None:
        msp.add_lwpolyline(list(rg.eaves.exterior.coords), close=True, dxfattribs={"layer": "A-SUN-ROOF", "linetype": "DASHED2"})
        for _, p, q in rg.lines:
            msp.add_line(p, q, dxfattribs={"layer": "A-SUN-ROOF"})
    if plan.plot_w and plan.plot_h:  # the plot, for scale against the shadows
        doc.layers.add("A-SUN-PLOT", color=8, lineweight=25)
        msp.add_lwpolyline([(0, 0), (plan.plot_w, 0), (plan.plot_w, plan.plot_h), (0, plan.plot_h)], close=True,
                           dxfattribs={"layer": "A-SUN-PLOT", "linetype": "DASHDOT"})
    for text, layer, rgb, at, attach, k in labels:
        t = msp.add_mtext(text, dxfattribs={"layer": layer, "style": "PLAN", "char_height": th * k})
        if rgb:
            t.rgb = tuple(int(c * 0.75) for c in rgb)
        t.set_location(at, attachment_point=attach)
    allg = unary_union([base, *shown]) if shown else base
    x0, y0, x1, y1 = allg.bounds
    # true north
    nx, ny = x1 + th * 4, y1 - th * 2
    a = math.radians(north_deg)
    ux, uy = math.sin(a), math.cos(a)
    L = th * 3
    msp.add_line((nx - ux * L / 2, ny - uy * L / 2), (nx + ux * L / 2, ny + uy * L / 2), dxfattribs={"layer": "A-SUN-TEXT"})
    head = msp.add_solid([(nx + ux * L / 2, ny + uy * L / 2), (nx + ux * L / 4 - uy * th * 0.35, ny + uy * L / 4 + ux * th * 0.35),
                          (nx + ux * L / 4 + uy * th * 0.35, ny + uy * L / 4 - ux * th * 0.35)], dxfattribs={"layer": "A-SUN-TEXT"})
    head.dxf.color = 7
    nt = msp.add_mtext("N", dxfattribs={"layer": "A-SUN-TEXT", "style": "PLAN", "char_height": th * 0.7})
    nt.set_location((nx + ux * (L / 2 + th * 0.6), ny + uy * (L / 2 + th * 0.6)), attachment_point=5)
    lat_t = f"{abs(lat):.2f}°{'N' if lat >= 0 else 'S'}  {abs(lon):.2f}°{'E' if lon >= 0 else 'W'}"
    title = msp.add_mtext(f"SUN STUDY  ·  {day.strftime('%d %b %Y').upper()}", dxfattribs={"layer": "A-SUN-TEXT", "style": "PLAN", "char_height": th * 1.1})
    title.set_location((x0, y0 - th * 3), attachment_point=1)
    sub = msp.add_mtext(f"{plan.name.upper()}  ·  {lat_t}  ·  {clock.upper()}",
                        dxfattribs={"layer": "A-SUN-TEXT", "style": "PLAN", "char_height": th * 0.45})
    sub.set_location((x0, y0 - th * 4.6), attachment_point=1)
    return doc


def render_png(doc, path, dpi: int = 110):
    import matplotlib

    matplotlib.use("Agg")
    from ezdxf.addons.drawing import matplotlib as mpl_draw

    from .export import _ensure_fonts

    _ensure_fonts()
    mpl_draw.qsave(doc.modelspace(), str(path), bg="#FFFFFF", dpi=dpi, size_inches=(12, 10))
    return path
