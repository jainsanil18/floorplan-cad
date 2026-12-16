"""Site rules: setbacks from the plot's edges, and the limits a building bye-law sets on how much can be built:
FSI (floor space index, also called FAR: built-up area of every storey over the plot's area), ground coverage (the
building's footprint over the plot's area) and height. They live in the rules' site section and need a plot
(new_plan with plot sizes)."""

from __future__ import annotations

from shapely.geometry import box
from shapely.ops import unary_union

from .elements.geom import geoms, placed
from .model import Plan, elevation, plinth, storey_count, storey_plan, wall_height

# left and right as seen from the road, standing on the front side and looking at the plot
SIDES_FROM = {"S": ("S", "N", "W", "E"), "N": ("N", "S", "E", "W"), "E": ("E", "W", "S", "N"), "W": ("W", "E", "N", "S")}


def _cfg(rules: dict) -> dict:
    return rules.get("site") or {}


def setback_by_side(rules: dict) -> dict[str, float]:
    """{N/S/E/W: setback mm} from the site rules' front/rear/left/right."""
    c = _cfg(rules)
    sb = c.get("setbacks_mm") or {}
    front = str(c.get("front") or "S").upper()
    f, r, left, right = SIDES_FROM.get(front, SIDES_FROM["S"])
    return {f: float(sb.get("front") or 0), r: float(sb.get("rear") or 0), left: float(sb.get("left") or 0), right: float(sb.get("right") or 0)}


def outline(plan: Plan, rules: dict, s: int | None = None):
    """The outer faces of the walls: of one storey, or of every storey together."""
    ext = rules["walls"]["exterior_mm"]
    rooms = [r for r in plan.rooms if s is None or r.storey == s]
    if not rooms:
        return None
    return unary_union([r.poly() for r in rooms]).buffer(ext / 2, join_style="mitre")


def height(plan: Plan, rules: dict) -> float:
    """Top of the building above the ground outside: the plinth, then the top storey's walls or anything built
    higher (a parapet)."""
    n = storey_count(plan)
    top = elevation(plan, rules, n - 1) + wall_height(plan, rules, n - 1)
    for s in range(n):
        E = elevation(plan, rules, s)
        for g in placed(geoms(plan, rules, s)):
            for _, _, z1 in g.solids:
                top = max(top, E + z1)
    from .roof import roof_geom

    rg = roof_geom(plan, rules)
    if rg is not None:
        top = max(top, rg.top_z)
    return top + plinth(rules)


def summary(plan: Plan, rules: dict) -> dict | None:
    """Plot area, built-up area, FSI, coverage, height and the limits, when the plan has a plot."""
    if not (plan.plot_w and plan.plot_h) or not plan.rooms:
        return None
    c = _cfg(rules)
    plot = plan.plot_w * plan.plot_h / 1e6
    built = sum(o.area for s in range(storey_count(plan)) if (o := outline(storey_plan(plan, s), rules)) is not None) / 1e6
    ground = outline(plan, rules, 0)
    cover = (ground.area / 1e6) / plot * 100 if ground is not None else 0.0
    out = {"plot_m2": round(plot, 2), "built_up_m2": round(built, 2), "fsi": round(built / plot, 2),
           "coverage_pct": round(cover, 1), "height_mm": round(height(plan, rules))}
    limits = {k: c.get(k) for k in ("max_fsi", "max_coverage_pct", "max_height_mm") if c.get(k)}
    sb = {k: v for k, v in setback_by_side(rules).items() if v}
    if limits:
        out["limits"] = limits
    if sb:
        out["setbacks_mm"] = sb
        out["front"] = str(c.get("front") or "S").upper()
    return out


def site_issues(plan: Plan, rules: dict) -> list[tuple[str, str, str, str]]:
    out: list[tuple[str, str, str, str]] = []
    c = _cfg(rules)
    sb = setback_by_side(rules)
    wants = any(sb.values()) or any(c.get(k) for k in ("max_fsi", "max_coverage_pct", "max_height_mm"))
    if not wants or not plan.rooms:
        return out
    if not (plan.plot_w and plan.plot_h):
        out.append(("warning", "site-plot", "plan", "the site rules set setbacks or limits, but the plan has no plot to check them "
                                                    "against; give the plot's size (new_plan plot_w, plot_h)"))
        return out
    W, H = plan.plot_w, plan.plot_h
    shape = outline(plan, rules)
    x1, y1, x2, y2 = shape.bounds
    over = {"S": sb["S"] - y1, "N": y2 - (H - sb["N"]), "W": sb["W"] - x1, "E": x2 - (W - sb["E"])}
    names = dict(zip(SIDES_FROM.get(str(c.get("front") or "S").upper(), SIDES_FROM["S"]), ("front", "rear", "left", "right")))
    buildable = box(sb["W"], sb["S"], W - sb["E"], H - sb["N"])
    if shape.difference(buildable).area > 100:
        for side, by in over.items():
            if by > 1:
                out.append(("error", "site-setback", f"{names[side]} ({side})",
                            f"the building is {by:.0f} mm inside the {names[side]} setback of {sb[side]:.0f} mm; move or shrink it"))
    s = summary(plan, rules)
    if c.get("max_fsi") and s["fsi"] > float(c["max_fsi"]) + 1e-6:
        allowed = float(c["max_fsi"]) * s["plot_m2"]
        out.append(("error", "site-fsi", "plan", f"FSI is {s['fsi']:.2f}, more than the {float(c['max_fsi']):.2f} allowed: "
                                                f"{s['built_up_m2']:.1f} m² built up, {allowed:.1f} m² allowed on this plot"))
    if c.get("max_coverage_pct") and s["coverage_pct"] > float(c["max_coverage_pct"]) + 1e-6:
        out.append(("error", "site-coverage", "plan", f"ground coverage is {s['coverage_pct']:.1f}% of the plot, more than "
                                                     f"the {float(c['max_coverage_pct']):.0f}% allowed"))
    if c.get("max_height_mm") and s["height_mm"] > float(c["max_height_mm"]) + 1:
        out.append(("error", "site-height", "plan", f"the building is {s['height_mm']:.0f} mm high from the ground (plinth and parapets included), more than "
                                                   f"the {float(c['max_height_mm']):.0f} mm allowed"))
    return out
