"""MCP server: lets Claude (or any MCP client) build a floor plan one tool call at a time."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

import functools
import os
import sys
import urllib.parse

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import furniture as FU
from .session import PlanSession

INSTRUCTIONS = """\
Floor plan engine. It draws a plan from rooms, doors and windows, checks it against a rules
file, and exports AutoCAD-compatible DXF (and DWG if the ODA File Converter is installed).

Coordinates: millimetres, origin bottom-left, x = east, y = north. North is up in the drawing.
A room is a rectangle measured on WALL CENTRELINES. Rooms should tile the footprint edge to edge:
a shared edge becomes an interior wall, an unshared edge becomes an exterior wall. Walls are
never drawn by hand. Clear (carpet) sizes are smaller than centreline sizes by half the wall
thickness on each side, and the rules apply to clear sizes.

Work in this order:
1. get_rules: read the limits (min areas, widths, window ratio, door widths, forbidden adjacencies).
2. new_plan, then add_room for every room. Use get_plan to read back the coordinates.
3. add_door for every connection (room_b='outside' plus side for the entrance), add_window on outside walls.
4. validate, fix every error, then preview and look at the image.
5. export. Export refuses while errors remain unless force=true; say so if you force it.
6. For 3D: preview_3d to look at the model (cut_height_mm ~1400 shows the layout like a dollhouse),
   then export_3d: html (interactive viewer, one file, works offline), glb (Blender, web, phones)
   or ifc (BIM: Revit, ArchiCAD, BIMvision). Heights come from the rules' model3d section.
Doors swing into room_a unless swing_into says otherwise; position 0..1 places the door's centre along the shared wall.
A room that isn't a rectangle (an L-shaped living-dining, a T-shaped hall): add_room its main rectangle, then
extend_room the rest, edge to edge; no wall goes where its parts meet. Windows and outside doors on an added
part's walls take part=<its number>.
Doors and windows each have a style and may have their own size: a double or sliding door, a French door to a
balcony, a high ventilator in a bathroom, a kitchen window with a higher sill (add_door / add_window style, height,
sill; update_item changes them). The rules give the usual sizes.

Furniture: add_furniture(room, kind, against='N') puts a piece with its back to that wall, facing into the room;
position 0..1 slides it along the wall. Or give x, y: its centre in mm from the room's inside south-west corner.
It shows in the plan, the DXF (layer A-FURN) and in 3D. validate warns when a piece blocks a doorway or
sticks through a wall. update_furniture moves, turns (facing) or resizes it; remove_item deletes it.
When a piece isn't in the built-in list (a pooja unit, a swing, a bar, a bunk bed), make it with
add_furniture_kind: its size, and its 3D shape as boxes and cylinders; look at the picture it returns and
make it again with the same name to fix it. Then add_furniture places it like any other kind.

More than one storey:
- add_storey for each floor above the ground floor, then add_room(..., storey=1) etc. Every storey uses
  the same x/y grid; stack rooms over each other so walls line up.
- A staircase is a room of type 'staircase' on the lower storey, with add_stair in it. The engine works out
  risers from the floor-to-floor height; add_stair returns the clear size the stair needs. Put a room on the
  storey above over the whole staircase room (e.g. a 'staircase' landing) so the stair has somewhere to
  arrive; the floor above gets a hole over the flights automatically. Doors never join rooms on different
  storeys; the stair does. A door into the stair room must not open onto a flight (rule 'stairwell'):
  place it beside the bottom landing on the lower floor and beside the top landing on the upper floor.
- preview_3d takes storey= to cut through that floor; the DXF lays the storeys out side by side.

The plans folder and the app:
- list_files shows every file in the user's plans folder, grouped by plan; view_file(path) returns a picture
  of one and what it holds (rooms and rule check for a plan, layers for a DXF, contents of a GLB or IFC).
  Use them when the user mentions earlier work ("the house from yesterday", "that DXF"); open_plan to edit one.
- open_studio opens the app in the user's browser: the same files with a page each, the rules to change, and
  materials. open_studio(file=...) opens it at one file's page.

Starting from an existing 2D plan:
- A DXF/DWG-exported DXF file: import_dxf(path). It reads either room outlines (closed polylines or
  hatches) or, for the usual architect's drawing, walls drawn as pairs of lines with rooms only labelled:
  then it finds each room from its label (using a size written in the label, such as 15'-3"X13'-0", to
  split open-plan areas), plus doors (door blocks in wall gaps), openings, windows (window layer) and the
  staircase (stair layer: its treads give the stair's shape, direction, width and tread, so it is built in
  3D straight away). Look at the picture it returns: the original drawing with the rooms found in
  red. Then check its report: size_check (found vs labelled sizes), rooms_with_no_way_in, problems.
  Fix what differs with update_room / add_door, and ask the user about anything the drawing leaves open.
  Furniture and fixtures in the drawing come in too, keeping the drawing's own lines; its report lists the
  kinds it guessed. get_plan lists each piece; fix a wrong kind with update_furniture(id, kind=...).
