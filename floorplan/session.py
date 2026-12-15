"""One open plan and the edits allowed on it. The MCP server, the CLI and any future UI share this."""

from __future__ import annotations

import os
import re
import webbrowser
from pathlib import Path

import yaml

from .export import export_dwg, export_dxf, render_png
from .ifc_export import export_ifc
from .model3d import build_model3d
from .render3d import VIEWS, export_glb
from .render3d import render_png as render_png_3d
from .viewer import export_html
from . import furniture as FU
from .model import (
    DOOR_STYLES, OUTSIDE, SIDES, WINDOW_STYLES, Door, Furniture, Plan, Room, Stair, Storey, Window, clear_area_m2, clear_size,
    door_height, elevation, floor_to_floor, storey_count, storey_name, window_span,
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
        return {"saved_to": str(self.path)}

    def _autosave(self) -> None:
        if self.path is None:
            self.path = self.workdir / f"{_slug(self.plan.name)}.json"
        self.plan.save(self.path)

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
        rooms = []
        for r in p.rooms:
            w, d = clear_size(p, r, R)
            rooms.append({
                "name": r.name, "type": r.type, "storey": storey_name(p, r.storey),
                "centreline": {"x": r.x, "y": r.y, "width": r.w, "depth": r.h, "x2": r.x2, "y2": r.y2},
                **({"parts": [{"part": i + 1, "x": q[0], "y": q[1], "width": q[2], "depth": q[3]} for i, q in enumerate(r.parts)]}
                   if r.parts else {}),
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
    def add_room(self, name: str, type: str, x: float, y: float, width: float, depth: float, storey: int | str | None = None) -> dict:
        if self.plan.has_room(name):
            raise ValueError(f"a room named {name!r} already exists")
        if name.lower() == OUTSIDE:
            raise ValueError("'outside' is reserved")
        self.plan.rooms.append(Room(name, type.lower(), float(x), float(y), float(width), float(depth), self._storey(storey)))
        return self._after_edit(f"added room {name}")

    def extend_room(self, name: str, x: float, y: float, width: float, depth: float) -> dict:
        """Add a rectangle to a room, making it L-, T- or U-shaped: it must share an edge with the room."""
        r = self.plan.room(name)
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
                    x: float | None = None, y: float | None = None, width: float | None = None, depth: float | None = None) -> dict:
        r = self.plan.room(name)
        dx = float(x) - r.x if x is not None else 0.0
        dy = float(y) - r.y if y is not None else 0.0
        for attr, val in (("x", x), ("y", y), ("w", width), ("h", depth)):
            if val is not None:
                setattr(r, attr, float(val))
        if dx or dy:  # moving a room moves all of it, its other parts too
            r.parts = [[p[0] + dx, p[1] + dy, p[2], p[3]] for p in r.parts]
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
        if b == OUTSIDE and (not side or side.upper() not in SIDES):
            raise ValueError("a door to outside needs side = N, S, E or W of room_a")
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
        if side.upper() not in SIDES:
            raise ValueError("side must be N, S, E or W")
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
                  first_flight: int | None = None) -> dict:
        r = self.plan.room(room)
        if direction.upper() not in SIDES:
            raise ValueError("direction must be N, S, E or W: the way you walk up the first flight")
        if shape.lower() not in {x.lower() for x in SHAPES}:
            raise ValueError(f"shape must be one of {SHAPES}")
        if side.lower() not in ("left", "right"):
            raise ValueError("side must be 'left' or 'right'")
        st = Stair(self.plan.next_id("ST"), r.name, direction.upper(), {"u": "U", "l": "L"}.get(shape.lower(), "straight"),
                   side.lower(), float(width) if width else None, float(tread) if tread else None,
                   float(start) if start is not None else None, int(first_flight) if first_flight else None)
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
                      label: str = "") -> dict:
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
                      facing, float(height) if height else None, label)
        self._place(f, against, position, x, y)
        self.plan.furniture.append(f)
        out = self._after_edit(f"added {info['label'].lower()} {f.id} in {r.name}")
        out["id"] = f.id
        out["furniture"] = self._furniture_summary(f)
        return out

    def update_furniture(self, fid: str, room: str | None = None, kind: str | None = None, against: str | None = None,
                         position: float | None = None, x: float | None = None, y: float | None = None,
                         facing: str | None = None, width: float | None = None, depth: float | None = None,
                         height: float | None = None, label: str | None = None) -> dict:
        f = self._furniture(fid)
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
            if facing != f.facing:  # turn the piece, and the drawing's lines with it
                if (f.facing in ("N", "S")) != (facing in ("N", "S")):
                    f.w, f.d = f.d, f.w
                f.outline = [FU.turn(ln, f.facing, facing) for ln in f.outline]
                f.shape = FU.turn(f.shape, f.facing, facing)
                f.facing = facing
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

    def _item(self, item_id: str) -> Door | Window | Stair | Furniture:
        for it in [*self.plan.doors, *self.plan.windows, *self.plan.stairs, *self.plan.furniture]:
            if it.id.lower() == item_id.lower():
                return it
        raise KeyError(f"no door, window, stair or furniture with id {item_id!r}")

    def update_item(self, item_id: str, **changes) -> dict:
        it = self._item(item_id)
        if isinstance(it, Furniture):
            return self.update_furniture(it.id, **{k: v for k, v in changes.items() if k in (
                "room", "kind", "against", "position", "x", "y", "facing", "width", "depth", "height", "label")})
        allowed = {"width", "position", "side", "kind", "swing_into", "hinge", "room", "room_a", "room_b",
                   "direction", "shape", "tread", "start", "first_flight", "style", "height", "sill", "part"}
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
            if k == "direction":
                v = v.upper()
            if k == "shape":
                v = {"u": "U", "l": "L"}.get(v.lower(), "straight")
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
        else:
            self.plan.windows.remove(it)
        return self._after_edit(f"removed {it.id}")

    # ---- output ---------------------------------------------------------------
    def preview(self, path: str | None = None, dpi: int = 110) -> Path:
        p = self._here(path) if path else self.workdir / f"{_slug(self.plan.name)}.png"
        return render_png(self.plan, self.rules, p, dpi=dpi)

    def export(self, path: str | None = None, fmt: str = "dxf", force: bool = False) -> dict:
        s = self.check()
        if not s["ok"] and not force:
            return {"exported": False, "reason": f"{s['error_count']} rule errors; fix them or pass force=true", "errors": s["errors"]}
        fmt = fmt.lower()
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
        return render_png_3d(model, p, view=view, title=f"{self.plan.name}{cut}")

    def export_3d(self, fmt: str = "html", path: str | None = None, force: bool = False, inline_engine: bool = True) -> dict:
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
        s = self.check()
        p = self._here(path) if path else self.workdir / f"{_slug(self.plan.name)}-3d.html"
        export_html(self.plan, self.rules, p, rules_name=self._rules_name())
        opened = False
        if not os.environ.get("FLOORPLAN_NO_BROWSER"):
            opened = webbrowser.open(p.resolve().as_uri())
        return {"file": str(p), "opened_in_browser": opened, "rule_errors": s["error_count"]}
