"""IFC4 (BIM) export: real IfcWall, IfcDoor, IfcWindow, IfcSpace, IfcSlab, IfcStair and furniture objects.

Opens in Revit, ArchiCAD, BlenderBIM/Bonsai, and free viewers such as BIMvision or xBIM.
Walls carry IfcOpeningElement voids that the doors and windows fill, so the BIM tool cuts them.
Spaces carry their names, room types and clear floor areas. Each storey is an IfcBuildingStorey
at its elevation; upper floor slabs have voids where stairs come up through them.
"""

from __future__ import annotations

import math
from pathlib import Path

import ifcopenshell
import ifcopenshell.api as api
import ifcopenshell.api.aggregate
import ifcopenshell.api.context
import ifcopenshell.api.feature
import ifcopenshell.api.geometry
import ifcopenshell.api.project
import ifcopenshell.api.pset
import ifcopenshell.api.root
import ifcopenshell.api.spatial
import ifcopenshell.api.style
import ifcopenshell.api.unit  # noqa: F401  (loads api.unit)
import numpy as np
from ifcopenshell.util.shape_builder import ShapeBuilder
from shapely.ops import unary_union

from . import materials as MAT
from .geometry2d import polys, seg_at, wall_geometry
from .lines import frame
from .roof import roof_geom, roof_meshes
from .model import (
    Door, Plan, Window, clear_area_m2, clear_poly, clear_rect, door_height, elevation, room_type_rules, storey_count, storey_name,
    storey_plan, wall_height, wall_thickness, window_span,
)
from .elements.geom import element_voids, geoms, placed
from .elements.point import grid_lines, grid_ref
from .furniture import all_kinds, plan_solids
from .stairs import TREAD_MM, stair_geoms

M = 0.001  # the IFC file works in metres


def _placement(orient: str, along: float, coord: float, z: float, angle: float = 0.0) -> np.ndarray:
    """Local x runs along the wall (east for 'H' walls, north for 'V' walls, at its angle for 'A' walls)."""
    m = np.eye(4)
    if orient == "H":
        m[:3, 3] = (along * M, coord * M, z * M)
    elif orient == "V":
        m[:3, 0] = (0, 1, 0)
        m[:3, 1] = (-1, 0, 0)
        m[:3, 3] = (coord * M, along * M, z * M)
    else:
        (ux, uy), (nx, ny) = frame("A", angle)
        m[:3, 0] = (ux, uy, 0)
        m[:3, 1] = (nx, ny, 0)
        m[:3, 3] = ((along * ux + coord * nx) * M, (along * uy + coord * ny) * M, z * M)
    return m