- An image or PDF of a plan shared in the chat: read it yourself. Take room names and dimensions written
  on it (convert feet-inches to mm); if none are written, ask the user for one real length and scale from
  it. Lay rooms out edge to edge on wall centre lines with add_room, then doors, windows and stairs.
  Then preview and compare with the original image, and fix differences.
- open_3d writes the interactive 3D viewer and opens it in the user's browser: use it whenever the user
  wants to see or walk around the model.

Rules, materials and the Studio:
- The rules come in layers: the built-in defaults, a rules file from the library (Studio/rules.yaml is "Default"),
  and, when a project is open, that project's own changes. set_rule changes one rule by its dotted key (get_rules
  shows them all), e.g. set_rule('walls.exterior_mm', 200), set_rule('room_types.bedroom.min_area_m2', 10), or a
  new room type: set_rule('room_types.pooja', {fill: [250, 220, 150]}).
  With a project open, set_rule changes that project only (other projects keep their rules); pass
  scope='rules_file' only when the user wants the shared rules file changed, for every project using it.
  reset_rule undoes a change (a project's change goes back to its rules file's value).
  save_rules_file(name) keeps a project's rules as a new named rules file in the library, for other projects.
  Tell the user what changed and where (this project, or the rules file).
- What the 3D model is made of: list_materials shows the library and which material each part uses
  (walls, floors, doors, glass, stairs, rails, slabs; floors can differ per room type). set_finish changes it.
