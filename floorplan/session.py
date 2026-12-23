"""One open plan and the edits allowed on it. The MCP server, the CLI and any future UI share this."""

from __future__ import annotations

import math

import os
import re
import webbrowser
from pathlib import Path

import yaml
from shapely.geometry import Point

from .export import export_dwg, export_dxf, render_png
from .ifc_export import export_ifc
from .model3d import build_model3d
from .render3d import VIEWS, export_glb
from .render3d import render_png as render_png_3d
from .viewer import export_html
from . import elements as EL
from .site import summary as site_summary
from . import furniture as FU
from . import materials as MAT
from .roof import roof_geom
from .model import (
    DOOR_STYLES, OUTSIDE, SIDES, WINDOW_STYLES, Dimension, Door, Element, Furniture, Plan, Room, Section, Stair, Storey, Window, clear_area_m2, clear_size,
    clear_poly, door_height, elevation, floor_to_floor, storey_count, storey_name, storey_plan, window_span,
)
from .stairs import SHAPES, stair_geom
from .paths import default_workdir  # noqa: F401 - default_workdir is re-exported
from .rules import load_rules
from .rules import stamp as rules_stamp
from .validate import door_default_width, summarize, validate


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "plan"


class PlanSession:
    def __init__(self, workdir: str | Path | None = None, rules_file: str | None = None):
        self.workdir = Path(workdir or os.environ.get("FLOORPLAN_WORKDIR") or default_workdir())
        self.rules_file = rules_file
        self.rules = load_rules(rules_file)
        self._rules_stamp = self._stamp()
        self.plan = Plan()
        self.path: Path | None = None
        self._plan_stamp: int | None = None  # the plan file's time when it was last read or written here

    @staticmethod
    def _stamp() -> tuple:
        return rules_stamp()

    def _here(self, path: str | Path) -> Path:
        """A path as given: relative ones are in the plans folder (not wherever the program was started)."""
        p = Path(path).expanduser()
        return p if p.is_absolute() else self.workdir / p

    def refresh_rules(self) -> None:
        """Pick up changes made in the Studio (or by hand) to the user's rules file since the last call."""
        stamp = self._stamp()
        if stamp != self._rules_stamp:
            self.rules = load_rules(self.rules_file)
            self._rules_stamp = stamp

    def refresh_plan(self) -> None:
        """Pick up what was moved by hand in the app (or saved by another program) since the last call: without this
        the next edit would save this session's older copy over it."""
        try:
            now = self.path.stat().st_mtime_ns if self.path else None
            if now is not None and self._plan_stamp is not None and now != self._plan_stamp:
                self.plan, self._plan_stamp = Plan.load(self.path), now
        except (OSError, ValueError, KeyError, TypeError):
            pass  # gone or broken: keep the copy in hand

    def _saved(self) -> None:
        self._plan_stamp = self.path.stat().st_mtime_ns

    # ---- plan lifecycle -------------------------------------------------------
    def new_plan(self, name: str, plot_w: float | None = None, plot_h: float | None = None, rules_file: str | None = None) -> dict:
        if rules_file:
            self.rules_file = rules_file
        self.rules = load_rules(self.rules_file)
        self.plan = Plan(name=name, plot_w=plot_w, plot_h=plot_h)
        self.path = self.workdir / f"{_slug(name)}.json"
        self._autosave()
        return {"created": name, "saved_to": str(self.path), "rules_file": self.rules_file or "built-in defaults"}

    def open_plan(self, path: str) -> dict:
        p = self._here(path)
        if not p.exists() and not Path(path).is_absolute():  # a file name only: find it in the plans folder
            hits = [h for h in self.workdir.rglob(Path(path).name) if ".cache" not in h.parts and "Studio" not in h.parts][:2]
            if len(hits) == 1:
                p = hits[0]
        if p.suffix.lower() == ".dxf":
            return self.import_dxf(str(p))
        self.plan = Plan.load(p)
        self.path = p
        self._saved()
        return self.describe()

    def import_dxf(self, path: str, layer: str | None = None, units: str | None = None, walls: str = "auto",
                   split_storeys: bool = False, name: str | None = None, method: str = "auto", picture: bool = True) -> dict:
        """Start a new plan from a DXF drawing: rooms, and for drawings whose walls are lines also doors,
        windows and the staircase. picture: also draw the original with the rooms found on top."""
        from .importer import drawing_picture, import_dxf

        path = str(self._here(path))

        self.plan, report = import_dxf(path, self.rules, layer=layer, units=units, walls=walls, split_storeys=split_storeys,
                                       name=name, method=method)
        self.path = self.workdir / f"{_slug(self.plan.name)}.json"
        self._autosave()
        if picture:
            try:
                report["drawing_picture"] = str(drawing_picture(path, self.workdir / f"{_slug(self.plan.name)}-drawing.png", self.plan, report))
            except Exception as e:  # noqa: BLE001 - the picture is a help, never a reason to fail the import
                report["drawing_picture_error"] = str(e)
        s = self.check()
        report["saved_to"] = str(self.path)
        report["check"] = {"errors": s["error_count"], "warnings": s["warning_count"], "first_errors": [f"[{e['rule']}] {e['where']}: {e['message']}" for e in s["errors"][:8]]}
        return report

    def save_plan(self, path: str | None = None) -> dict:
        if path:
            self.path = self._here(path)
        self.path = self.path or self.workdir / f"{_slug(self.plan.name)}.json"
        self.plan.save(self.path)
        self._saved()
        return {"saved_to": str(self.path)}

    def _autosave(self) -> None:
        if self.path is None:
            self.path = self.workdir / f"{_slug(self.plan.name)}.json"
        self.plan.save(self.path)
        self._saved()

    def _after_edit(self, changed: str) -> dict:
        self._autosave()
        s = summarize(validate(self.plan, self.rules))
        return {
            "changed": changed,
            "plan_ok": s["ok"],
            "errors": s["error_count"],
            "warnings": s["warning_count"],
            "first_errors": [f"[{e['rule']}] {e['where']}: {e['message']}" for e in s["errors"][:5]],
        }

    # ---- reading --------------------------------------------------------------
    def rules_text(self) -> str:
        return yaml.safe_dump(self.rules, sort_keys=False, allow_unicode=True)

    def describe(self) -> dict:
        p, R = self.plan, self.rules
        grid = EL.grid_lines(p, R)
        rooms = []
        for r in p.rooms:
            w, d = clear_size(p, r, R)
            rooms.append({
                "name": r.name, "type": r.type, "storey": storey_name(p, r.storey),
                "centreline": {"x": r.x, "y": r.y, "width": r.w, "depth": r.h, "x2": r.x2, "y2": r.y2},
                **({"parts": [{"part": i + 1, "x": q[0], "y": q[1], "width": q[2], "depth": q[3]} for i, q in enumerate(r.parts)]}
                   if r.parts else {}),
                **({"outline": r.outline, "walls": [{"edge": f"edge:{k}", "from": r.outline[k][:2], "to": r.outline[(k + 1) % len(r.outline)][:2],
                                                     **({"curved": True} if len(f) > 1 else {})} for k, f in r.walls().items()]}
                   if r.outline else {}),
                "clear_mm": [round(w), round(d)], "clear_area_m2": round(clear_area_m2(p, r, R), 2),
            })
        s = summarize(validate(p, R))
        return {
            "name": p.name, "plot": [p.plot_w, p.plot_h] if p.plot_w else None,
            "rooms": rooms,
            "doors": [vars(d) for d in p.doors],
            "windows": [vars(w) for w in p.windows],
            "storeys": [{"index": i, "name": storey_name(p, i), "elevation_mm": elevation(p, R, i),
                         "floor_to_floor_mm": floor_to_floor(p, R, i)} for i in range(storey_count(p))],
            "stairs": [self._stair_summary(st) for st in p.stairs],
            "furniture": [self._furniture_summary(f) for f in p.furniture],
            **({"site": site} if (site := site_summary(p, R)) else {}),
            **({"roof": self._roof_summary(rg)} if (rg := roof_geom(p, R)) else {}),
            **({"dimensions": [{"id": d.id, "from": d.a, "to": d.b, "along": d.along, "storey": d.storey} for d in p.dimensions]}
               if p.dimensions else {}),
            **({"sections": [{"id": c.id, "label": c.label, **({"x": c.x} if c.x is not None else {"y": c.y}), "look": c.look}
                             for c in p.sections]} if p.sections else {}),
            **({"elements": [self._element_summary(e, grid) for e in p.elements],
                "grid": {"numbers_x": dict(grid["x"]), "letters_y": dict(grid["y"])}} if p.elements else {}),
            "plan_ok": s["ok"], "errors": s["error_count"], "warnings": s["warning_count"],
            "file": str(self.path) if self.path else None,
        }

    def check(self) -> dict:
        return summarize(validate(self.plan, self.rules))

    # ---- storeys ----------------------------------------------------------------
    def _storey(self, storey: int | str | None) -> int:
        n = max(len(self.plan.storeys), 1)
        if storey is None or storey == "":
            return 0
        if isinstance(storey, int) or str(storey).isdigit():
            i = int(storey)
            if not 0 <= i < n:
                raise ValueError(f"storey {i} does not exist; storeys are 0..{n - 1}. Add one with add_storey")
            return i
        for i in range(n):
            if storey_name(self.plan, i).lower() == str(storey).lower():
                return i
        raise ValueError(f"no storey named {storey!r}; storeys are {[storey_name(self.plan, i) for i in range(n)]}")

    def add_storey(self, name: str | None = None, height_mm: float | None = None) -> dict:
        if not self.plan.storeys:
            self.plan.storeys.append(Storey(storey_name(self.plan, 0)))
        i = len(self.plan.storeys)
        self.plan.storeys.append(Storey(name or storey_name(Plan(), i), float(height_mm) if height_mm else None))
        out = self._after_edit(f"added storey {i}: {self.plan.storeys[i].name}")
        out["storey"] = i
        out["elevation_mm"] = elevation(self.plan, self.rules, i)
        return out

    # ---- rooms ----------------------------------------------------------------
    def add_room(self, name: str, type: str, x: float | None = None, y: float | None = None, width: float | None = None,
                 depth: float | None = None, storey: int | str | None = None, outline: list | None = None) -> dict:
        if self.plan.has_room(name):
            raise ValueError(f"a room named {name!r} already exists")
        if name.lower() == OUTSIDE:
            raise ValueError("'outside' is reserved")
        if outline:
            r = Room(name, type.lower(), 0.0, 0.0, 0.0, 0.0, self._storey(storey))
            r.set_outline(outline)
            self.plan.rooms.append(r)
            arcs = sum(1 for p in r.outline if len(p) > 2)
            return self._after_edit(f"added room {name} with a {len(r.outline)}-point outline" + (f", {arcs} edge{'s' if arcs != 1 else ''} curved" if arcs else ""))
        if None in (x, y, width, depth):
            raise ValueError("give x, y, width and depth for a rectangular room, or an outline")
        self.plan.rooms.append(Room(name, type.lower(), float(x), float(y), float(width), float(depth), self._storey(storey)))
        return self._after_edit(f"added room {name}")

    def _side(self, room, side: str | None, what: str, straight: bool = False) -> str:
        """A side of a room: N, S, E or W for a rectangle; for an outline also NE, SE, SW, NW or edge:<n>."""
        s = (side or "").strip().upper()
        if room.outline:
            from .model import _outline_wall

            if len(_outline_wall(room, s)) > 1 and straight:  # raises with the choices if there's no such side
                raise ValueError(f"{what} needs a straight wall; the {s} wall of {room.name} is curved")
            return s
        if s not in SIDES:
            raise ValueError(f"{what} needs side = N, S, E or W of {room.name}")
        return s

    def extend_room(self, name: str, x: float, y: float, width: float, depth: float) -> dict:
        """Add a rectangle to a room, making it L-, T- or U-shaped: it must share an edge with the room."""
        r = self.plan.room(name)
        if r.outline:
            raise ValueError(f"{r.name} has an outline; change its shape with update_room(outline=...)")
        if float(width) <= 0 or float(depth) <= 0:
            raise ValueError("width and depth must be positive")
        from shapely.geometry import box

        new = box(float(x), float(y), float(x) + float(width), float(y) + float(depth))
        here = r.poly()
        if here.intersection(new).area > 1:
            raise ValueError(f"that rectangle overlaps {r.name} itself; a part must sit beside the room, edge to edge")
        if here.intersection(new).length < 100:
            raise ValueError(f"that rectangle doesn't share an edge with {r.name} (bounds {[round(v) for v in r.bounds()]}); "
                             "a part must touch the room along a wall")
        r.parts.append([float(x), float(y), float(width), float(depth)])
        out = self._after_edit(f"extended {r.name} with part {len(r.parts)} ({float(width):.0f} x {float(depth):.0f} mm)")
        out["part"] = len(r.parts)
        return out

    def remove_room_part(self, name: str, part: int) -> dict:
        """Take a rectangle off a room (1 = its first extra part). Windows and doors on it go too."""
        r = self.plan.room(name)
        part = int(part)
        if not 1 <= part <= len(r.parts):
            raise ValueError(f"{r.name} has {len(r.parts)} extra part{'s' if len(r.parts) != 1 else ''}" +
                             (f" (1 to {len(r.parts)})" if r.parts else "") + "; part 0 is the room itself")
        del r.parts[part - 1]
        n = r.name.lower()
        self.plan.windows = [w for w in self.plan.windows if not (w.room.lower() == n and w.part == part)]
        self.plan.doors = [d for d in self.plan.doors if not (d.room_a.lower() == n and d.room_b.lower() == OUTSIDE and d.part == part)]
        for it in [*self.plan.windows, *self.plan.doors]:
            if (getattr(it, "room", None) or it.room_a).lower() == n and it.part > part:
                it.part -= 1
        return self._after_edit(f"removed part {part} of {r.name}")

    def update_room(self, name: str, new_name: str | None = None, type: str | None = None,
                    x: float | None = None, y: float | None = None, width: float | None = None, depth: float | None = None,
                    outline: list | None = None) -> dict:
        r = self.plan.room(name)
        dx = float(x) - r.x if x is not None else 0.0
        dy = float(y) - r.y if y is not None else 0.0
        for attr, val in (("x", x), ("y", y), ("w", width), ("h", depth)):
            if val is not None:
                setattr(r, attr, float(val))
        if dx or dy:  # moving a room moves all of it, its other parts too
            r.parts = [[p[0] + dx, p[1] + dy, p[2], p[3]] for p in r.parts]
            if r.outline:
                r.set_outline([[p[0] + dx, p[1] + dy, *p[2:]] for p in r.outline])
        if outline:
            r.set_outline(outline)
        elif r.outline and (width is not None or depth is not None):
            raise ValueError(f"{r.name} has an outline: give a new outline instead of width and depth")
        if type:
            r.type = type.lower()
        if new_name and new_name != r.name:
            if self.plan.has_room(new_name):
                raise ValueError(f"a room named {new_name!r} already exists")
            old = r.name
            r.name = new_name
            for d in self.plan.doors:
                if d.room_a.lower() == old.lower():
                    d.room_a = new_name
                if d.room_b.lower() == old.lower():
                    d.room_b = new_name
                if d.swing_into and d.swing_into.lower() == old.lower():
                    d.swing_into = new_name
            for w in self.plan.windows:
                if w.room.lower() == old.lower():
                    w.room = new_name
            for f in self.plan.furniture:
                if f.room.lower() == old.lower():
                    f.room = new_name
            for st in self.plan.stairs:
                if st.room.lower() == old.lower():
                    st.room = new_name
        return self._after_edit(f"updated room {r.name}")

    def remove_room(self, name: str) -> dict:
        r = self.plan.room(name)
        self.plan.rooms.remove(r)
        n = r.name.lower()
        self.plan.doors = [d for d in self.plan.doors if n not in (d.room_a.lower(), d.room_b.lower())]
        self.plan.windows = [w for w in self.plan.windows if w.room.lower() != n]
        self.plan.furniture = [f for f in self.plan.furniture if f.room.lower() != n]
        self.plan.stairs = [st for st in self.plan.stairs if st.room.lower() != n]
        return self._after_edit(f"removed room {r.name} and its doors, windows and stairs")

    # ---- doors and windows ----------------------------------------------------
    def add_door(self, room_a: str, room_b: str, width: float | None = None, position: float = 0.5,
                 kind: str = "door", side: str | None = None, swing_into: str | None = None, hinge: str = "start",
                 style: str = "single", height: float | None = None, part: int = 0) -> dict:
        if style not in DOOR_STYLES:
            raise ValueError(f"style must be one of {', '.join(DOOR_STYLES)}")
        a = self.plan.room(room_a).name
        b = OUTSIDE if room_b.lower() == OUTSIDE else self.plan.room(room_b).name
        if kind not in ("door", "opening"):
            raise ValueError("kind must be 'door' or 'opening'")
        if b == OUTSIDE:
            side = self._side(self.plan.room(a), side, "a door to outside", straight=True)
        if hinge not in ("start", "end"):
            raise ValueError("hinge must be 'start' or 'end'")
        width = float(width) if width else door_default_width(self.plan, self.rules, a, b)
        d = Door(self.plan.next_id("D"), a, b, width, float(position), kind, swing_into, side.upper() if side else None, hinge,
                 style, float(height) if height else None, int(part))
        if part and b == OUTSIDE:
            self.plan.room(a).cell(int(part))  # raises if the room has no such part
        self.plan.doors.append(d)
        what = kind if kind == "opening" else f"{style} door"
        out = self._after_edit(f"added {what} {d.id} ({width:.0f} mm wide, {door_height(d, self.rules):.0f} mm tall) between {a} and {b}")
        out["id"] = d.id
        return out

    def add_window(self, room: str, side: str, width: float | None = None, position: float = 0.5,
                   style: str = "casement", height: float | None = None, sill: float | None = None, part: int = 0) -> dict:
        r = self.plan.room(room).name
        if part:
            self.plan.room(room).cell(int(part))  # raises if the room has no such part
        side = self._side(self.plan.room(room), side, "a window")
        if style not in WINDOW_STYLES:
            raise ValueError(f"style must be one of {', '.join(WINDOW_STYLES)}")
        if width:
            width = float(width)
        elif style == "ventilator":
            width = 600.0
        else:
            width = float(self.rules["windows"]["default_width_mm"])
        w = Window(self.plan.next_id("W"), r, side.upper(), width, float(position), style,
                   float(height) if height else None, float(sill) if sill is not None else None, int(part))
        self.plan.windows.append(w)
        lo, hi = window_span(w, self.rules)
        out = self._after_edit(f"added {style} window {w.id} ({width:.0f} mm wide, {lo:.0f} to {hi:.0f} mm above the floor) "
                               f"on the {side.upper()} side of {r}")
        out["id"] = w.id
        return out

    # ---- stairs ---------------------------------------------------------------
    def _stair_summary(self, st: Stair) -> dict:
        try:
            return stair_geom(self.plan, st, self.rules).summary()
        except (KeyError, ValueError) as e:
            return {"id": st.id, "room": st.room, "problem": str(e)}

    def add_stair(self, room: str, direction: str, shape: str = "U", side: str = "left",
                  width: float | None = None, tread: float | None = None, start: float | None = None,
                  first_flight: int | None = None, winders: bool = False) -> dict:
        r = self.plan.room(room)
        if direction.upper() not in SIDES:
            raise ValueError("direction must be N, S, E or W: the way you walk up the first flight")
        if shape.lower() not in {x.lower() for x in SHAPES}:
            raise ValueError(f"shape must be one of {SHAPES}")
        if side.lower() not in ("left", "right"):
            raise ValueError("side must be 'left' or 'right'")
        if winders and shape.lower() not in ("u", "l"):
            raise ValueError("winders turn a U or L stair; a straight or spiral stair has none")
        st = Stair(self.plan.next_id("ST"), r.name, direction.upper(), {"u": "U", "l": "L", "spiral": "spiral"}.get(shape.lower(), "straight"),
                   side.lower(), float(width) if width else None, float(tread) if tread else None,
                   float(start) if start is not None else None, int(first_flight) if first_flight else None, bool(winders))
        self.plan.stairs.append(st)
        out = self._after_edit(f"added {st.shape} stair {st.id} in {r.name}")
        out["id"] = st.id
        out["stair"] = self._stair_summary(st)
        return out

    # ---- furniture ------------------------------------------------------------
    def _furniture_summary(self, f: Furniture) -> dict:
        out = {"id": f.id, "room": f.room, "kind": f.kind, "facing": f.facing, "centre_in_room_mm": [f.x, f.y],
               "size_mm": [f.w, f.d], "height_mm": f.height or FU.all_kinds(self.rules).get(f.kind, FU.KINDS["furniture"])["h"]}
        if f.label:
            out["label"] = f.label
        if f.material:
            out["material"] = f.material
        if f.outline:
            out["drawn_from"] = "the imported drawing"
        return out

    def _furniture(self, fid: str) -> Furniture:
        for f in self.plan.furniture:
            if f.id.lower() == fid.lower():
                return f
        raise KeyError(f"no furniture with id {fid!r}; ids are {[f.id for f in self.plan.furniture][:40]}")

    def _place(self, f: Furniture, against: str | None, position: float | None, x: float | None, y: float | None,
               gap: float = 0) -> None:
        cw, cd = clear_size(self.plan, self.plan.room(f.room), self.rules)
        if x is not None or y is not None:
            f.x = round(float(x if x is not None else f.x), 1)
            f.y = round(float(y if y is not None else f.y), 1)
        elif against:
            f.x, f.y = FU.against_wall(against.upper(), 0.5 if position is None else float(position), f.w, f.d, cw, cd, gap)

    def add_furniture(self, room: str, kind: str, against: str | None = None, position: float = 0.5,
                      x: float | None = None, y: float | None = None, facing: str | None = None,
                      width: float | None = None, depth: float | None = None, height: float | None = None,
                      label: str = "", material: str | None = None) -> dict:
        r = self.plan.room(room)
        info = FU.kind_info(kind, self.rules)
        if against and against.upper() not in SIDES:
            raise ValueError("against must be N, S, E or W: the wall its back goes to")
        if facing and facing.upper() not in SIDES:
            raise ValueError("facing must be N, S, E or W")
        facing = (facing or ({"N": "S", "S": "N", "E": "W", "W": "E"}[against.upper()] if against else "N")).upper()
        fw, fd = FU.footprint_size(kind, facing, width, depth, self.rules)
        cw, cd = clear_size(self.plan, r, self.rules)
        f = Furniture(self.plan.next_id("F"), r.name, kind, round(cw / 2, 1), round(cd / 2, 1), round(fw, 1), round(fd, 1),
                      facing, float(height) if height else None, label, material=MAT.check_id(self.rules, material))
        self._place(f, against, position, x, y)
        self.plan.furniture.append(f)
        out = self._after_edit(f"added {info['label'].lower()} {f.id} in {r.name}")
        out["id"] = f.id
        out["furniture"] = self._furniture_summary(f)
        return out

    def update_furniture(self, fid: str, room: str | None = None, kind: str | None = None, against: str | None = None,
                         position: float | None = None, x: float | None = None, y: float | None = None,
                         facing: str | None = None, width: float | None = None, depth: float | None = None,
                         height: float | None = None, label: str | None = None, material: str | None = None) -> dict:
        f = self._furniture(fid)
        if material is not None:  # '': back to its kind's
            f.material = MAT.check_id(self.rules, material)
        if room:
            f.room = self.plan.room(room).name
            if x is None and y is None and not against:
                cw, cd = clear_size(self.plan, self.plan.room(f.room), self.rules)
                f.x, f.y = round(cw / 2, 1), round(cd / 2, 1)
        if kind:
            FU.kind_info(kind, self.rules)
            f.kind = kind
        if against and not facing:
            facing = {"N": "S", "S": "N", "E": "W", "W": "E"}[against.upper()]
        if facing:
            facing = facing.upper()
            if facing not in SIDES:
                raise ValueError("facing must be N, S, E or W")
            FU.face(f, facing)  # the drawing's lines turn with it
        if width or depth:  # a new size: the drawing's lines no longer fit, so draw the usual symbol
            along, deep = (f.w, f.d) if f.facing in ("N", "S") else (f.d, f.w)
            f.w, f.d = FU.footprint_size(f.kind, f.facing, width or along, depth or deep, self.rules)
            f.outline, f.shape = [], []
        if height is not None:
            f.height = float(height) or None
        if label is not None:
            f.label = label
        self._place(f, against, position, x, y)
        out = self._after_edit(f"updated {f.id}")
        out["furniture"] = self._furniture_summary(f)
        return out

    # ---- elements (columns, piers ...) ---------------------------------------------
    def _element_summary(self, e: Element, grid: dict | None = None) -> dict:
        try:
            info = EL.kind_info(e.kind, self.rules)
        except ValueError:
            return {"id": e.id, "kind": e.kind, "storey": storey_name(self.plan, e.storey), "missing_kind": True}
        b = info["bucket"]
        out = {"id": e.id, "kind": e.kind, "bucket": b, "storey": storey_name(self.plan, e.storey)}
        if b in ("point", "symbol"):
            out["centre_mm"] = [e.x, e.y]
        if b == "point":
            w, d = EL.size(e, info)
            out["size_mm"] = [w, d] if info["shape"] == "rect" else {"diameter": w}
            ref = EL.grid_ref(e, grid if grid is not None else EL.grid_lines(self.plan, self.rules))
            if ref:
                out["grid"] = ref
        if b == "wall":
            out.update({"over": e.over} if e.over else {"room": e.room, "side": e.side, "position": e.position})
        if b == "area":
            out.update({"rect": e.rect} if e.rect else {"room": e.room})
            if info["mode"] == "void":
                out["up_to_storey"] = e.to_storey
        if b == "line":
            out.update({"ends": e.ends} if e.ends else {"path": e.path})
        g = next((g for g in EL.geoms(self.plan, self.rules, e.storey) if g.el is e), None) if 0 <= e.storey < storey_count(self.plan) else None
        if g is not None and g.problem:
            out["problem"] = g.problem
        elif g is not None and b in ("wall", "line"):
            out["length_mm"] = round(g.length)
        elif g is not None and b == "area" and g.poly is not None:
            out["area_m2"] = round(g.poly.area / 1e6, 2)
        for k in ("h", "label", "material"):
            if getattr(e, k):
                out[{"h": "height_mm"}.get(k, k)] = getattr(e, k)
        return out

    def _targets(self, info: dict, sub, s: int, at: str) -> list[dict]:
        """What a placement helper (at=...) gives, as the fields of each element to add on storey s."""
        b = info["bucket"]
        modes = {"point": ("corners", "junctions", "exterior"), "wall": ("windows", "openings"), "area": ("footprint",),
                 "line": ("outline", "plot", "grid"), "symbol": ("rooms",)}[b]
        if at not in modes:
            raise ValueError(f"for a {b} element, at is one of {', '.join(modes)}")
        if b == "point":  # not in a doorway or window, nor on a stair: those spots are skipped and counted
            from .geometry2d import wall_geometry
            from .stairs import stair_geoms
            geo = wall_geometry(sub, self.rules)
            blocked = [geo.opening_box(o) for o in geo.openings if o.piece == 0]
            blocked += [g.footprint for g in stair_geoms(self.plan, self.rules) if g.storey in (s, s - 1)]
            out = []
            for x, y in EL.place_points(sub, at):
                probe = EL.footprint(Element("", "", x, y), info)
                if any(probe.intersection(q).area > 1 for q in blocked):
                    self._blocked += 1
                    continue
                out.append({"x": x, "y": y})
            return out
        if b == "wall":
            ids = [w.id for w in sub.windows] + ([d.id for d in sub.doors if d.room_b.lower() == OUTSIDE] if at == "openings" else [])
            return [{"over": i} for i in ids]
        if b == "area":
            return [{"room": "*"}]
        if b == "symbol":
            out = []
            for r in sub.rooms:  # the middle of the room, moved up clear of its name label
                cp = clear_poly(sub, r, self.rules)
                c = cp.representative_point()
                x1, y1, x2, y2 = cp.bounds
                up = min((y2 - y1) * 0.3, 1200)
                y = c.y + up if cp.contains(Point(c.x, c.y + up)) else c.y
                out.append({"x": round(c.x, 1), "y": round(y, 1)})
            return out
        if at == "plot":
            if s != 0 or not (self.plan.plot_w and self.plan.plot_h):
                raise ValueError("along the plot needs a plot (new_plan with plot sizes) and the ground storey")
            w, h = self.plan.plot_w, self.plan.plot_h
            return [{"path": [[0, 0], [w, 0], [w, h], [0, h], [0, 0]]}]
        if at == "outline":
            from shapely.ops import unary_union
            shape = unary_union([r.poly() for r in sub.rooms]).buffer(0)
            rings = [g.exterior for g in getattr(shape, "geoms", [shape])]
            return [{"path": [[round(x, 1), round(y, 1)] for x, y in ring.coords]} for ring in rings]
        # grid: a beam between each pair of neighbouring columns along a grid line, on this storey
        kinds = EL.all_kinds(self.rules)
        cols = [e for e in self.plan.elements if e.storey == s and e.kind in kinds and kinds[e.kind]["bucket"] == "point"]
        out = []
        for axis, other in (("x", "y"), ("y", "x")):
            rows: dict[float, list] = {}
            for e in cols:
                key = next((k for k in rows if abs(k - getattr(e, other)) <= EL.point.GRID_TOL), getattr(e, other))
                rows.setdefault(key, []).append(e)
            for row in rows.values():
                row.sort(key=lambda e: getattr(e, axis))
                out += [{"ends": [a.id, z.id]} for a, z in zip(row, row[1:])]
        if not out:
            raise ValueError("no two columns share a grid line on this storey; place columns first (add_element kind='column')")
        return out

    def add_element(self, kind: str, x: float | None = None, y: float | None = None, at: str | None = None,
                    storey: int | str | None = None, all_storeys: bool = False, rotation: int = 0,
                    width: float | None = None, depth: float | None = None, height: float | None = None,
                    label: str = "", over: str | None = None, room: str | None = None, side: str | None = None,
                    position: float = 0.5, length: float | None = None, rect: list | None = None,
                    to_storey: int | str | None = None, path: list | None = None, ends: list | None = None,
                    material: str | None = None) -> dict:
        """Place elements of a kind: by its own fields (x, y / over or room + side / room or rect / path or ends),
        or one per point a helper finds (at=...). all_storeys repeats it on every storey. An element that already
        stands where a new one would go is skipped, so running a helper twice adds nothing."""
        info = EL.kind_info(kind, self.rules)
        material = MAT.check_id(self.rules, material)
        b = info["bucket"]
        rotation = int(rotation or 0)
        if b == "point" and rotation % 90:
            raise ValueError("rotation is 0 or 90 (a quarter turn swaps its width and depth)")
        for v, what in ((width, "width"), (depth, "depth"), (length, "length")):
            if v is not None and not 10 <= float(v) <= 100000:
                raise ValueError(f"{what} must be between 10 and 100000 mm")
        if height is not None and not -3000 <= float(height) <= 30000:
            raise ValueError("height must be between -3000 and 30000 mm")
        own = {"point": dict(x=x, y=y), "symbol": dict(x=x, y=y), "wall": dict(over=over, room=room, side=side),
               "area": dict(room=room, rect=rect), "line": dict(path=path, ends=ends)}[b]
        if b == "area" and x is not None and y is not None and not room and not rect:
            w_, d_ = float(width or info.get("w") or 0), float(depth or info.get("d") or 0)
            if not (w_ and d_):
                raise ValueError(f"a {info['label'].lower()} has no usual size: give width and depth with x, y, or room or rect")
            own = dict(rect=[round(float(x) - w_ / 2, 1), round(float(y) - d_ / 2, 1), w_, d_])
            width = depth = None
        given = {k: v for k, v in own.items() if v is not None}
        if at is None:
            need = {"point": "x and y", "symbol": "x and y", "wall": "over (a door or window id) or room and side",
                    "area": "room (or '*') or rect [x, y, w, h]", "line": "path [[x, y], ...] or ends [id, id]"}[b]
            if b in ("point", "symbol") and len(given) != 2:
                raise ValueError("give both x and y (the centre, mm), or at= to place them for you")
            if not given:
                raise ValueError(f"a {b} element needs {need}, or at= to place them for you")
            if b == "wall" and not over and not (room and side):
                raise ValueError("a wall element needs over (a door or window id), or room and side")
            if b == "wall" and side and side.upper() not in SIDES:
                raise ValueError("side is N, S, E or W")
            if b == "line" and path is not None and (not isinstance(path, list) or len(path) < 2):
                raise ValueError("path is at least two points [[x, y], [x, y], ...]")
            if b == "line" and ends is not None and (not isinstance(ends, list) or len(ends) != 2):
                raise ValueError("ends is two element ids, e.g. ['C1', 'C4']")
            if b == "area" and rect is not None and (not isinstance(rect, list) or len(rect) != 4):
                raise ValueError("rect is [x, y, width, depth] in plan mm")
        elif given:
            raise ValueError("give at= or the element's own position fields, not both")
        storeys = range(storey_count(self.plan)) if all_storeys else [self._storey(storey)]
        top = None if to_storey is None else self._storey(to_storey)
        self._blocked = 0
        added, skipped = [], 0
        for s in storeys:
            sub = storey_plan(self.plan, s)
            targets = [given] if at is None else self._targets(info, sub, s, at)
            for t in targets:
                if room and room != "*" and b in ("wall", "area"):
                    t = {**t, "room": self.plan.room(room).name}
                    if self.plan.room(room).storey != s:
                        raise ValueError(f"{room} is on {storey_name(self.plan, self.plan.room(room).storey)}; give storey= to match")
                if "x" in t:
                    t = {**t, "x": round(float(t["x"]), 1), "y": round(float(t["y"]), 1)}
                if self._taken(kind, s, t):
                    skipped += 1
                    continue
                e = Element(self.plan.next_id(info["tag"]), kind, storey=s, rotation=rotation % (180 if b == "point" else 360),
                            w=float(width) if width else None, d=float(depth) if depth else None,
                            h=float(height) if height is not None else None, label=label,
                            side=(t.get("side") or side or "").upper() or None, part=0, position=float(position),
                            length=float(length) if length else None, to_storey=top, material=material,
                            **{k: v for k, v in t.items() if k != "side"})
                self.plan.elements.append(e)
                added.append(e)
        if not added:
            raise ValueError("nothing was added: " + ("every place already has one" if skipped else
                                                     "every spot is in a doorway, window or stair" if self._blocked else
                                                     "the helper found nothing to place on"))
        out = self._after_edit(f"added {len(added)} {info['label'].lower()}{'s' if len(added) > 1 else ''}")
        grid = EL.grid_lines(self.plan, self.rules)
        out["added"] = [self._element_summary(e, grid) for e in added[:60]]
        if skipped:
            out["skipped_existing"] = skipped
        if self._blocked:
            out["skipped_blocked"] = f"{self._blocked} spot(s) in a doorway, window or stair were left out; place columns beside them by x, y"
        if b == "point":
            out["grid"] = {"numbers_x": dict(grid["x"]), "letters_y": dict(grid["y"])}
        return out

    def _taken(self, kind: str, s: int, t: dict) -> bool:
        for e in self.plan.elements:
            if e.kind != kind or e.storey != s:
                continue
            if "x" in t and abs(e.x - t["x"]) < 1 and abs(e.y - t["y"]) < 1:
                return True
            if any(k in t and k != "x" and k != "y" and getattr(e, k) == t[k] for k in ("over", "rect", "path", "ends")):
                return True
            if "room" in t and e.room == t["room"] and e.side == (t.get("side") or e.side) and not e.over:
                return True
        return False

    def update_element(self, e: Element, x=None, y=None, storey=None, rotation=None, width=None, depth=None,
                       height=None, kind=None, label=None, over=None, room=None, side=None, position=None, length=None,
                       rect=None, to_storey=None, path=None, ends=None, material=None) -> dict:
        if material is not None:  # '': back to its kind's
            e.material = MAT.check_id(self.rules, material)
        if kind:
            EL.kind_info(kind, self.rules)
            e.kind = kind
        if x is not None:
            e.x = round(float(x), 1)
        if y is not None:
            e.y = round(float(y), 1)
        if storey is not None:
            e.storey = self._storey(storey)
        if rotation is not None:
            e.rotation = int(rotation) % 360
        for attr, v in (("w", width), ("d", depth), ("h", height), ("length", length)):
            if v is not None:  # 0: back to the kind's usual size
                setattr(e, attr, float(v) or None)
        for attr, v in (("over", over), ("rect", rect), ("path", path), ("ends", ends)):
            if v is not None:
                setattr(e, attr, v or None)
        if room is not None:
            e.room = (room if room == "*" else self.plan.room(room).name) if room else None
        if side is not None:
            e.side = side.upper() or None
        if position is not None:
            e.position = float(position)
        if to_storey is not None:
            e.to_storey = self._storey(to_storey)
        if label is not None:
            e.label = label
        out = self._after_edit(f"updated {e.id}")
        out["element"] = self._element_summary(e)
        return out

    def _item(self, item_id: str) -> Door | Window | Stair | Furniture | Element | Section | Dimension:
        for it in [*self.plan.doors, *self.plan.windows, *self.plan.stairs, *self.plan.furniture, *self.plan.elements, *self.plan.sections, *self.plan.dimensions]:
            if it.id.lower() == item_id.lower():
                return it
        raise KeyError(f"no door, window, stair, furniture, element, section or dimension with id {item_id!r}")

    def update_item(self, item_id: str, **changes) -> dict:
        it = self._item(item_id)
        if isinstance(it, (Section, Dimension)):
            raise ValueError(f"{it.id} is a {'section' if isinstance(it, Section) else 'dimension'}: remove it and add it again to move it")
        if isinstance(it, Element):
            return self.update_element(it, **{k: v for k, v in changes.items() if k in (
                "x", "y", "storey", "rotation", "width", "depth", "height", "kind", "label", "over", "room", "side",
                "position", "length", "rect", "to_storey", "path", "ends", "material")})
        if isinstance(it, Furniture):
            return self.update_furniture(it.id, **{k: v for k, v in changes.items() if k in (
                "room", "kind", "against", "position", "x", "y", "facing", "width", "depth", "height", "label", "material")})
        allowed = {"width", "position", "side", "kind", "swing_into", "hinge", "room", "room_a", "room_b",
                   "direction", "shape", "tread", "start", "first_flight", "style", "height", "sill", "part", "winders"}
        for k, v in changes.items():
            if v is None:
                continue
            if k not in allowed or not hasattr(it, k):
                raise ValueError(f"{it.id} has no field {k!r}")
            if k in ("width", "position", "tread", "start"):
                v = float(v)
            if k in ("height", "sill"):  # 0 or a negative height: back to the usual one
                v = None if (k == "height" and float(v) <= 0) or (k == "sill" and float(v) < 0) else float(v)
            if k == "style":
                ok = DOOR_STYLES if isinstance(it, Door) else WINDOW_STYLES if isinstance(it, Window) else ()
                if v not in ok:
                    raise ValueError(f"style must be one of {', '.join(ok)}")
            if k == "first_flight":
                v = int(v) or None
            if k == "part":
                v = int(v)
                self.plan.room(it.room if isinstance(it, Window) else it.room_a).cell(v)  # raises if no such part
            if k == "side":
                v = v.lower() if isinstance(it, Stair) else v.upper()
                if isinstance(it, (Door, Window)):
                    v = self._side(self.plan.room(it.room if isinstance(it, Window) else it.room_a), v, "a side", straight=isinstance(it, Door))
            if k == "direction":
                v = v.upper()
            if k == "shape":
                v = {"u": "U", "l": "L", "spiral": "spiral"}.get(v.lower(), "straight")
            if k == "winders":
                v = bool(v)
            setattr(it, k, v)
        out = self._after_edit(f"updated {it.id}")
        if isinstance(it, Stair):
            out["stair"] = self._stair_summary(it)
        return out

    def remove_item(self, item_id: str) -> dict:
        it = self._item(item_id)
        if isinstance(it, Door):
            self.plan.doors.remove(it)
        elif isinstance(it, Stair):
            self.plan.stairs.remove(it)
        elif isinstance(it, Furniture):
            self.plan.furniture.remove(it)
        elif isinstance(it, Element):
            self.plan.elements.remove(it)
        elif isinstance(it, Section):
            self.plan.sections.remove(it)
        elif isinstance(it, Dimension):
            self.plan.dimensions.remove(it)
        else:
            self.plan.windows.remove(it)
        return self._after_edit(f"removed {it.id}")

    # ---- output ---------------------------------------------------------------
    def schedule(self, which: list[str] | None = None, csv: bool = False) -> dict:
        """The door, window and element schedules and the quantities, as tables; csv=True also writes each as
        <name>-<table>.csv in the plans folder."""
        from .schedule import schedules, write_csv

        tables = schedules(self.plan, self.rules, which)
        out: dict = {"tables": tables}
        if csv:
            out["csv_files"] = write_csv(tables, self.workdir, _slug(self.plan.name))
        return out

    def _need_rooms(self, what: str) -> None:
        """A plan with only a plot (no rooms yet) has nothing to build in 3D or to cast a shadow: say so plainly
        instead of failing deep inside the model with an array error."""
        if not self.plan.rooms:
            raise ValueError(f"{what} needs at least one room: this plan has only its plot so far. Add rooms first; the plot, "
                             "road and north arrow show on the 2D preview and export.")

    def sun_study(self, latitude: float, longitude: float, date: str, times: list[str], utc_offset: float | None = None,
                  north_deg: float = 0.0, path: str | None = None) -> dict:
        self._need_rooms("A sun study")
        from .sun import render_png, sun_study

        out = sun_study(self.plan, self.rules, latitude, longitude, date, times, utc_offset, north_deg)
        # the site is remembered: the 3D viewer's sun and later studies use it
        self.plan.location = {"latitude": float(latitude), "longitude": float(longitude), "north_deg": float(north_deg),
                              **({"utc_offset": float(utc_offset)} if utc_offset is not None else {})}
        self._autosave()
        p = self._here(path) if path else self.workdir / f"{_slug(self.plan.name)}-sun-{date}.dxf"
        p.parent.mkdir(parents=True, exist_ok=True)
        out["doc"].saveas(p)
        png = render_png(out["doc"], p.with_suffix(".png"))
        return {"hours": out["hours"], "clock": out["clock"], "file": str(p), "preview": str(png)}

    def set_roof(self, kind: str = "gable", pitch_deg: float | None = None, overhang_mm: float | None = None,
                 ridge: str | None = None, falls: str | None = None) -> dict:
        """A pitched roof over the top storey, or kind='flat' for none."""
        from .roof import KINDS, roof_geom

        kind = (kind or "gable").lower()
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        if kind == "flat":
            self.plan.roof = None
            return self._after_edit("the roof is flat (no pitched roof)")
        if ridge and ridge.upper() not in ("EW", "NS", "AUTO"):
            raise ValueError("ridge is EW (running east-west), NS, or auto (the building's long way)")
        if falls and falls.upper() not in ("N", "S", "E", "W"):
            raise ValueError("falls is N, S, E or W: the side a shed roof slopes down to")
        if pitch_deg is not None and not 0 < float(pitch_deg) < 90:
            raise ValueError("pitch_deg is the roof's angle from level, between 0 and 90")
        if overhang_mm is not None and not 0 <= float(overhang_mm) <= 2000:
            raise ValueError("overhang_mm is 0 to 2000")
        self.plan.roof = {"kind": kind, **({"pitch_deg": float(pitch_deg)} if pitch_deg is not None else {}),
                          **({"overhang_mm": float(overhang_mm)} if overhang_mm is not None else {}),
                          **({"ridge": ridge.upper()} if ridge else {}), **({"falls": falls.upper()} if falls else {})}
        g = roof_geom(self.plan, self.rules)
        out = self._after_edit(f"set a {kind} roof" + (f" at {g.pitch:g}°, {g.overhang:.0f} mm overhang" if g else ""))
        if g:
            out["roof"] = self._roof_summary(g)
        return out

    @staticmethod
    def _roof_summary(g) -> dict:
        return {"kind": g.kind, "pitch_deg": g.pitch, "overhang_mm": g.overhang, "eaves_level_mm": round(g.eave_z),
                "ridge_level_mm": round(g.ridge_z), "faces": len(g.faces), "gables": len(g.gables),
                "hips": sum(k == "hip" for k, _, _ in g.lines), "valleys": sum(k == "valley" for k, _, _ in g.lines),
                "area_m2": round(sum(f.poly.area for f in g.faces) / 1e6 / math.cos(math.radians(g.pitch)), 1)}

    def add_section(self, x: float | None = None, y: float | None = None, look: str | None = None,
                    through: str | None = None) -> dict:
        """A section cut along x = const (looking E or W) or y = const (looking N or S), or through the middle of a
        room. Its letter is the first one not taken."""
        from .model import footprint

        if through:
            r = self.plan.room(through)
            cx, cy = r.poly().centroid.coords[0]
            if look and look.upper() in ("E", "W"):
                x = round(cx)
            else:
                y = round(cy)
        if (x is None) == (y is None):
            raise ValueError("give x (a north-south cut) or y (an east-west cut), or through= a room")
        look = (look or ("N" if y is not None else "E")).upper()
        if y is not None and look not in ("N", "S"):
            raise ValueError("a cut along y = ... looks N or S")
        if x is not None and look not in ("E", "W"):
            raise ValueError("a cut along x = ... looks E or W")
        fp = footprint(self.plan)
        if not fp:
            raise ValueError("add rooms first")
        if (y is not None and not fp[1] < y < fp[3]) or (x is not None and not fp[0] < x < fp[2]):
            raise ValueError(f"the cut misses the building, which spans x {fp[0]:.0f}..{fp[2]:.0f}, y {fp[1]:.0f}..{fp[3]:.0f}")
        used = {c.label for c in self.plan.sections}
        label = next(ch for ch in "ABCDEFGHJKLMNPQRSTUVWXYZ" if ch not in used)
        sec = Section(self.plan.next_id("SEC"), label, float(x) if x is not None else None, float(y) if y is not None else None, look)
        self.plan.sections.append(sec)
        out = self._after_edit(f"added section {label}-{label}")
        out["section"] = {"id": sec.id, "label": label, **({"x": sec.x} if sec.x is not None else {"y": sec.y}), "look": look,
                          "next": f"preview(view='{label}') to see it"}
        return out

    def add_dimension(self, a, b, along: str = "auto", offset: float | None = None, storey: int | str | None = None) -> dict:
        """A dimension of the plan's own between two points or references (dims.resolve); it follows its items."""
        from .dims import own_ends

        s = self._storey(storey)
        along = (along or "auto").lower()
        if along not in ("auto", "x", "y", "aligned"):
            raise ValueError("along is x, y, aligned or auto")
        d = Dimension(self.plan.next_id("DIM"), a, b, s, "x", 0.0)
        (ax, ay), (bx, by) = own_ends(self.plan, self.rules, d)
        if along == "auto":
            along = "x" if abs(bx - ax) >= abs(by - ay) and abs(by - ay) < 1 else "y" if abs(bx - ax) < 1 else "aligned"
        d.along = along
        length = abs(bx - ax) if along == "x" else abs(by - ay) if along == "y" else ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5
        if length < 1:
            raise ValueError(f"the two ends are the same {'x' if along == 'x' else 'y' if along == 'y' else 'point'}: nothing to measure")
        d.offset = float(offset) if offset is not None else 8.0 * self.rules["drawing"]["scale"]
        self.plan.dimensions.append(d)
        out = self._after_edit(f"added dimension {d.id}")
        out["dimension"] = {"id": d.id, "along": along, "length_mm": round(length, 1), "from": [ax, ay], "to": [bx, by]}
        return out

    def _views(self, view: str) -> list[str]:
        v = view.strip().lower()
        if v == "elevations":
            return ["south", "east", "north", "west"]
        if v == "sections":
            if not self.plan.sections:
                raise ValueError("no sections yet: add_section first")
            return [c.label for c in self.plan.sections]
        return [w.strip() for w in view.split(",") if w.strip()]

    @staticmethod
    def _style(style: str | None, view: str | None) -> str:
        s = (style or "line").lower()
        if s not in ("line", "render"):
            raise ValueError("style is line (the usual drawing) or render (elevations and sections in colour, with shadows)")
        if s == "render" and (not view or view.lower() == "plan"):
            raise ValueError("style='render' is for elevations, sections and the roof plan: give view= (south, elevations, A ...)")
        return s

    def preview(self, path: str | None = None, dpi: int = 110, view: str | None = None, style: str | None = None) -> Path:
        style = self._style(style, view)
        if view and view.lower() != "plan":
            from .views import render_views_png

            which = self._views(view)
            tag = "" if style == "line" else "-render"
            p = self._here(path) if path else self.workdir / f"{_slug(self.plan.name)}-{_slug(view.replace(',', ' '))}{tag}.png"
            p.parent.mkdir(parents=True, exist_ok=True)
            return Path(render_views_png(self.plan, self.rules, which, p, dpi=dpi, style=style))
        p = self._here(path) if path else self.workdir / f"{_slug(self.plan.name)}.png"
        return render_png(self.plan, self.rules, p, dpi=dpi)

    def export(self, path: str | None = None, fmt: str = "dxf", force: bool = False, view: str | None = None,
               style: str | None = None) -> dict:
        style = self._style(style, view)
        s = self.check()
        if not s["ok"] and not force:
            return {"exported": False, "reason": f"{s['error_count']} rule errors; fix them or pass force=true", "errors": s["errors"]}
        fmt = fmt.lower()
        if view and view.lower() != "plan":
            from .views import build_views_dxf

            if fmt != "dxf":
                raise ValueError("elevations and sections export as DXF")
            tag = "" if style == "line" else "-render"
            p = self._here(path) if path else self.workdir / f"{_slug(self.plan.name)}-{_slug(view.replace(',', ' '))}{tag}.dxf"
            p.parent.mkdir(parents=True, exist_ok=True)
            build_views_dxf(self.plan, self.rules, self._views(view), style).saveas(p)
            self._autosave()
            return {"exported": True, "file": str(p), "forced_with_errors": (not s["ok"]), "warnings": s["warnings"]}
        p = self._here(path) if path else self.workdir / f"{_slug(self.plan.name)}.{fmt}"
        if fmt == "dxf":
            export_dxf(self.plan, self.rules, p)
        elif fmt == "dwg":
            export_dwg(self.plan, self.rules, p)
        else:
            raise ValueError("format must be dxf or dwg")
        self._autosave()
        return {"exported": True, "file": str(p), "forced_with_errors": (not s["ok"]), "warnings": s["warnings"]}

    # ---- 3D -------------------------------------------------------------------
    def _rules_name(self) -> str:
        return Path(self.rules_file).stem if self.rules_file else "defaults"

    def preview_3d(self, view: str = "dollhouse", cut_height_mm: float | None = None, path: str | None = None,
                   storey: int | str | None = None) -> Path:
        """cut_height_mm is measured from the floor of `storey` (default: the ground floor)."""
        self._need_rooms("The 3D preview")
        if view not in VIEWS:
            raise ValueError(f"view must be one of {sorted(VIEWS)}")
        if cut_height_mm is not None and cut_height_mm <= 0:
            raise ValueError("cut_height_mm must be positive")
        st = self._storey(storey)
        base = elevation(self.plan, self.rules, st)
        model = build_model3d(self.plan, self.rules, cut_height=base + cut_height_mm if cut_height_mm else None)
        multi = storey_count(self.plan) > 1
        where = f" {storey_name(self.plan, st)}" if multi and cut_height_mm else ""
        cut = f",{where} cut at {cut_height_mm:.0f} mm" if cut_height_mm else ""
        tag = f"-{st}" if multi and cut_height_mm else ""
        p = self._here(path) if path else self.workdir / f"{_slug(self.plan.name)}-3d-{view}{tag}.png"
        return render_png_3d(model, p, view=view, title=f"{self.plan.name}{cut}", rules=self.rules)

    def export_3d(self, fmt: str = "html", path: str | None = None, force: bool = False, inline_engine: bool = True) -> dict:
        self._need_rooms("The 3D export")
        s = self.check()
        if not s["ok"] and not force:
            return {"exported": False, "reason": f"{s['error_count']} rule errors; fix them or pass force=true", "errors": s["errors"]}
        fmt = fmt.lower()
        ext = {"html": "-3d.html", "glb": ".glb", "ifc": ".ifc", "dxf": "-3d.dxf"}
        if fmt not in ext:
            raise ValueError("format must be html, glb, ifc or dxf")
        p = self._here(path) if path else self.workdir / f"{_slug(self.plan.name)}{ext[fmt]}"
        if fmt == "html":
            export_html(self.plan, self.rules, p, inline_engine=inline_engine, rules_name=self._rules_name())
        elif fmt == "glb":
            export_glb(build_model3d(self.plan, self.rules), p, self.rules)
        elif fmt == "dxf":
            from .cad3d import export_dxf3d

            export_dxf3d(build_model3d(self.plan, self.rules), p, self.plan.name)
        else:
            export_ifc(self.plan, self.rules, p)
        return {"exported": True, "file": str(p), "forced_with_errors": (not s["ok"])}

    def open_3d(self, path: str | None = None) -> dict:
        """Write the interactive 3D viewer and open it in the default browser. Viewing is never blocked by rule errors."""
        self._need_rooms("The 3D viewer")
        s = self.check()
        p = self._here(path) if path else self.workdir / f"{_slug(self.plan.name)}-3d.html"
        export_html(self.plan, self.rules, p, rules_name=self._rules_name())
        opened = False
        if not os.environ.get("FLOORPLAN_NO_BROWSER"):
            opened = webbrowser.open(p.resolve().as_uri())
        return {"file": str(p), "opened_in_browser": opened, "rule_errors": s["error_count"]}