def export_ifc(plan: Plan, rules: dict, path: str | Path) -> Path:
    m3 = rules["model3d"]
    ext = rules["walls"]["exterior_mm"]
    col = m3["colors"]

    f = api.project.create_file(version="IFC4")
    project = api.root.create_entity(f, ifc_class="IfcProject", name=plan.name)
    api.unit.assign_unit(f, units=[
        api.unit.add_si_unit(f, unit_type="LENGTHUNIT"),
        api.unit.add_si_unit(f, unit_type="AREAUNIT"),
        api.unit.add_si_unit(f, unit_type="VOLUMEUNIT"),
    ])
    model = api.context.add_context(f, context_type="Model")
    body = api.context.add_context(f, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW", parent=model)

    site = api.root.create_entity(f, ifc_class="IfcSite", name="Site")
    building = api.root.create_entity(f, ifc_class="IfcBuilding", name=plan.name)
    api.aggregate.assign_object(f, products=[site], relating_object=project)
    api.aggregate.assign_object(f, products=[building], relating_object=site)
    builder = ShapeBuilder(f)

    styles: dict[tuple, object] = {}

    def style_for(name: str, color) -> object:
        key = (name, tuple(color))
        if key not in styles:
            s = api.style.add_style(f, name=name)
            attrs = {"SurfaceColour": {"Name": None, "Red": color[0] / 255, "Green": color[1] / 255, "Blue": color[2] / 255}}
            if len(color) > 3:
                attrs["Transparency"] = 1 - color[3] / 255
            api.style.add_surface_style(f, style=s, ifc_class="IfcSurfaceStyleShading", attributes=attrs)
            styles[key] = s
        return styles[key]

    def boxed(product, length, height, thickness, offset, matrix, style):
        rep = api.geometry.add_wall_representation(f, context=body, length=length * M, height=height * M, thickness=thickness * M, offset=offset * M)
        api.geometry.assign_representation(f, product=product, representation=rep)
        api.geometry.edit_object_placement(f, product=product, matrix=matrix, is_si=True)
        if style is not None:
            api.style.assign_representation_styles(f, shape_representation=rep, styles=[style])
        return rep

    wall_style = style_for("Wall", col["wall"])
    door_style = style_for("Door", col["door"])
    glass_style = style_for("Glass", col["glass"])
    n = storey_count(plan)
    grid = grid_lines(plan, rules)
    for st in range(n):
        sub = storey_plan(plan, st)
        if not sub.rooms:
            continue
        E, H = elevation(plan, rules, st), wall_height(plan, rules, st)
        prefix = f"{storey_name(plan, st)}: " if n > 1 else ""
        storey = api.root.create_entity(f, ifc_class="IfcBuildingStorey", name=storey_name(plan, st))
        storey.Elevation = E * M
        api.aggregate.assign_object(f, products=[storey], relating_object=building)
        api.geometry.edit_object_placement(f, product=storey, matrix=_placement("H", 0, 0, E), is_si=True)
        geo = wall_geometry(sub, rules)


        # --- walls: one IfcWall per wall run, ends extended to close the corners
        ifc_walls = {}
        for i, s in enumerate(geo.segs):
            t = wall_thickness(s, rules, sub)
            name = f"{'Exterior' if s.exterior else 'Interior'} wall {i + 1} ({' / '.join(s.rooms)})"
            w = api.root.create_entity(f, ifc_class="IfcWall", name=name, predefined_type="SOLIDWALL" if s.exterior else "PARTITIONING")
            boxed(w, s.end - s.start + t, H, t, -t / 2, _placement(s.orient, s.start - t / 2, s.coord, E, s.angle), wall_style)
            api.spatial.assign_container(f, products=[w], relating_structure=storey)
            pset = api.pset.add_pset(f, product=w, name="Pset_WallCommon")
            api.pset.edit_pset(f, pset=pset, properties={"IsExternal": s.exterior, "LoadBearing": s.exterior})
            ifc_walls[id(s)] = (w, t)

        # --- openings, filled by doors and windows
        for o in geo.openings:
            s = seg_at(geo.segs, o.orient, o.coord, (o.start + o.end) / 2, o.angle)
            if s is None:
                continue
            wall, t = ifc_walls[id(s)]
            width = o.end - o.start
            is_window = isinstance(o.item, Window)
            if is_window:
                z0, head = window_span(o.item, rules)
                h = head - z0
            else:
                z0, h = 0, door_height(o.item, rules)

            opening = api.root.create_entity(f, ifc_class="IfcOpeningElement", name=f"Opening {o.id}")
            boxed(opening, width, h, t + 20, -(t + 20) / 2, _placement(o.orient, o.start, o.coord, E + z0, o.angle), None)
            api.feature.add_feature(f, feature=opening, element=wall)

            if isinstance(o.item, Door) and o.item.kind == "opening":
                continue
            cls = "IfcWindow" if is_window else "IfcDoor"
            label = f"Window {o.id} ({o.item.room})" if is_window else f"Door {o.id} ({o.item.room_a} - {o.item.room_b})"
            if o.pieces > 1:  # a window round a curved wall: one straight pane per facet
                label += f" pane {o.piece + 1} of {o.pieces}"
            el = api.root.create_entity(f, ifc_class=cls, name=label)
            thick = 12 if is_window else 40
            boxed(el, width, h, thick, -thick / 2, _placement(o.orient, o.start, o.coord, E + z0, o.angle), glass_style if is_window else door_style)
            el.OverallWidth = width * M
            el.OverallHeight = h * M
            try:  # IFC4: how it opens
                if is_window:
                    el.PartitioningType = "DOUBLE_PANEL_VERTICAL" if o.item.style == "sliding" or width > 900 else "SINGLE_PANEL"
                    el.PredefinedType = "WINDOW"
                else:
                    el.OperationType = {"double": "DOUBLE_DOOR_SINGLE_SWING", "french": "DOUBLE_DOOR_SINGLE_SWING",
                                        "sliding": "SLIDING_TO_LEFT"}.get(o.item.style, "SINGLE_SWING_LEFT")
                    el.PredefinedType = "DOOR"
            except (AttributeError, TypeError, ValueError):
                pass
            api.spatial.assign_container(f, products=[el], relating_structure=storey)
            api.feature.add_filling(f, opening=opening, element=el)

        # --- spaces (rooms), with name, type and clear floor area
        for r in sub.rooms:
            x1, y1, x2, y2 = clear_rect(plan, r, rules)
            fill = room_type_rules(rules, r.type).get("fill", [230, 230, 230])
            sp = api.root.create_entity(f, ifc_class="IfcSpace", name=r.name)
            sp.LongName = r.type.title()
            shape = clear_poly(plan, r, rules) if r.parts or r.outline else None
            if shape is not None and shape.geom_type == "Polygon":  # an L- or T-shaped room, or any outline: its own, extruded
                rep = api.geometry.add_slab_representation(f, context=body, depth=H * M,
                                                            polyline=[(x * M, y * M) for x, y in list(shape.exterior.coords)[:-1]])
                api.geometry.assign_representation(f, product=sp, representation=rep)
                api.geometry.edit_object_placement(f, product=sp, matrix=_placement("H", 0, 0, E), is_si=True)
                api.style.assign_representation_styles(f, shape_representation=rep, styles=[style_for(f"Space {r.type}", list(fill) + [90])])
            else:
                boxed(sp, x2 - x1, H, y2 - y1, 0, _placement("H", x1, y1, E), style_for(f"Space {r.type}", list(fill) + [90]))
            api.aggregate.assign_object(f, products=[sp], relating_object=storey)
            area = clear_area_m2(plan, r, rules)
            qto = api.pset.add_qto(f, product=sp, name="Qto_SpaceBaseQuantities")
            api.pset.edit_qto(f, qto=qto, properties={"NetFloorArea": round(area, 3), "Height": H * M})

        # --- floor slab under this storey, with a void for each stair coming up from below
        outline = unary_union([r.poly() for r in sub.rooms]).buffer(ext / 2, join_style="mitre")
        for k, poly in enumerate(polys(outline)):
            slab = api.root.create_entity(f, ifc_class="IfcSlab", name=f"{prefix}Floor slab{f' {k + 1}' if k else ''}",
                                          predefined_type="BASESLAB" if st == 0 else "FLOOR")
            rep = api.geometry.add_slab_representation(f, context=body, depth=m3["slab_mm"] * M,
                                                        polyline=[(x * M, y * M) for x, y in list(poly.exterior.coords)[:-1]])
            api.geometry.assign_representation(f, product=slab, representation=rep)
            api.geometry.edit_object_placement(f, product=slab, matrix=_placement("H", 0, 0, E - m3["slab_mm"]), is_si=True)
            api.style.assign_representation_styles(f, shape_representation=rep, styles=[style_for("Slab", col["slab"])])
            api.spatial.assign_container(f, products=[slab], relating_structure=storey)
            for k2, hole_poly in enumerate(element_voids(plan, rules, st)):  # shafts from the storeys below
                for pc in polys(hole_poly.intersection(poly)):
                    x1, y1, x2, y2 = pc.bounds
                    hole = api.root.create_entity(f, ifc_class="IfcOpeningElement", name=f"Shaft opening {k2 + 1}")
                    boxed(hole, x2 - x1, m3["slab_mm"] + 20, y2 - y1, 0, _placement("H", x1, y1, E - m3["slab_mm"] - 10), None)
                    api.feature.add_feature(f, feature=hole, element=slab)
            for g in stair_geoms(plan, rules):
                if g.storey != st - 1 or not g.footprint.intersects(poly):
                    continue
                for j, piece in enumerate(g.pieces):
                    x1, y1, x2, y2 = piece.bounds
                    hole = api.root.create_entity(f, ifc_class="IfcOpeningElement", name=f"Stairwell {g.stair.id}.{j + 1}")
                    if abs(piece.area - (x2 - x1) * (y2 - y1)) < 1:
                        boxed(hole, x2 - x1, m3["slab_mm"] + 20, y2 - y1, 0, _placement("H", x1, y1, E - m3["slab_mm"] - 10), None)
                    else:  # a round stairwell (a spiral): its own outline
                        for pc in polys(piece):
                            pts = [(x * M, y * M) for x, y in list(pc.exterior.coords)[:-1]]
                            solid = builder.extrude(builder.profile(builder.polyline(pts, closed=True)), (m3["slab_mm"] + 20) * M,
                                                    position=(0.0, 0.0, (E - m3["slab_mm"] - 10) * M))
                            api.geometry.assign_representation(f, product=hole, representation=builder.get_representation(body, [solid]))
                            api.geometry.edit_object_placement(f, product=hole, matrix=np.eye(4), is_si=True)
                    api.feature.add_feature(f, feature=hole, element=slab)
                gz = (E + rules["stairs"].get("guard_mm", 1000)) * M
                items = []
                for (ax, ay), (bx, by) in g.guard():
                    items.append(builder.create_swept_disk_solid(builder.polyline([(ax * M, ay * M, gz), (bx * M, by * M, gz)]), 0.022))
                    n = max(1, round(math.hypot(bx - ax, by - ay) / 120))
                    for k in range(n + 1):
                        x, y = (ax + (bx - ax) * k / n) * M, (ay + (by - ay) * k / n) * M
                        items.append(builder.create_swept_disk_solid(builder.polyline([(x, y, E * M), (x, y, gz)]), 0.01))
                if items:
                    guard = api.root.create_entity(f, ifc_class="IfcRailing", name=f"Guard rail {g.stair.id}", predefined_type="GUARDRAIL")
                    rep = builder.get_representation(body, items)
                    api.geometry.assign_representation(f, product=guard, representation=rep)
                    api.geometry.edit_object_placement(f, product=guard, matrix=np.eye(4), is_si=True)
                    api.style.assign_representation_styles(f, shape_representation=rep, styles=[style_for("Rail", col.get("rail", [70, 70, 70]))])
                    api.spatial.assign_container(f, products=[guard], relating_structure=storey)

        # --- furniture (IfcFurniture) and fixtures (IfcSanitaryTerminal, IfcElectricAppliance)
        for fu in sub.furniture:
            if not sub.has_room(fu.room):
                continue
            items, colour = [], None
            for poly, z0, z1, slot, own in plan_solids(sub, rules, fu):
                for p in polys(poly):
                    pts = [(x * M, y * M) for x, y in list(p.exterior.coords)[:-1]]
                    items.append(builder.extrude(builder.profile(builder.polyline(pts, closed=True)), (z1 - z0) * M,
                                                 position=(0.0, 0.0, (E + z0) * M)))
                colour = colour or (list(MAT.base_color(rules, own)) if own else None) or col.get({"upholstery": "upholstery", "fixtures": "fixture"}.get(slot, "furniture"))
            if not items:
                continue
            cls, ptype = "IfcFurniture", "NOTDEFINED"
            if fu.kind in ("wc", "basin", "shower", "bathtub"):
                cls, ptype = "IfcSanitaryTerminal", {"wc": "TOILETPAN", "basin": "WASHHANDBASIN", "shower": "SHOWER", "bathtub": "BATH"}[fu.kind]
            elif fu.kind in ("fridge", "washing_machine"):
                cls, ptype = "IfcElectricAppliance", {"fridge": "FRIDGE_FREEZER", "washing_machine": "WASHINGMACHINE"}[fu.kind]
            elif fu.kind in ("bed", "single_bed", "sofa", "armchair", "chair", "desk", "table", "dining_table", "coffee_table"):
                ptype = {"bed": "BED", "single_bed": "BED", "sofa": "SOFA", "armchair": "CHAIR", "chair": "CHAIR",
                         "desk": "DESK"}.get(fu.kind, "TABLE")
            elif fu.kind in ("wardrobe", "storage", "tv_unit", "counter"):
                ptype = "SHELF" if fu.kind in ("storage", "tv_unit") else "NOTDEFINED"
            el = api.root.create_entity(f, ifc_class=cls, name=f"{prefix}{fu.label or all_kinds(rules).get(fu.kind, {}).get('label', fu.kind)} {fu.id} ({fu.room})",
                                        predefined_type=ptype)
            rep = builder.get_representation(body, items)
            api.geometry.assign_representation(f, product=el, representation=rep)
            api.geometry.edit_object_placement(f, product=el, matrix=np.eye(4), is_si=True)
            api.style.assign_representation_styles(f, shape_representation=rep, styles=[style_for(cls, colour or [176, 138, 98])])
            api.spatial.assign_container(f, products=[el], relating_structure=storey)

        # --- elements: each its kind's IFC class, built from its solids (symbols and kinds with ifc 'none' are left out)
        for g in placed(geoms(plan, rules, st)):
            info, el = g.info, g.el
            own = MAT.own(rules, el.material, info.get("material"))
            cls = info["ifc"]
            if cls == "none" or not (g.solids or g.meshes):
                continue
            items = []
            for m in g.meshes:  # a ramp: its sloping solid as a face set
                items.append(builder.mesh([(float(x) * M, float(y) * M, float(E + z) * M) for x, y, z in m.vertices],
                                          [[int(i) for i in fc] for fc in m.faces]))
            for poly, z0, z1 in g.solids:
                for pc in polys(poly):
                    pts = [(x * M, y * M) for x, y in list(pc.exterior.coords)[:-1]]
                    items.append(builder.extrude(builder.profile(builder.polyline(pts, closed=True)), (z1 - z0) * M,
                                                 position=(0.0, 0.0, (E + z0) * M)))
            if not items:
                continue
            ref = grid_ref(el, grid) if info["bucket"] == "point" else None
            elem = api.root.create_entity(f, ifc_class=cls, name=f"{prefix}{info['label']} {el.id}" + (f" ({ref})" if ref else ""))
            ptype = {"IfcColumn": "COLUMN", "IfcBeam": "BEAM", "IfcRailing": "GUARDRAIL", "IfcShadingDevice": "AWNING",
                     "IfcSlab": "ROOF" if info.get("z_ref") == "top" else "FLOOR", "IfcWall": "PARAPET" if info.get("z_ref") == "top" else "STANDARD",
                     "IfcMember": "POST", "IfcRamp": "STRAIGHT_RUN_RAMP", "IfcTransportElement": "ELEVATOR"}.get(cls)
            if ptype:
                try:
                    elem.PredefinedType = ptype
                except (AttributeError, TypeError, ValueError):
                    pass
            rep = builder.get_representation(body, items)
            api.geometry.assign_representation(f, product=elem, representation=rep)
            api.geometry.edit_object_placement(f, product=elem, matrix=np.eye(4), is_si=True)
            api.style.assign_representation_styles(f, shape_representation=rep, styles=[
                style_for(f"{info['label']} {own}" if own else info["label"], list(MAT.base_color(rules, own)) if own else info.get("color") or col.get("column", col["wall"]))])
            api.spatial.assign_container(f, products=[elem], relating_structure=storey)
            if el.label:
                elem.Description = el.label

        # --- stairs that start on this storey: IfcStair made of flights and landings
        for g in stair_geoms(plan, rules):
            if g.storey != st:
                continue
            stair = api.root.create_entity(f, ifc_class="IfcStair", name=f"Stair {g.stair.id} ({g.stair.room})",
                                           predefined_type="SPIRAL_STAIR" if g.solid == "treads" else
                                           {"straight": "STRAIGHT_RUN_STAIR", "L": "QUARTER_WINDING_STAIR" if g.solid == "steps" else "QUARTER_TURN_STAIR",
                                            "U": "HALF_WINDING_STAIR" if g.solid == "steps" else "HALF_TURN_STAIR"}[g.stair.shape])
            api.geometry.edit_object_placement(f, product=stair, matrix=_placement("H", 0, 0, E), is_si=True)
            api.spatial.assign_container(f, products=[stair], relating_structure=storey)
            pset = api.pset.add_pset(f, product=stair, name="Pset_StairCommon")
            api.pset.edit_pset(f, pset=pset, properties={"NumberOfRiser": g.risers, "NumberOfTreads": g.risers - 1,
                                                         "RiserHeight": round(g.riser * M, 4), "TreadLength": g.tread * M})
            groups, run = [], []
            for step in g.steps:
                if step.landing:
                    groups += [("flight", run), ("landing", [step])]
                    run = []
                else:
                    run.append(step)
            groups.append(("flight", run))
            parts = []
            for kind, steps in groups:
                if not steps:
                    continue
                items = []
                for step in steps:
                    pts = [(x * M, y * M) for x, y in list(step.poly.exterior.coords)[:-1]]
                    if g.solid == "treads":  # a spiral's treads are plates on its column
                        items.append(builder.extrude(builder.profile(builder.polyline(pts, closed=True)), TREAD_MM * M,
                                                     position=(0.0, 0.0, (E + step.z - TREAD_MM) * M)))
                    else:
                        items.append(builder.extrude(builder.profile(builder.polyline(pts, closed=True)), step.z * M, position=(0.0, 0.0, E * M)))
                if kind == "flight":
                    el = api.root.create_entity(f, ifc_class="IfcStairFlight", name=f"Flight {len([p for p in parts if p.is_a('IfcStairFlight')]) + 1}",
                                                predefined_type="STRAIGHT")
                    el.NumberOfRisers = len(steps) + 1
                    el.NumberOfTreads = len(steps)
                    el.RiserHeight = round(g.riser * M, 4)
                    el.TreadLength = g.tread * M
                else:
                    el = api.root.create_entity(f, ifc_class="IfcSlab", name="Landing", predefined_type="LANDING")
                rep = builder.get_representation(body, items)
                api.geometry.assign_representation(f, product=el, representation=rep)
                api.geometry.edit_object_placement(f, product=el, matrix=np.eye(4), is_si=True)
                api.style.assign_representation_styles(f, shape_representation=rep, styles=[style_for("Stair", col.get("stair", [214, 208, 196]))])
                parts.append(el)
            rails = []
            for (x0, y0, z0), (x1, y1, z1) in g.rails:
                curve = builder.polyline([(x0 * M, y0 * M, (E + z0) * M), (x1 * M, y1 * M, (E + z1) * M)])
                rails.append(builder.create_swept_disk_solid(curve, 0.022))
            for (x, y, zb, zt), radius in [(b, 0.01) for b in g.balusters()] + [(p, 0.035) for p in g.newels()]:
                rails.append(builder.create_swept_disk_solid(builder.polyline([(x * M, y * M, (E + zb) * M), (x * M, y * M, (E + zt) * M)]), radius))
            if rails:
                rail = api.root.create_entity(f, ifc_class="IfcRailing", name="Handrail", predefined_type="HANDRAIL")
                rep = builder.get_representation(body, rails)
                api.geometry.assign_representation(f, product=rail, representation=rep)
                api.geometry.edit_object_placement(f, product=rail, matrix=np.eye(4), is_si=True)
                api.style.assign_representation_styles(f, shape_representation=rep, styles=[style_for("Rail", col.get("rail", [70, 70, 70]))])
                parts.append(rail)
            api.aggregate.assign_object(f, products=parts, relating_object=stair)

    # --- the pitched roof: an IfcRoof made of one IfcSlab (ROOF) per sloping face, and the gable walls under it
    rg = roof_geom(plan, rules)
    if rg is not None and plan.rooms:
        rm = roof_meshes(rg)
        roof = api.root.create_entity(f, ifc_class="IfcRoof", name=f"{rg.kind.title()} roof, {rg.pitch:g}°",
                                      predefined_type={"gable": "GABLE_ROOF", "hip": "HIP_ROOF", "shed": "SHED_ROOF"}.get(rg.kind, "NOTDEFINED"))
        api.spatial.assign_container(f, products=[roof], relating_structure=storey)
        slabs = []
        for k, m in enumerate(rm["roof"]):
            item = builder.mesh([(float(x) * M, float(y) * M, float(z) * M) for x, y, z in m.vertices], [[int(i) for i in fc] for fc in m.faces])
            sl = api.root.create_entity(f, ifc_class="IfcSlab", name=f"Roof face {k + 1}", predefined_type="ROOF")
            rep = builder.get_representation(body, [item])
            api.geometry.assign_representation(f, product=sl, representation=rep)
            api.geometry.edit_object_placement(f, product=sl, matrix=np.eye(4), is_si=True)
            api.style.assign_representation_styles(f, shape_representation=rep, styles=[style_for("Roof", col.get("roof", [158, 82, 62]))])
            slabs.append(sl)
        if slabs:
            api.aggregate.assign_object(f, products=slabs, relating_object=roof)
        for k, m in enumerate(rm["gable"]):
            item = builder.mesh([(float(x) * M, float(y) * M, float(z) * M) for x, y, z in m.vertices], [[int(i) for i in fc] for fc in m.faces])
            w = api.root.create_entity(f, ifc_class="IfcWall", name=f"Gable wall {k + 1}", predefined_type="SOLIDWALL")
            rep = builder.get_representation(body, [item])
            api.geometry.assign_representation(f, product=w, representation=rep)
            api.geometry.edit_object_placement(f, product=w, matrix=np.eye(4), is_si=True)
            api.style.assign_representation_styles(f, shape_representation=rep, styles=[wall_style] if wall_style else [])
            api.spatial.assign_container(f, products=[w], relating_structure=storey)

    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    f.write(str(out))
    return out