- add_material makes a new one, in one of three ways:
  * a pattern (wood, planks, tiles, bricks, marble, speckle, brushed, noise, solid) in colours you choose;
  * a drawing: design the texture yourself as shapes on one repeat (a square from 0 to 1, x right, y down):
    rect {x,y,w,h}, circle {cx,cy,r}, ellipse {cx,cy,rx,ry}, polygon {points}, line {points}, each with fill,
    stroke and width. Shapes crossing an edge wrap round, so it tiles. Use it for what the patterns can't do:
    herringbone or chevron floors, hexagon or fish-scale tiles, Moroccan or Athangudi motifs, parquet, terrazzo
    chips, wainscoting. add_material and update_material return a picture of 2 x 2 repeats: look at it and
    fix the drawing with update_material until it looks right (preview_3d shows only each material's average colour);
  * an image file on the user's computer (image_path: a photo of tiles, wood, stone...). Images attached in the
    chat are not on the user's disk; ask for the file's path, or draw it.
  size_mm is how wide one repeat is on the real surface (tiles pattern = 2 x 2 tiles, so 600 mm tiles ->
  size_mm 1200; a drawing of 4 x 4 tiles of 300 mm -> 1200).
- update_material changes a material (name, colours, size, shine, or a new pattern / drawing / image); every
  part and project using it changes too. delete_material removes one of the user's materials (only when they ask);
  whatever used it goes back to its default.
- open_studio opens the Studio in the user's browser: a page where they can see and change the rules,
  pick and upload materials, and watch the 3D model change. Offer it when they want to browse or fiddle.
"""

mcp = MCPServer("floorplan-cad", instructions=INSTRUCTIONS)
S = PlanSession()
if os.environ.get("FLOORPLAN_PLAN"):  # the app's Claude panel: carry on with the plan the chat was working on
    try:
        S.open_plan(os.environ["FLOORPLAN_PLAN"])
    except Exception as e:  # noqa: BLE001 -- a broken file must not stop the tools from starting
        print(f"[server] could not open {os.environ['FLOORPLAN_PLAN']}: {e}", file=sys.stderr)


def tool(fn):
    """Register a tool; turn expected failures into errors whose text the model can read."""

    @functools.wraps(fn)
    def run(*args, **kwargs):
        try:
            S.refresh_rules()
            return fn(*args, **kwargs)
        except (ValueError, KeyError, RuntimeError, FileNotFoundError) as e:
            raise ToolError(e.args[0] if e.args else str(e)) from e

    return mcp.tool()(run)


def _j(d) -> str:
    return json.dumps(d, indent=1, ensure_ascii=False)


@tool
def get_rules() -> str:
    """The rules in force (layers, colours, label format, room minimums, door widths, adjacency), as YAML. With a
    project open, the first lines say which rules file it uses and what the project changes on top of it."""
    from .paths import active_rules_name, project_dir, project_info
    from .rules import _flat_keys, project_rule_changes

    S.refresh_rules()
    head = ""
    if project_dir() is not None:
        own = _flat_keys(project_rule_changes())
        head = (f"# Project {project_info().get('name') or project_dir().name!r} uses the rules file {active_rules_name()!r}"
                f"{'; its own changes: ' + ', '.join(own) if own else ', with no changes of its own'}.\n")
    return head + S.rules_text()


@tool
def new_plan(name: str, plot_width_mm: float | None = None, plot_depth_mm: float | None = None, rules_file: str | None = None) -> str:
    """Start a new empty plan. Optional plot size (the building must fit inside it). Optional rules YAML path merged over the defaults."""
    return _j(S.new_plan(name, plot_width_mm, plot_depth_mm, rules_file))


@tool
def open_plan(path: str) -> str:
    """Open a plan JSON file saved earlier."""
    return _j(S.open_plan(path))


@tool
def save_plan(path: str | None = None) -> str:
    """Save the plan as JSON (it is also autosaved after every edit)."""
    return _j(S.save_plan(path))


@tool
def import_dxf(path: str, layer: str | None = None, units: Literal["mm", "cm", "m", "inches", "feet"] | None = None,
               walls: Literal["auto", "inner_face", "centreline"] = "auto", split_storeys: bool = False,
               name: str | None = None, method: Literal["auto", "outlines", "walls"] = "auto") -> list:
    """Start a new plan from a DXF drawing (from AutoCAD or any CAD program; DWG must be saved as DXF first).
    Returns a picture of the original drawing with the rooms found outlined in red, and a report.
    method: "outlines" for rooms drawn as closed shapes; "walls" for drawings whose walls are pairs of lines and
    rooms are only labels (most architects' drawings: this also reads doors, windows and the staircase);
    "auto" tries both and keeps the better. layer: only read outlines (or walls) on matching layers (wildcards ok).
    units: override the drawing's units. walls: outlines on inside faces of walls or on centre lines (auto detects).
    split_storeys: the drawing shows several floors side by side in model space."""
    rep = S.import_dxf(path, layer, units, walls, split_storeys, name, method)
    pic = rep.get("drawing_picture")
    return ([Image(path=pic)] if pic else []) + [_j(rep)]


@tool
def open_3d() -> str:
    """Write the interactive 3D viewer (orbit, floors, cut height) and open it in the user's web browser."""
    return _j(S.open_3d())


@tool
def open_studio(file: str | None = None) -> str:
    """Open the app (the Studio) in the user's browser: every file in the plans folder with a page for each,
    the rules to see and change, materials to pick or upload, live 3D of the current plan.
    file: open it at this file's page (a path from list_files)."""
    from . import library as LIB
    from .studio import start

    page = ""
    if file:
        page = "?file=" + urllib.parse.quote(LIB.rel(LIB.resolve(file)))
    return _j({"studio": start(str(S.path) if S.path and S.path.exists() else None, page=page),
               "note": "Running for as long as Claude is. Changes there apply to your next tool call too."})


@tool
def list_files() -> str:
    """Every file in the user's plans folder, grouped by the plan it belongs to, newest first: plans (.json),
    CAD drawings (.dxf), pictures, 3D viewers (.html), 3D models (.glb) and BIM models (.ifc). Use view_file to
    look at one, open_plan to edit a plan, open_studio(file=...) to show one to the user."""
    from . import library as LIB

    return _j({"folder": str(LIB.root()), "groups": LIB.list_files()})


@tool
def view_file(path: str, three_d: bool = False) -> list:
    """Look at a file in the plans folder (a path or file name from list_files): returns a picture of it and what
    it holds. A plan: drawn in 2D (three_d=true: in 3D), with rooms, areas and the rule check. A DXF: rendered,
    with its layers. A GLB/IFC/3D viewer: the plan it was made from, in 3D, and what the file contains."""
    from . import library as LIB

    p = LIB.resolve(path)
    info = LIB.describe(p)
    out: list = []
    try:
        pic = LIB.picture(p, three_d=three_d)
    except Exception as e:  # noqa: BLE001  (the summary is still worth having)
        pic, info["picture_problem"] = None, str(e)
    if pic is not None:
        out.append(Image(path=str(pic)))
    out.append(_j(info))
    return out


@tool
def set_rule(key: str, value: Any, scope: Literal["project", "rules_file"] | None = None) -> str:
    """Change one rule by dotted key, e.g. 'walls.exterior_mm' = 200, 'room_types.kitchen.min_area_m2' = 6,
    'model3d.door_height_mm' = 2700, 'labels.format' = '{NAME}\n{AREA:.1f} m²'. New entries are allowed under
    room_types and materials. With a project open the change is that project's own (the default, scope='project');
    scope='rules_file' changes the shared rules file instead, for every project using it. With no project open it
    goes to the rules file. Re-checks the open plan against the new rules."""
    from .rules import set_rule as _set

    out = _set(key, value, scope=scope)
    S.refresh_rules()
    if S.plan.rooms:
        out["plan_check"] = {k: v for k, v in S.check().items() if k in ("ok", "error_count", "warning_count")}
    return _j(out)


@tool
def reset_rule(key: str, scope: Literal["project", "rules_file"] | None = None) -> str:
    """Undo a change to a rule (or a whole section, e.g. 'room_types.bedroom' or 'finishes'). With a project open
    it undoes the project's own change (back to its rules file's value); scope='rules_file' puts the rules file's
    value back to the built-in default instead."""
    from .rules import reset_rule as _reset

    out = _reset(key, scope=scope)
    S.refresh_rules()
    return _j(out)


@tool
def save_rules_file(name: str) -> str:
    """Keep the open project's rules (its rules file plus its own changes) as a new named rules file in the library,
    and switch the project to it, so other projects can pick the same rules. Only with a project open."""
    from .rules import save_project_rules_as

    out = save_project_rules_as(name)
    S.refresh_rules()
    return _j(out)


@tool
def list_materials() -> str:
    """The material library (id, name, what it suits, pattern or image, repeat size) and which material each
    part of the 3D model uses (finishes)."""
    from . import materials as M

    d = M.describe(S.rules)
    return _j({"finishes": d["finishes"], "parts": d["slots"], "patterns": d["patterns"],
               "materials": {k: {x: v[x] for x in ("name", "kind", "source", "color", "size_mm", "opacity")} for k, v in d["materials"].items()}})


@tool
def set_finish(part: Literal["walls", "floors", "doors", "glass", "stairs", "rails", "slabs"], material: str | None,
               room_type: str | None = None) -> str:
    """Use a material (an id from list_materials) for a part of the 3D model. material=None goes back to the
    plain colour (for floors: each room's colour from the 2D plan). room_type: only for floors, e.g. bathroom."""
    from .studio import set_finish as _finish

    out = _finish(part, material, room_type)
    S.refresh_rules()
    return _j(out)


Pattern = Literal["solid", "noise", "wood", "planks", "tiles", "bricks", "marble", "speckle", "brushed"]


def _restyle() -> None:
    """The open project's 3D viewers (HTML files) follow a changed material."""
    from .paths import project_dir

    if project_dir() is not None:
        from .projects import restyle_viewers

        restyle_viewers(project_dir(), S.rules)


@tool
def add_material(name: str, pattern: Pattern | None = None,
                 colors: list[str] | None = None, image_path: str | None = None, drawing: dict | None = None, size_mm: float = 1000,
                 roughness: float = 0.8, metalness: float = 0.0, opacity: float = 1.0,
                 kind: Literal["any", "walls", "floors", "doors", "glass", "stairs", "rails"] = "any",
                 use_for: Literal["walls", "floors", "doors", "glass", "stairs", "rails", "slabs"] | None = None,
                 room_type: str | None = None) -> list:
    """Add a material to the user's library. One of: pattern + colors ('#rrggbb': main colour, then
    grout/grain/vein colour; speckle takes a third); drawing (a texture you design: {"background": "#rrggbb",
    "shapes": [{"type": "rect"|"circle"|"ellipse"|"polygon"|"line", ...}], "noise": 0..0.5}, on a 0..1 square,
    x right, y down; rect x,y,w,h; circle cx,cy,r; ellipse cx,cy,rx,ry; polygon/line points [[x,y],...]; fill,
    stroke, width); or image_path (a texture photo on the user's computer). Returns a picture of the texture.
    size_mm: real width of one repeat. roughness 0 = mirror-shiny, 1 = matt; opacity < 1 for glass.
    use_for (+ room_type for floors) puts it to use straight away."""
    from .studio import add_material as _add

    if image_path and not Path(image_path).exists():
        raise ValueError(f"no file at {image_path}")
    mid = _add(name, pattern=None if image_path or drawing else pattern, colors=colors, image=image_path, drawing=drawing, size_mm=size_mm,
               roughness=roughness, metalness=metalness, opacity=opacity, kind=kind, use_for=use_for, room_type=room_type)
    S.refresh_rules()
    if use_for:
        _restyle()
    return _swatch(mid, {"added": mid, "used_for": use_for})


def _swatch(mid: str, info: dict) -> list:
    from . import materials as M

    return [Image(path=str(M.swatch(S.rules, mid))), _j({**info, "picture": "2 x 2 repeats of the texture"})]


@tool
def update_material(material: str, name: str | None = None, pattern: Pattern | None = None,
                    colors: list[str] | None = None, drawing: dict | None = None, image_path: str | None = None,
                    size_mm: float | None = None, roughness: float | None = None, metalness: float | None = None,
                    opacity: float | None = None,
                    kind: Literal["any", "walls", "floors", "doors", "glass", "stairs", "rails"] | None = None) -> list:
    """Change a material in the library (an id from list_materials); give only what changes. colors alone
    recolours a pattern material; a new pattern, drawing or image_path replaces how its texture is made (a
    drawing in the same form as add_material's). Everything that uses it changes too. A built-in material can be
    changed as well; delete_material puts it back."""
    from .studio import update_material as _update

    if image_path and not Path(image_path).exists():
        raise ValueError(f"no file at {image_path}")
    out = _update(material, name=name, pattern=pattern, colors=colors, drawing=drawing, image=image_path,
                  size_mm=size_mm, roughness=roughness, metalness=metalness, opacity=opacity, kind=kind)
    S.refresh_rules()
    _restyle()
    return _swatch(material, out)


@tool
def delete_material(material: str) -> str:
    """Delete one of the user's materials from the library (only when they ask). Parts that used it, in any project
    or rules file, go back to their default. For a built-in material it undoes the user's changes to it instead."""
    from .studio import delete_material as _delete

    out = _delete(material)
    S.refresh_rules()
    _restyle()
    return _j(out)


@tool
def get_plan() -> str:
    """The whole plan: rooms with centreline rectangles and clear sizes/areas, doors, windows, rule status."""
    return _j(S.describe())


@tool
def add_storey(name: str | None = None, height_mm: float | None = None) -> str:
    """Add a storey on top of the building (the ground floor, storey 0, always exists).
    height_mm = floor-to-floor height of the new storey; omit to use the rules' default."""
    return _j(S.add_storey(name, height_mm))


@tool
def add_room(name: str, type: str, x: float, y: float, width: float, depth: float, storey: int | str = 0) -> str:
    """Add a room. x, y = bottom-left corner on wall centrelines (mm); width along x, depth along y.
    type should be one of the rules' room_types (living, bedroom, kitchen, bathroom, toilet, corridor, staircase, ...).
    storey = index (0 = ground) or storey name."""
    return _j(S.add_room(name, type, x, y, width, depth, storey))


@tool
def add_stair(room: str, direction: Literal["N", "S", "E", "W"], shape: Literal["U", "L", "straight"] = "U",
              side: Literal["left", "right"] = "left", width: float | None = None, tread: float | None = None,
              start: float | None = None, first_flight: int | None = None) -> str:
    """Put a stair in a staircase room; it climbs to the storey above. direction = the way you walk up the first
    flight, starting from the room's opposite edge (a landing is left there to step on). shape: U = two flights and a
    half landing, L = quarter landing, straight = one flight. side: U/L = which way it turns; straight = which wall it
    hugs. width and tread (going) default from the rules. start: mm from the room's start edge to the first step
    (default: a full landing). first_flight: U/L risers in the first flight (default: half).
    Returns risers, riser height and the clear size it needs."""
    return _j(S.add_stair(room, direction, shape, side, width, tread, start, first_flight))


@tool
def extend_room(name: str, x: float, y: float, width: float, depth: float) -> str:
    """Make a room L-, T- or U-shaped: add a rectangle (centreline mm, like add_room) that shares an edge with it.
    No wall is drawn where the room's own parts meet; its area, floor and outline are the whole shape. Returns the
    part's number (1, 2 ...) for windows and outside doors on that part's walls (add_window / add_door part=)."""
    return _j(S.extend_room(name, x, y, width, depth))


@tool
def remove_room_part(name: str, part: int) -> str:
    """Take a rectangle added with extend_room off a room (part 1, 2 ...). Its windows and outside doors go too."""
    return _j(S.remove_room_part(name, part))


@tool
def update_room(name: str, new_name: str | None = None, type: str | None = None, x: float | None = None,
                y: float | None = None, width: float | None = None, depth: float | None = None) -> str:
    """Move, resize, retype or rename a room. Only the fields given change."""
    return _j(S.update_room(name, new_name, type, x, y, width, depth))


@tool
def remove_room(name: str) -> str:
    """Delete a room and every door and window attached to it."""
    return _j(S.remove_room(name))


@tool
def add_door(room_a: str, room_b: str, width: float | None = None, position: float = 0.5,
             kind: Literal["door", "opening"] = "door", side: Literal["N", "S", "E", "W"] | None = None,
             swing_into: str | None = None, hinge: Literal["start", "end"] = "start",
             style: Literal["single", "double", "sliding", "french"] = "single", height: float | None = None,
             part: int = 0) -> str:
    """Add a door (leaf and swing) or an opening (gap, no leaf) in the wall two rooms share.
    room_b='outside' makes an exterior door and then side (of room_a) is required.
    width defaults from the rules. position 0..1 = where the centre sits along the shared wall (from west or south).
    style: single (one leaf), double (two leaves, e.g. a 1500 mm main door), sliding (two panels in the wall, no
    swing: balconies, wardrobes, tight spots) or french (two glazed leaves, to a garden or balcony).
    height: this door's own height in mm (default: the rules' model3d.door_height_mm).
    part: for a door to outside from an L-shaped room, which of its rectangles the side belongs to (0 = the main one)."""
    return _j(S.add_door(room_a, room_b, width, position, kind, side, swing_into, hinge, style, height, part))


@tool
def add_window(room: str, side: Literal["N", "S", "E", "W"], width: float | None = None, position: float = 0.5,
               style: Literal["casement", "sliding", "fixed", "ventilator", "french"] = "casement",
               height: float | None = None, sill: float | None = None, part: int = 0) -> str:
    """Add a window on an outside wall of a room. position 0..1 along that side (from west or south).
    style: casement (opening sashes), sliding, fixed (glass that doesn't open), ventilator (small and high, for a
    bathroom or a stair: 450 mm tall, its top at the door heads, 600 mm wide by default) or french (glass down to the
    floor, door height). height and sill (mm above the floor) give this window its own size, e.g. a kitchen
    window over a counter: sill 1050; a high bedroom window: sill 1500, height 600. Unset: the style's usual size.
    part: for an L-shaped room, which of its rectangles the side belongs to (0 = the main one, 1.. from extend_room)."""
    return _j(S.add_window(room, side, width, position, style, height, sill, part))


@tool
def update_item(item_id: str, width: float | None = None, position: float | None = None, side: str | None = None,
                kind: str | None = None, swing_into: str | None = None, hinge: str | None = None,
                style: str | None = None, height: float | None = None, sill: float | None = None,
                part: int | None = None, direction: str | None = None, shape: str | None = None, tread: float | None = None,
                start: float | None = None, first_flight: int | None = None) -> str:
    """Change a door (D1 ...), window (W1 ...), stair (ST1 ...) or piece of furniture (F1 ...). Only the fields
    given change. Doors take style (single, double, sliding, french) and height; windows take style (casement,
    sliding, fixed, ventilator, french), height and sill (height 0 / sill -1: back to the usual).
    Stairs take width, side, direction, shape, tread, start and first_flight."""
    return _j(S.update_item(item_id, width=width, position=position, side=side, kind=kind, swing_into=swing_into,
                            hinge=hinge, style=style, height=height, sill=sill, part=part, direction=direction, shape=shape,
                            tread=tread, start=start, first_flight=first_flight))


@tool
def remove_item(item_id: str) -> str:
    """Delete a door, window, stair or piece of furniture by id."""
    return _j(S.remove_item(item_id))


FurnitureKind = str  # a built-in kind (furniture.KINDS) or one of the user's own (furniture_kinds in the rules)
Side = Literal["N", "S", "E", "W"]


@tool
def add_furniture(room: str, kind: FurnitureKind, against: Side | None = None, position: float = 0.5,
                  x: float | None = None, y: float | None = None, facing: Side | None = None,
                  width: float | None = None, depth: float | None = None, height: float | None = None,
                  label: str = "") -> str:
    """Put a piece of furniture or a fixture in a room.
    against: the wall its back goes to (it then faces into the room); position 0..1 slides it along that wall
    (from west or south). Or x, y: its centre in mm from the room's inside south-west corner.
    facing: the way its front faces (a bed's foot, a sofa's seat, a WC's bowl).
    width is along its front, depth front to back; both default to the kind's usual size.
    kind: one of bed, single_bed, sofa, armchair, coffee_table, dining_table, table, chair, desk, wardrobe, tv_unit,
    storage, counter, fridge, washing_machine, wc, basin, shower, bathtub, plant, furniture, or one of the user's
    own (add_furniture_kind makes one; list_furniture_kinds shows them all)."""
    return _j(S.add_furniture(room, kind, against, position, x, y, facing, width, depth, height, label))


@tool
def update_furniture(furniture_id: str, room: str | None = None, kind: FurnitureKind | None = None,
                     against: Side | None = None, position: float | None = None, x: float | None = None,
                     y: float | None = None, facing: Side | None = None, width: float | None = None,
                     depth: float | None = None, height: float | None = None, label: str | None = None) -> str:
    """Move, turn, resize or re-kind a piece of furniture (F1 ...). Only the fields given change.
    Turning keeps a drawing's own lines (turned with it); a new width or depth swaps them for the usual symbol."""
    return _j(S.update_furniture(furniture_id, room, kind, against, position, x, y, facing, width, depth, height, label))


@tool
def list_furniture_kinds() -> str:
    """Every kind of furniture: the built-in ones and the user's own (with their size, label and parts)."""
    kinds = FU.all_kinds(S.rules)
    return _j({k: {"label": v["label"], "size_mm": [v["w"], v["d"], v["h"]], "slot": v["slot"],
                   **({"own": True, "parts": len(v.get("parts") or [])} if v.get("custom") else {})} for k, v in kinds.items()})


def _piece_picture(kind: str) -> Path:
    """A 3D picture of one piece of a kind, standing alone in a small room."""
    from .model import Furniture, Plan, Room
    from .model3d import build_model3d
    from .paths import studio_dir
    from .render3d import render_png

    info = FU.kind_info(kind, S.rules)
    w, d = info["w"], info["d"]
    rules = {**S.rules, "model3d": {**S.rules["model3d"], "wall_height_mm": max(400.0, info["h"] * 0.25)}}
    plan = Plan(name=info["label"], rooms=[Room("Room", "living", 0, 0, w + 1400, d + 1400)])
    plan.furniture.append(Furniture("F1", "Room", kind, (w + 1400) / 2 - 115, (d + 1400) / 2 - 115, w, d, "S"))
    f = studio_dir() / "cache" / f"piece-{kind}.png"
    f.parent.mkdir(parents=True, exist_ok=True)
    return render_png(build_model3d(plan, rules), f, view="dollhouse", size=(700, 560), title=info["label"], labels=False)


@tool
def add_furniture_kind(name: str, width: float, depth: float, height: float, label: str | None = None,
                       slot: Literal["furniture", "upholstery", "fixtures", "plants"] = "furniture",
                       parts: list[dict] | None = None, lines: list[list[list[float]]] | None = None,
                       scope: Literal["project", "rules_file"] | None = None) -> list:
    """Make a new kind of furniture the built-in list lacks (a pooja unit, a swing, a bar counter, a bunk bed),
    then add_furniture(room, kind=<its id>) places it. Sizes in mm: width along its front, depth front to back,
    height. parts: its 3D shape as boxes and cylinders, in fractions of the piece: {"shape": "box"|"cylinder",
    "u": from its left, "v": from its back (0) towards its front (1), "z": from the floor, "w", "d", "h": sizes,
    "slot": optional material slot}; none = one solid block. lines: extra plan lines [[u, v], ...] (the outline and
    each part's outline are drawn already). With a project open the kind belongs to that project (like set_rule);
    scope='rules_file' shares it. Making one with an id that exists replaces it. Returns a 3D picture of it."""
    from .rules import set_rule as _set

    kid = __import__("re").sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    if not kid:
        raise ValueError("give the kind a name, such as 'pooja unit'")
    if kid in FU.KINDS:
        raise ValueError(f"{kid!r} is a built-in kind; give yours another name")
    entry = FU.check_kind({"label": label or name, "w": width, "d": depth, "h": height, "slot": slot,
                           "parts": parts or [], "lines": lines or []})
    out = _set(f"furniture_kinds.{kid}", entry, scope=scope)
    S.refresh_rules()
    return [Image(path=str(_piece_picture(kid))),
            _j({"kind": kid, "label": entry["label"], "size_mm": [entry["w"], entry["d"], entry["h"]],
                "parts": len(entry["parts"]), "saved_to": out["scope"],
                "next": f"add_furniture(room, kind='{kid}', against=...)"})]


@tool
def remove_furniture_kind(kind: str, scope: Literal["project", "rules_file"] | None = None) -> str:
    """Remove one of the user's own furniture kinds. Pieces of that kind already placed stay, as plain blocks."""
    from .rules import reset_rule as _reset

    if kind in FU.KINDS:
        raise ValueError("built-in kinds can't be removed")
    out = _reset(f"furniture_kinds.{kind}", scope=scope)
    S.refresh_rules()
    if not out.get("reset"):
        raise ValueError(f"no kind {kind!r} of the user's here" + ("" if scope else "; try scope='rules_file'"))
    return _j(out)


@tool
def validate() -> str:
    """Check the plan against every rule. Errors block export; warnings do not."""
    return _j(S.check())


@tool
def preview(dpi: int = 110) -> list:
    """Render the plan's DXF to a PNG and return the image, so you can see what AutoCAD will show."""
    path = S.preview(dpi=dpi)
    s = S.check()
    return [Image(path=str(path)), f"Preview saved to {path}. {s['error_count']} errors, {s['warning_count']} warnings."]


@tool
def export(path: str | None = None, format: Literal["dxf", "dwg"] = "dxf", force: bool = False) -> str:
    """Write the drawing file. Refuses while rule errors remain unless force=true."""
    return _j(S.export(path, format, force))


@tool
def preview_3d(view: Literal["dollhouse", "dollhouse_sw", "dollhouse_ne", "dollhouse_nw", "top", "south"] = "dollhouse",
               cut_height_mm: float | None = 1400, storey: int | str = 0) -> list:
    """Render the 3D model to a PNG and return it. cut_height_mm slices the building like a dollhouse at that height
    above the floor of `storey` (everything above is removed); pass null for the whole building."""
    path = S.preview_3d(view, cut_height_mm, storey=storey)
    return [Image(path=str(path)), f"3D preview saved to {path}."]


@tool
def export_3d(format: Literal["html", "glb", "ifc", "dxf"] = "html", path: str | None = None, force: bool = False,
              inline_engine: bool = True) -> str:
    """Write the 3D model. html = interactive viewer in one file (inline_engine=false loads three.js from a CDN instead,
    for a much smaller file); glb = glTF for Blender/web/phones; ifc = IFC4 BIM with walls, doors, windows and rooms;
    dxf = the 3D model as a CAD file for AutoCAD/BricsCAD (a MESH per part, a layer per storey and kind, millimetres).
    Refuses while rule errors remain unless force=true."""
    return _j(S.export_3d(format, path, force, inline_engine))


# ---- ready-made prompts: Claude Desktop lists them in the chat's + menu under Floor Plan CAD -----------------

def _file_hint(name: str) -> str:
    name = (name or "").strip()
    return f"the file '{name}' (find it with list_files if it isn't a full path)" if name else \
        "the file I mean: run list_files and, if it isn't obvious which one, ask me"


@mcp.prompt(title="Make a floor plan", description="Draw a new rule-checked plan from a short brief, then show it in 2D and 3D.")
def make_plan(brief: str, plot: str = "", storeys: str = "1") -> str:
    """brief: what you want, e.g. '3 bedroom house, open kitchen'. plot: size, e.g. '12 x 18 m' (optional)."""
    return f"""Make a floor plan with the Floorplan CAD tools.

Brief: {brief}
Plot: {plot or "not given: pick a sensible size for the brief and tell me what you chose"}
Storeys: {storeys or "1"}

Steps:
1. get_rules, and keep to its limits (room areas and widths, windows, doors, which rooms may connect).
2. new_plan, add every room (and add_storey / add_stair for more floors), doors including the entrance, windows.
3. validate and fix every error; then preview and look at the picture yourself before showing me.
4. Add furniture that suits each room unless I said not to, and validate again.
5. save_plan, then preview_3d (cut ~1400 mm) and export_3d as html.
Finish with: the rooms and their clear areas, any warnings left, and the file names you saved."""


@mcp.prompt(title="Import a CAD drawing", description="Read a DXF from the plans folder into a plan, check it, and build the 3D model.")
def import_drawing(file: str = "") -> str:
    """file: the DXF's name in the plans folder (leave empty to pick from the folder)."""
    return f"""Import {_file_hint(file)} with the Floorplan CAD tools.

1. import_dxf on it. Look at the picture it returns: the drawing with the rooms it found in red.
2. Read the report: rooms found vs the sizes written in the drawing (size_check), anything skipped, the stairs and
   furniture it read. Tell me what looks wrong before fixing anything big.
3. validate; fix what is clearly an import slip, list what is a real rule problem in the design.
4. save_plan, then preview_3d and export_3d as html, glb and ifc.
Finish with a short table: rooms and areas, doors/windows/stairs/furniture counts, problems left."""


@mcp.prompt(title="Go through my files", description="List everything in the plans folder and summarise each plan, with its problems.")
def review_files(focus: str = "") -> str:
    """focus: anything to look for in particular (optional)."""
    return f"""Go through my Floorplan CAD plans folder.

1. list_files.
2. For every plan (.json), view_file it: note the rooms, total carpet area, storeys, and the rule check.
   For drawings (.dxf) not yet imported, view_file them and say whether they look importable.
3. Point out duplicates and old versions (same plan, older file), and files with no plan behind them.
{f"Pay particular attention to: {focus}" if focus else ""}
Answer with one line per plan (name, rooms, area, errors/warnings), then what you suggest I do next.
Don't change or delete anything."""


@mcp.prompt(title="Make it 3D", description="Turn a plan in the folder into a 3D viewer, a GLB for Blender and an IFC for BIM.")
def make_3d(plan: str = "", materials: str = "") -> str:
    """plan: the plan's file name (optional). materials: e.g. 'oak floors, grey tiles in bathrooms' (optional)."""
    return f"""Make 3D models of {_file_hint(plan)} with the Floorplan CAD tools.

1. open_plan it (if it's a DXF, import_dxf it first).
{f"2. Set the materials: {materials} (list_materials, add_material if one is missing, set_finish)." if materials else "2. Keep the current materials."}
3. preview_3d with cut_height_mm 1400, and once more from the top; look at both.
4. export_3d as html, glb and ifc, then open_3d so I can turn it around.
Tell me what each file is for and where it is."""


@mcp.prompt(title="Check a plan", description="Check a plan against the rules and suggest fixes, without changing it.")
def check_plan(plan: str = "") -> str:
    """plan: the plan's file name (optional)."""
    return f"""Check {_file_hint(plan)} against the Floorplan CAD rules.

1. open_plan it, then validate. Also view_file it to see the drawing.
2. For each error and warning, explain it in plain words and say the smallest change that fixes it
   (which wall, door or room, by how much).
3. Note anything the rules don't catch but a person would (awkward circulation, a bedroom off the kitchen, a
   door hitting furniture).
Don't change the plan; ask me which fixes to make."""


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
