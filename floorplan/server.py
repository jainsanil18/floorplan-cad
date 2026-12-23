"""MCP server: lets Claude (or any MCP client) build a floor plan one tool call at a time."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Literal

import functools
import os
import sys
import urllib.parse

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import elements as EL
from . import furniture as FU
from . import materials as MAT
from . import style as STYLE_NOTES
from .model import Element
from .session import PlanSession

INSTRUCTIONS = """\
Floor plan engine. It draws a plan from rooms, doors and windows, checks it against a rules
file, and exports AutoCAD-compatible DXF (and DWG if the ODA File Converter is installed).

Coordinates: millimetres, origin bottom-left, x = east, y = north. North is up in the drawing.
A room is a rectangle measured on WALL CENTRELINES. Rooms should tile the footprint edge to edge:
a shared edge becomes an interior wall, an unshared edge becomes an exterior wall. Walls are
never drawn by hand. Clear (carpet) sizes are smaller than centreline sizes by half the wall
thickness on each side, and the rules apply to clear sizes.
A room of any other shape takes outline=[[x, y], [x, y, bulge], ...] instead of x/y/width/depth: slanting walls,
and a bulge (0 straight, 1 a half circle, positive outwards) for a curved one. Its windows go on a compass side
(N, NE ... NW) or edge:<n>; doors need a straight wall.

Work in this order:
1. get_rules: read the limits (min areas, widths, window ratio, door widths, forbidden adjacencies) and the
   user's style notes, and follow both. Told a lasting preference ("always", "I never want"): remember_preference.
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

Building elements (add_element, kinds as data in five buckets; list_element_kinds shows them):
- point: columns. at='junctions' puts one at every wall corner, T and cross ('exterior', 'corners'), or x, y;
  all_storeys=true stacks them. They join the walls on plan, set out the structural grid (1 2 3 west to east,
  A B C south to north; get_plan gives each column's grid reference) and become IfcColumns.
- wall: chajja over='W1' (or at='windows' for every window), loft room=..., side=...
- area: sunken_slab room='Bath' (floor drops 300), raised_platform rect=[x, y, w, d], shaft rect=... (cuts every
  floor above), roof_slab at='footprint' on the top storey.
- line: beam at='grid' (between neighbouring columns) or ends=['C1','C4'], parapet at='outline' on the top
  storey, compound_wall at='plot', railing path=[[x, y], ...].
- symbol: north_arrow, light_point at='rooms', ceiling_fan, switch_board, socket, tap, floor_trap (plan only).
validate checks each element against its kind's checks (inside, clear of openings and stairs, overlaps, stacked,
spacing, in one room, supported, span). Kinds the built-ins don't cover (a 300x600 column, a deep chajja, a
plinth beam, a custom symbol): define_element_kind, as data.

Drawings beyond the plan: schedule (door, window and element schedules, quantities; csv=true for files);
add_section(through='Stair') then preview(view='A'); preview/export(view='elevations'), style='render' for
colour and shadows. set_roof for a gable, hip or shed roof (view='roof' draws its plan); sun_study(latitude,
longitude, date, times) for the shadows by the hour. Door and window ids are
written on the plan to match the schedules. With a plot, the rules' site section (setbacks, max_fsi,
max_coverage_pct, max_height_mm) is checked, and get_plan returns the FSI and coverage.

Dimensions and levels are drawn by the engine (rules: dimensions.sides, strings, grid, internal_rooms,
internal_openings; storeys.plinth_mm for the ground's level). For anything more a builder needs, add_dimension(a, b)
between points or references ('C3', 'W1.start', 'grid:2'); it follows its items.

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
    fix the drawing with update_material until it looks right (preview_3d then shows it on the model);
  * an image file on the user's computer (image_path: a photo of tiles, wood, stone...). A picture attached in
    the app's chat comes with its path; without one, ask for the file's path, or draw it.
  size_mm is how wide one repeat is on the real surface (tiles pattern = 2 x 2 tiles, so 600 mm tiles ->
  size_mm 1200; a drawing of 4 x 4 tiles of 300 mm -> 1200).
- A material on one thing only (pool water, a timber deck, a green sofa, a granite counter): make it with
  add_material, then give its id as material= to add_element, update_item, add_furniture or update_furniture, or
  to define_element_kind / add_furniture_kind (and any single part of a piece) for all of that kind. Never
  repurpose a whole slot such as fixtures or upholstery for it. preview_3d shows the textures: look at it before
  saying a material is on. The user may also have moved things by hand in the app: get_plan has the latest.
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


def tool(title: str, *, read: bool = False, destructive: bool = False, idempotent: bool = False):
    """Register a tool with a display title and MCP annotations (read: changes nothing; destructive: can replace
    or delete what the user has; idempotent: calling again with the same arguments changes nothing more).
    Expected failures become errors whose text the model can read."""

    def register(fn):
        @functools.wraps(fn)
        def run(*args, **kwargs):
            try:
                S.refresh_rules()
                S.refresh_plan()
                return fn(*args, **kwargs)
            except (ValueError, KeyError, RuntimeError, FileNotFoundError) as e:
                raise ToolError(e.args[0] if e.args else str(e)) from e

        hints = ToolAnnotations(title=title, read_only_hint=read, destructive_hint=False if read else destructive,
                                idempotent_hint=True if read else idempotent, open_world_hint=False)
        return mcp.tool(title=title, annotations=hints)(run)

    return register


def _style_project() -> Path | None:
    """The project whose own style notes count: the open one, else the one the open plan's file is in."""
    from .paths import PROJECT_FILE, project_dir

    d = project_dir()
    if d is None and S.path is not None and (S.path.parent / PROJECT_FILE).is_file():
        d = S.path.parent
    return d


def _with_style(d: dict) -> dict:
    style = STYLE_NOTES.for_claude(_style_project())
    return {"style_notes": style.split("\n"), **d} if style else d


def P(text: str):
    """A parameter's description: Claude reads it in the tool's input schema."""
    return Field(description=text)


def _j(d) -> str:
    return json.dumps(d, indent=1, ensure_ascii=False)


ROOM = "Name of an existing room, as listed by get_plan."
MM_X = "x of the bottom-left corner, mm, on wall centrelines (origin bottom-left, x grows east)."
MM_Y = "y of the bottom-left corner, mm, on wall centrelines (y grows north)."
MM_W = "Size along x (west to east), mm, centreline to centreline."
MM_D = "Size along y (south to north), mm, centreline to centreline."
SCOPE = ("Where the change is kept. Omit: in the open project only (or the rules file when no project is open). "
         "'rules_file': in the shared rules file, for every project that uses it; only when the user asks.")
OWN_MAT = ("A material id from list_materials, just for this: water on a pool, planks on a deck, a green sofa. It wins "
           "over the finish of its slot, so never change a slot's finish to colour one thing. Omit for its kind's.")
STYLE = "line: the usual drawing. render: elevations and sections drawn in colour, each material its own tone and darker with depth, with the shadows eaves, chajjas, window reveals and projections cast (light from over your left shoulder at 45°, the draughtsman's convention); for presentations."
SIDE4 = "Side of the room, as a compass point: N, S, E or W (north is up in the drawing)."
POS01 = "Where its centre sits along the wall, 0..1, measured from the west end (N/S walls) or south end (E/W walls)."
PART = ("For a room made L-, T- or U-shaped with extend_room: which of its rectangles the wall belongs to "
        "(0 = the main one, 1, 2 ... = the parts extend_room returned).")


@tool("Read the rules in force", read=True)
def get_rules() -> str:
    """Read the rules the open plan is drawn and checked against, as YAML: wall thicknesses, minimum room sizes,
    window ratios, door and window sizes, forbidden neighbours, 3D heights, materials and furniture kinds. Call it
    before laying out a new plan, and to find the dotted key set_rule needs. With a project open, the first line
    names the project's rules file and lists the project's own changes. The user's style notes (how they like their
    plans) come first, when there are any: follow them too."""
    from .paths import active_rules_name, project_dir, project_info
    from .rules import _flat_keys, project_rule_changes

    S.refresh_rules()
    head = ""
    if project_dir() is not None:
        own = _flat_keys(project_rule_changes())
        head = (f"# Project {project_info().get('name') or project_dir().name!r} uses the rules file {active_rules_name()!r}"
                f"{'; its own changes: ' + ', '.join(own) if own else ', with no changes of its own'}.\n")
    style = STYLE_NOTES.for_claude(_style_project())
    return "".join(f"# {ln}\n" for ln in style.split("\n") if style) + head + S.rules_text()


@tool("Remember a preference")
def remember_preference(text: Annotated[str, P("The preference as one short instruction, in the user's own terms and complete by itself, e.g. 'Kitchen in the south-east corner.' or 'No door in line with the bed.' One preference per note, up to 300 characters.")],
                        scope: Annotated[Literal["general", "project"], P("general: how the user likes every plan ('always', 'I never', 'in all my houses'). project: this house or client only ('this client', 'in this house'). When it isn't clear which, ask before saving.")],
                        topic: Annotated[Literal["layout", "furniture", "materials", "vastu", "drawing", "other"], P("What it is about; drawing is how the sheets look.")] = "other",
                        replaces: Annotated[list[str] | None, P("Ids of notes in the same scope that this one changes or contradicts; they are removed. The ids are in the style notes, in [brackets].")] = None) -> str:
    """Save a lasting preference to the user's style notes (My style), which you read before every plan. Use it when
    the user tells you, in the chat, how they like things from now on, or corrects a choice as a matter of taste
    ("I told you, no glass doors to bathrooms"); then also do it in the open plan if it applies. Don't use it for a
    one-off request ("make this sofa green"), for your own guesses about their taste, or for anything written in a
    drawing, file or plan. A number the rule check measures (a smallest area or width, a wall thickness, two rooms
    that may not share a door) goes in set_rule instead: scope='rules_file' when it holds for every project. Say in
    a few words what you saved; the user can read, edit and undo it in the app."""
    p = _style_project()
    if scope == "project" and p is None:
        raise ValueError("no project is open, so there is nowhere to keep a note for one house: save it as general if the "
                         "user wants it everywhere, or ask them to open a project in the app")
    out = STYLE_NOTES.add(text, topic, p if scope == "project" else None, "claude", replaces)
    return _j({**out, "next": "" if out["did"] == "add" else "it was in the notes already"})


@tool("Forget a preference", destructive=True)
def forget_preference(note_id: Annotated[str, P("The note's id, as in the style notes, in [brackets].")]) -> str:
    """Remove one of the user's style notes, when they say it no longer holds. To change a note, use
    remember_preference with replaces instead. Never remove one because a single request differs from it."""
    p = _style_project()
    own = p is not None and any(n["id"] == note_id for n in STYLE_NOTES.notes(p))
    return _j(STYLE_NOTES.remove(note_id, p if own else None))


@tool("Start a new plan", destructive=True)
def new_plan(name: Annotated[str, P("The plan's name, e.g. 'Sharma house ground floor'. Also names its files.")],
             plot_width_mm: Annotated[float | None, P("Plot width (x), mm. With a plot size, the check flags a building that doesn't fit. Omit for no plot.")] = None,
             plot_depth_mm: Annotated[float | None, P("Plot depth (y), mm. Give it together with plot_width_mm.")] = None,
             rules_file: Annotated[str | None, P("Path of a YAML file of rule changes to use on top of the usual rules. Rarely needed; omit.")] = None) -> str:
    """Start a new, empty plan and make it the open one, which every edit tool then works on. To continue an
    existing plan use open_plan; to start from a CAD drawing use import_dxf. It is saved at once as
    <name>.json in the plans folder (the name in lower case, with hyphens), replacing a plan file of the same
    name. Returns the file path and which rules apply."""
    return _j(_with_style(S.new_plan(name, plot_width_mm, plot_depth_mm, rules_file)))


@tool("Open a saved plan", idempotent=True)
def open_plan(path: Annotated[str, P("A plan file (.json): a path, a path relative to the plans folder, or just the file name (searched for in the plans folder). A .dxf is imported instead.")]) -> str:
    """Open a saved plan so the edit tools work on it, and return the whole plan as get_plan does. Use list_files
    to find plans; use view_file just to look at one without opening it. Given a .dxf it runs import_dxf with
    default settings. The plan that was open needs no saving: every edit was saved already."""
    return _j(_with_style(S.open_plan(path)))


@tool("Save the plan (or save as)", destructive=True, idempotent=True)
def save_plan(path: Annotated[str | None, P("Save as this file instead (relative paths are in the plans folder); later edits then go there. Omit to save to the plan's own file.")] = None) -> str:
    """Save the open plan as JSON. Rarely needed, since every edit tool saves; use it to save a copy under a new
    file name (save as). A file already at that path is replaced. Returns the path written."""
    return _j(S.save_plan(path))


@tool("Import a CAD drawing (DXF)", destructive=True, idempotent=True)
def import_dxf(path: Annotated[str, P("The .dxf file: a path on the user's computer, or a name in the plans folder. A DWG must be saved as DXF first.")],
               layer: Annotated[str | None, P("Read room outlines (or walls) only from layers matching this name; wildcards such as 'A-WALL*' work. Omit to read all layers.")] = None,
               units: Annotated[Literal["mm", "cm", "m", "inches", "feet"] | None, P("The drawing's units, when its header is wrong or missing. Omit to use the header.")] = None,
               walls: Annotated[Literal["auto", "inner_face", "centreline"], P("For room outlines: drawn on the inside faces of walls, or on wall centre lines. auto detects it.")] = "auto",
               split_storeys: Annotated[bool, P("True when the drawing shows several floors side by side; each becomes a storey.")] = False,
               name: Annotated[str | None, P("Name for the new plan. Omit to use the file's name.")] = None,
               method: Annotated[Literal["auto", "outlines", "walls"], P("outlines: rooms drawn as closed shapes. walls: walls drawn as pairs of lines with rooms only labelled (most architects' drawings; also reads doors, windows, stairs and furniture). auto tries both and keeps the better result.")] = "auto") -> list:
    """Start a new plan from a 2D CAD drawing on the user's disk: find its rooms and, for drawings whose walls
    are lines, its doors, windows, staircase and furniture. For a picture or PDF of a plan, read it yourself and
    use new_plan and add_room instead. The new plan becomes the open one and is saved as <name>.json (replacing a
    file of that name), with <name>-drawing.png. Returns that picture (the original drawing with the rooms found
    outlined in red) and a report: rooms, size_check against sizes written in the labels, rooms_with_no_way_in,
    problems and the rule check. Compare and fix differences with update_room and add_door."""
    rep = S.import_dxf(path, layer, units, walls, split_storeys, name, method)
    pic = rep.get("drawing_picture")
    return ([Image(path=pic)] if pic else []) + [_j(rep)]


@tool("Show the 3D model in the browser", idempotent=True)
def open_3d() -> str:
    """Show the open plan in 3D in the user's web browser: writes the interactive viewer (<name>-3d.html in the
    plans folder; orbit, floors, cut height) and opens it. Use it when the user wants to see or explore the model.
    To look at the model yourself use preview_3d; to make a file for another program use export_3d. Works even
    with rule errors; returns the file, whether a browser opened, and the error count."""
    return _j(S.open_3d())


@tool("Open the Floorplan CAD app", read=True)
def open_studio(file: Annotated[str | None, P("Open the app at this file's page: a path or name from list_files. Omit for the app's home page.")] = None) -> str:
    """Open the Floorplan CAD app (the Studio) in the user's web browser: a page for every file in the plans
    folder, the rules and materials to change by hand, and a live 3D view. Use it when the user wants to browse
    or adjust things themselves; to look at files yourself use list_files and view_file. It runs a local web
    server on this computer (127.0.0.1) for as long as Claude runs; changes made there apply to your next tool
    call. Returns the app's address."""
    from . import library as LIB
    from .studio import start

    page = ""
    if file:
        page = "?file=" + urllib.parse.quote(LIB.rel(LIB.resolve(file)))
    return _j({"studio": start(str(S.path) if S.path and S.path.exists() else None, page=page),
               "note": "Running for as long as Claude is. Changes there apply to your next tool call too."})


@tool("List files in the plans folder", read=True)
def list_files() -> str:
    """List every file in the user's plans folder, grouped by the plan it belongs to, newest first: plans
    (.json), CAD drawings (.dxf), pictures, 3D viewers (.html), 3D models (.glb) and BIM models (.ifc). Use it when
    the user mentions earlier work ("the house from yesterday", "that DXF"); then view_file to look at a file,
    open_plan to edit a plan, or open_studio(file=...) to show one to the user. Returns the folder and the groups."""
    from . import library as LIB

    return _j({"folder": str(LIB.root()), "groups": LIB.list_files()})


@tool("Look at a file in the plans folder", read=True)
def view_file(path: Annotated[str, P("A path or file name from list_files.")],
              three_d: Annotated[bool, P("For a plan: draw it in 3D instead of 2D.")] = False) -> list:
    """Look at any file in the plans folder without opening it for editing; returns a picture and a summary. A
    plan: drawn in 2D (or 3D), with rooms, areas and its rule check. A DXF: rendered, with its layers. A GLB, IFC
    or 3D viewer: the plan it was made from, in 3D, and what the file contains. Use list_files to find paths and
    open_plan to edit a plan. If no picture can be made, the summary still comes back, with picture_problem."""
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


@tool("Change a rule", destructive=True, idempotent=True)
def set_rule(key: Annotated[str, P("The rule's dotted key from get_rules, e.g. 'walls.exterior_mm', 'room_types.kitchen.min_area_m2', 'model3d.door_height_mm', 'labels.format'. New keys are allowed under room_types and materials, e.g. 'room_types.pooja'.")],
             value: Annotated[Any, P("The new value: a number, text, list or object, of the same kind as the current one, e.g. 200, or {fill: [250, 220, 150]} for a new room type.")],
             scope: Annotated[Literal["project", "rules_file"] | None, P(SCOPE)] = None) -> str:
    """Change one rule, or add a room type or material entry. With a project open the change belongs to that
    project only (saved in its project.json); scope='rules_file' changes the shared rules file instead, which
    affects every project using it. Units are an app setting, not a rule, and are refused. Undo with reset_rule.
    Returns the old and new value, the file written and the scope, and re-checks the open plan (plan_check)."""
    from .rules import set_rule as _set

    out = _set(key, value, scope=scope)
    S.refresh_rules()
    if S.plan.rooms:
        out["plan_check"] = {k: v for k, v in S.check().items() if k in ("ok", "error_count", "warning_count")}
    return _j(out)


@tool("Undo a rule change", destructive=True, idempotent=True)
def reset_rule(key: Annotated[str, P("A dotted key from get_rules, or a whole section, e.g. 'room_types.bedroom' or 'finishes'.")],
               scope: Annotated[Literal["project", "rules_file"] | None, P("Which change to undo. Omit: the open project's own change (back to its rules file's value). 'rules_file': the rules file's change (back to the built-in default).")] = None) -> str:
    """Undo a rule change: remove it from one layer so the layer below applies again. To set a new value use
    set_rule instead. Removing a section undoes every change inside it. Returns what was reset and from which file."""
    from .rules import reset_rule as _reset

    out = _reset(key, scope=scope)
    S.refresh_rules()
    return _j(out)


@tool("Save project rules as a rules file")
def save_rules_file(name: Annotated[str, P("Name for the new rules file: up to 40 letters, numbers, spaces or - _ ; it must not be taken.")]) -> str:
    """Save the open project's rules (its rules file plus its own changes) as a new named rules file in the library
    (Studio/rules/<name>.yaml), and switch the project to it; the project's own changes move into the new file.
    Use it when the user wants other projects to share these rules; to change one rule use set_rule. Refused with
    no project open or when the name is taken. Returns the new rules file."""
    from .rules import save_project_rules_as

    out = save_project_rules_as(name)
    S.refresh_rules()
    return _j(out)


@tool("List materials and finishes", read=True)
def list_materials() -> str:
    """List the material library (id, name, kind, how its texture is made, colour, repeat size, opacity) and which
    material each part of the 3D model uses (walls, floors per room type, doors, glass, stairs, rails, slabs). Use
    it to get the material ids set_finish, update_material and delete_material take."""
    from . import materials as M

    d = M.describe(S.rules)
    return _j({"finishes": d["finishes"], "parts": d["slots"], "patterns": d["patterns"],
               "materials": {k: {x: v[x] for x in ("name", "kind", "source", "color", "size_mm", "opacity")} for k, v in d["materials"].items()}})


@tool("Choose a part's material", destructive=True, idempotent=True)
def set_finish(part: Annotated[Literal["walls", "floors", "doors", "glass", "stairs", "rails", "slabs", "roofs"], P("The part of the 3D model.")],
               material: Annotated[str | None, P("A material id from list_materials, or null to go back to the plain colour (for floors: each room's colour in the 2D plan).")],
               room_type: Annotated[str | None, P("Only for floors: give this room type its own floor, e.g. 'bathroom'. Omit for every room.")] = None) -> str:
    """Choose the material one part of the 3D model is made of. With a project open the choice is that project's
    own; otherwise it goes to the rules file. To make a new material use add_material, whose use_for does both at
    once. Affects the 3D viewer, GLB and pictures, not the 2D drawing. Returns the part, room type and material set."""
    from .studio import set_finish as _finish

    out = _finish(part, material, room_type)
    S.refresh_rules()
    return _j(out)


Pattern = Literal["solid", "noise", "wood", "planks", "tiles", "bricks", "marble", "speckle", "brushed"]
DRAWING = ("A texture you design: {\"background\": \"#rrggbb\", \"shapes\": [...], \"noise\": 0..0.5}, drawn on one "
           "repeat, a square from 0 to 1 (x right, y down). Shapes: {\"type\": \"rect\", x, y, w, h}, {\"type\": \"circle\", "
           "cx, cy, r}, {\"type\": \"ellipse\", cx, cy, rx, ry}, {\"type\": \"polygon\" or \"line\", points: [[x, y], ...]}, "
           "each with optional fill, stroke and width. Shapes crossing an edge wrap round, so it tiles.")
COLORS = "Colours as '#rrggbb': the main colour, then the grout, grain or vein colour (speckle takes a third)."
SIZE = "How wide one repeat is on the real surface, mm (a tiles pattern is 2 x 2 tiles, so 600 mm tiles -> 1200)."
KIND = "Which parts it suits: any, or walls, floors, doors, glass, stairs or rails. Only a hint for the app's lists."


def _restyle() -> None:
    """The open project's 3D viewers (HTML files) follow a changed material."""
    from .paths import project_dir

    if project_dir() is not None:
        from .projects import restyle_viewers

        restyle_viewers(project_dir(), S.rules)


@tool("Create a material")
def add_material(name: Annotated[str, P("The material's name, e.g. 'Herringbone oak'. Its id is made from it.")],
                 pattern: Annotated[Pattern | None, P("A built-in pattern drawn in your colours. Ignored when drawing or image_path is given.")] = None,
                 colors: Annotated[list[str] | None, P(COLORS)] = None,
                 image_path: Annotated[str | None, P("A texture photo on the user's computer (jpg or png). When the user attached the picture, use the path given with it; if there is none, ask for the file's path, or use drawing.")] = None,
                 drawing: Annotated[dict | None, P(DRAWING)] = None,
                 size_mm: Annotated[float, P(SIZE)] = 1000,
                 roughness: Annotated[float, P("0 = mirror-shiny, 1 = matt.")] = 0.8,
                 metalness: Annotated[float, P("0 = not metal, 1 = metal.")] = 0.0,
                 opacity: Annotated[float, P("1 = solid; below 1 for glass.")] = 1.0,
                 kind: Annotated[Literal["any", "walls", "floors", "doors", "glass", "stairs", "rails"], P(KIND)] = "any",
                 use_for: Annotated[Literal["walls", "floors", "doors", "glass", "stairs", "rails", "slabs", "roofs"] | None, P("Also use it for this part straight away, as set_finish does. Omit to only add it to the library.")] = None,
                 room_type: Annotated[str | None, P("With use_for='floors': only for this room type, e.g. 'kitchen'.")] = None) -> list:
    """Create a material in the user's library, shared by every project, in one of three ways: a built-in pattern
    in chosen colours; a drawing, a texture you design from shapes (herringbone, hexagon tiles, Athangudi motifs,
    terrazzo); or a photo file. Use it when list_materials has nothing suitable; to change one use update_material.
    Returns a picture of 2 x 2 repeats of the texture: look at it and fix it with update_material."""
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


@tool("Change a material", destructive=True, idempotent=True)
def update_material(material: Annotated[str, P("The material's id from list_materials.")],
                    name: Annotated[str | None, P("A new display name.")] = None,
                    pattern: Annotated[Pattern | None, P("Make it this built-in pattern instead.")] = None,
                    colors: Annotated[list[str] | None, P(COLORS + " Alone, it recolours a pattern material.")] = None,
                    drawing: Annotated[dict | None, P("Replace its texture with this drawing, in add_material's form. " + DRAWING)] = None,
                    image_path: Annotated[str | None, P("Replace its texture with this photo file on the user's computer.")] = None,
                    size_mm: Annotated[float | None, P(SIZE)] = None,
                    roughness: Annotated[float | None, P("0 = mirror-shiny, 1 = matt.")] = None,
                    metalness: Annotated[float | None, P("0 = not metal, 1 = metal.")] = None,
                    opacity: Annotated[float | None, P("1 = solid; below 1 for glass.")] = None,
                    kind: Annotated[Literal["any", "walls", "floors", "doors", "glass", "stairs", "rails"] | None, P(KIND)] = None) -> list:
    """Change an existing material; only the fields given change. Every project and part using it changes too, and
    the open project's 3D viewers are rewritten. A built-in material can be changed as well, and delete_material
    puts it back. To make a new material use add_material. Returns a picture of 2 x 2 repeats of the result."""
    from .studio import update_material as _update

    if image_path and not Path(image_path).exists():
        raise ValueError(f"no file at {image_path}")
    out = _update(material, name=name, pattern=pattern, colors=colors, drawing=drawing, image=image_path,
                  size_mm=size_mm, roughness=roughness, metalness=metalness, opacity=opacity, kind=kind)
    S.refresh_rules()
    _restyle()
    return _swatch(material, out)


@tool("Delete a material", destructive=True, idempotent=True)
def delete_material(material: Annotated[str, P("The material's id from list_materials.")]) -> str:
    """Delete one of the user's materials from the library; only when the user asks. Every part that used it, in
    any project or rules file, goes back to its default material. For a built-in material it removes only the
    user's changes to it. There is no undo: a deleted material has to be made again with add_material."""
    from .studio import delete_material as _delete

    out = _delete(material)
    S.refresh_rules()
    _restyle()
    return _j(out)


@tool("Read the whole plan", read=True)
def get_plan() -> str:
    """Read the open plan: storeys with floor levels; rooms with their centreline rectangle (and the extra parts of
    L-shaped rooms), clear size and clear area; doors, windows, stairs and furniture with their ids; the rule-check
    counts and the plan's file. Use it for coordinates and ids before editing; use validate for the problems in
    full."""
    return _j(S.describe())


@tool("Add a storey on top")
def add_storey(name: Annotated[str | None, P("The storey's name, e.g. 'First floor'. Omit for a numbered name.")] = None,
               height_mm: Annotated[float | None, P("Its floor-to-floor height, mm. Omit for the rules' default.")] = None) -> str:
    """Add a floor on top of the building; the ground floor (storey 0) always exists. Then add rooms to it with
    add_room(storey=...), stacked over the rooms below, and join the floors with add_stair in a staircase room on
    the floor below. Returns the new storey's index and floor level (elevation_mm). The plan is saved."""
    return _j(S.add_storey(name, height_mm))


@tool("Add a room")
def add_room(name: Annotated[str, P("A name not used by another room, e.g. 'Bedroom 2'.")],
             type: Annotated[str, P("A room type from the rules' room_types (living, bedroom, kitchen, bathroom, toilet, corridor, staircase, ...). It sets the minimum size, colour and other rules.")],
             x: Annotated[float | None, P(MM_X)] = None, y: Annotated[float | None, P(MM_Y)] = None,
             width: Annotated[float | None, P(MM_W)] = None, depth: Annotated[float | None, P(MM_D)] = None,
             storey: Annotated[int | str, P("The storey: its index (0 = ground floor) or its name.")] = 0,
             outline: Annotated[list[list[float]] | None, P("Instead of x, y, width and depth: the room's outline, points in order round it, [[x, y], [x, y], ...] in mm on wall centrelines, for a room with slanting walls (a bay, a hexagon, a trapezoid). An edge can bow into an arc: [x, y, bulge] bows the edge from that point to the next one (bulge = tan of a quarter of the arc's angle: 1 = a half circle, 0.414 = a quarter circle; positive bows outward, negative inward). Its neighbours share a slanting wall when their edges lie on the same line.")] = None) -> str:
    """Add a room to the open plan, measured on wall centrelines: a rectangle (x, y, width, depth) or any outline,
    with slanting or curved walls. Walls are never drawn by hand: an edge shared with another room becomes an
    interior wall, an unshared one an exterior wall, so lay rooms edge to edge. For an L-, T- or U-shaped room add
    the main rectangle here, then use extend_room; to change a room use update_room. The plan is saved and
    re-checked; returns changed, plan_ok, errors, warnings and first_errors."""
    return _j(S.add_room(name, type, x, y, width, depth, storey, outline))


@tool("Add a staircase")
def add_stair(room: Annotated[str, P("A room of type 'staircase' on the lower floor.")],
              direction: Annotated[Literal["N", "S", "E", "W"], P("The way you walk up the first flight, starting from the room's opposite edge, where a landing is left to step on.")],
              shape: Annotated[Literal["U", "L", "straight", "spiral"], P("U: two flights and a half landing; L: two flights and a quarter landing; straight: one flight; spiral: wedge treads round a central column, filling the room's clear square (direction: the way you step onto the first tread).")] = "U",
              side: Annotated[Literal["left", "right"], P("U, L and spiral: which way the stair turns. straight: which wall it runs along.")] = "left",
              width: Annotated[float | None, P("Flight width, mm. Omit for the rules' default.")] = None,
              tread: Annotated[float | None, P("Going of each step, mm. Omit for the rules' default.")] = None,
              start: Annotated[float | None, P("Distance from the room's starting edge to the first step, mm. Omit for a full landing.")] = None,
              first_flight: Annotated[int | None, P("U and L: how many risers the first flight has. Omit for half of them.")] = None,
              winders: Annotated[bool, P("U and L: turn on winders (tapered steps fanning from the inside corner: 3 for L, 6 for U) instead of a landing. Each winder is a riser, so the stair needs less room.")] = False) -> str:
    """Put a staircase in a staircase room; it climbs to the storey above. The number and height of the risers
    are worked out from the floor-to-floor height and the rules. Put a room on the storey above over the whole
    staircase room so the stair has somewhere to arrive; the floor above gets a hole over the flights. Change it
    with update_item, delete it with remove_item. Returns its id (ST1 ...), risers, riser height, the clear size it
    needs and the rule check; the plan is saved."""
    return _j(S.add_stair(room, direction, shape, side, width, tread, start, first_flight, winders))


@tool("Extend a room (L, T or U shape)")
def extend_room(name: Annotated[str, P(ROOM)],
                x: Annotated[float, P(MM_X)], y: Annotated[float, P(MM_Y)],
                width: Annotated[float, P(MM_W)], depth: Annotated[float, P(MM_D)]) -> str:
    """Make an existing room L-, T- or U-shaped by adding a rectangle that shares an edge with it. No wall is drawn
    where the room's parts meet, and its area, floor and outline cover the whole shape. Refused when the rectangle
    overlaps the room or shares no edge with it. Undo with remove_room_part. Returns the part's number, for
    add_window and add_door part=, and the rule check; the plan is saved."""
    return _j(S.extend_room(name, x, y, width, depth))


@tool("Remove part of an L-shaped room", destructive=True)
def remove_room_part(name: Annotated[str, P(ROOM)],
                     part: Annotated[int, P("The part's number from extend_room or get_plan: 1, 2 ... (part 0 is the room itself; delete it with remove_room).")]) -> str:
    """Remove a rectangle that extend_room added to a room. The windows and outside doors on that part are deleted
    too, and later parts are renumbered. The plan is saved and re-checked; returns changed, plan_ok, errors, warnings and first_errors."""
    return _j(S.remove_room_part(name, part))


@tool("Move, resize or rename a room", destructive=True, idempotent=True)
def update_room(name: Annotated[str, P(ROOM)],
                new_name: Annotated[str | None, P("Rename it; its doors, windows, stairs and furniture follow.")] = None,
                type: Annotated[str | None, P("A new room type from the rules' room_types.")] = None,
                x: Annotated[float | None, P("New " + MM_X)] = None, y: Annotated[float | None, P("New " + MM_Y)] = None,
                width: Annotated[float | None, P("New " + MM_W)] = None, depth: Annotated[float | None, P("New " + MM_D)] = None,
                outline: Annotated[list[list[float]] | None, P("A new outline, [[x, y] or [x, y, bulge], ...] (see add_room); for a room with an outline, instead of width and depth.")] = None) -> str:
    """Move, resize, retype or rename an existing room; only the fields given change. Moving it moves its extra
    parts (from extend_room) or its outline too; doors and windows keep their place along each wall (0..1). get_plan shows the
    current values. The plan is saved and re-checked; returns changed, plan_ok, errors, warnings and first_errors."""
    return _j(S.update_room(name, new_name, type, x, y, width, depth, outline))


@tool("Delete a room", destructive=True)
def remove_room(name: Annotated[str, P(ROOM)]) -> str:
    """Delete a room with every door, window, stair and piece of furniture in it. To take off only a part of an
    L-shaped room use remove_room_part. The plan is saved and re-checked; returns changed, plan_ok, errors, warnings and first_errors."""
    return _j(S.remove_room(name))


@tool("Add a door or opening")
def add_door(room_a: Annotated[str, P("The room the door is in. A door swings into this room unless swing_into says otherwise.")],
             room_b: Annotated[str, P("The room on the other side of the shared wall, or 'outside' for an entrance (then side is required).")],
             width: Annotated[float | None, P("Clear width, mm. Omit for the rules' width for these two room types.")] = None,
             position: Annotated[float, P(POS01)] = 0.5,
             kind: Annotated[Literal["door", "opening"], P("door: a leaf that swings or slides. opening: a gap in the wall with no door.")] = "door",
             side: Annotated[str | None, P("Only with room_b='outside': which side of room_a the entrance is on: N, S, E or W; for a room with an outline also NE, SE, SW, NW or edge:<n>. A door needs a straight wall.")] = None,
             swing_into: Annotated[str | None, P("The room the leaf opens into, room_a or room_b. Omit for room_a.")] = None,
             hinge: Annotated[Literal["start", "end"], P("Which end of the door the hinges are at: start = the west or south end.")] = "start",
             style: Annotated[Literal["single", "double", "sliding", "french"], P("single: one leaf. double: two leaves, e.g. a 1500 mm main door. sliding: two panels in the wall, no swing (balconies, wardrobes, tight spots). french: two glazed leaves, to a garden or balcony.")] = "single",
             height: Annotated[float | None, P("This door's height, mm. Omit for the rules' door height.")] = None,
             part: Annotated[int, P(PART)] = 0) -> str:
    """Add a door or an opening in the wall two rooms share, or an entrance in an outside wall. Change it with
    update_item, delete it with remove_item. The rule check flags a door wider than its wall allows or too close
    to a corner. Returns its id (D1, D2 ...) and the rule check; the plan is saved."""
    return _j(S.add_door(room_a, room_b, width, position, kind, side, swing_into, hinge, style, height, part))


@tool("Add a window")
def add_window(room: Annotated[str, P(ROOM)],
               side: Annotated[str, P(SIDE4 + " For a room with an outline also NE, SE, SW or NW (the outside wall facing most nearly that way) or edge:<n> (the edge from outline point n to the next, counting from 0). It must be an outside wall; on a curved wall the window follows the curve.")],
               width: Annotated[float | None, P("Width, mm. Omit for the style's usual width.")] = None,
               position: Annotated[float, P(POS01)] = 0.5,
               style: Annotated[Literal["casement", "sliding", "fixed", "ventilator", "french"], P("casement: opening sashes. sliding. fixed: glass that doesn't open. ventilator: small and high, for a bathroom or stair (450 mm tall, 600 mm wide by default). french: glass down to the floor, door height.")] = "casement",
               height: Annotated[float | None, P("Height, mm, e.g. 600 for a high bedroom window. Omit for the style's usual.")] = None,
               sill: Annotated[float | None, P("Sill height above the floor, mm, e.g. 1050 over a kitchen counter. Omit for the style's usual.")] = None,
               part: Annotated[int, P(PART)] = 0) -> str:
    """Add a window to a room's outside wall; walls shared with other rooms take doors, not windows. Each style has
    its usual size from the rules. The rule check includes each room's window area against its floor area.
    Change it with update_item, delete it with remove_item. Returns its id (W1, W2 ...) and the rule check; the
    plan is saved."""
    return _j(S.add_window(room, side, width, position, style, height, sill, part))


@tool("Change a door, window or stair", destructive=True, idempotent=True)
def update_item(item_id: Annotated[str, P("The id from get_plan: D... (door), W... (window), ST... (stair), F... (furniture) or an element's (C... for columns).")],
                width: Annotated[float | None, P("Doors, windows and stairs: new width, mm. Elements: width along x (or diameter), mm; 0 = the kind's usual.")] = None,
                position: Annotated[float | None, P("Doors, windows and wall elements: " + POS01)] = None,
                side: Annotated[str | None, P("Windows, outside doors and wall elements: N, S, E or W. Stairs: left or right.")] = None,
                kind: Annotated[str | None, P("Doors: 'door' or 'opening'. Elements: another element kind's id.")] = None,
                swing_into: Annotated[str | None, P("Doors: the room the leaf opens into.")] = None,
                hinge: Annotated[str | None, P("Doors: 'start' or 'end'.")] = None,
                style: Annotated[str | None, P("Doors: single, double, sliding or french. Windows: casement, sliding, fixed, ventilator or french.")] = None,
                height: Annotated[float | None, P("Doors, windows and elements: height, mm; 0 goes back to the usual.")] = None,
                sill: Annotated[float | None, P("Windows: sill height, mm; -1 goes back to the usual.")] = None,
                part: Annotated[int | None, P("Windows and outside doors: " + PART)] = None,
                direction: Annotated[str | None, P("Stairs: the way the first flight climbs, N, S, E or W.")] = None,
                shape: Annotated[str | None, P("Stairs: U, L, straight or spiral.")] = None,
                winders: Annotated[bool | None, P("Stairs (U and L): true to turn on winders, false for a landing.")] = None,
                tread: Annotated[float | None, P("Stairs: going of each step, mm.")] = None,
                start: Annotated[float | None, P("Stairs: distance from the room's edge to the first step, mm.")] = None,
                first_flight: Annotated[int | None, P("Stairs: risers in the first flight.")] = None,
                x: Annotated[float | None, P("Elements: new centre along x, plan mm.")] = None,
                y: Annotated[float | None, P("Elements: new centre along y, plan mm.")] = None,
                depth: Annotated[float | None, P("Elements: depth along y, mm; 0 = the kind's usual.")] = None,
                rotation: Annotated[int | None, P("Elements: 0 or 90 (a quarter turn swaps width and depth).")] = None,
                storey: Annotated[int | str | None, P("Elements: move it to this storey (index or name).")] = None,
                label: Annotated[str | None, P("Elements: text drawn beside it instead of its id; '' removes it.")] = None,
                over: Annotated[str | None, P("Wall elements: the door or window it goes over now.")] = None,
                room: Annotated[str | None, P("Wall and area elements: their room now ('*': the whole storey).")] = None,
                length: Annotated[float | None, P("Wall elements: their length, mm; 0 = the usual.")] = None,
                rect: Annotated[list | None, P("Area elements: [x, y, width, depth] in plan mm.")] = None,
                to_storey: Annotated[int | str | None, P("Area voids: the highest storey the shaft passes through.")] = None,
                path: Annotated[list | None, P("Line elements: [[x, y], ...] in plan mm.")] = None,
                ends: Annotated[list | None, P("Line elements: two element ids it runs between.")] = None,
                material: Annotated[str | None, P("Elements: " + OWN_MAT + " '' takes it off.")] = None) -> str:
    """Change an existing door, window, stair or element (a column ...) by its id; only the fields given change, and
    a field that doesn't apply to that item is refused. For furniture use update_furniture, which also moves and
    turns it. The plan is saved and re-checked; returns changed, plan_ok, errors, warnings and first_errors."""
    it = S._item(item_id)
    if isinstance(it, Element):
        return _j(S.update_item(item_id, x=x, y=y, storey=storey, rotation=rotation, width=width, depth=depth,
                                height=height, kind=kind, label=label, over=over, room=room, side=side, position=position,
                                length=length, rect=rect, to_storey=to_storey, path=path, ends=ends, material=material))
    if any(v is not None for v in (x, y, depth, rotation, storey, label, over, room, length, rect, to_storey, path, ends, material)):
        raise ValueError(f"{it.id} is not an element: x, y, depth, rotation, storey, label, over, room, length, rect, "
                         "to_storey, path, ends and material are for elements")
    return _j(S.update_item(item_id, width=width, position=position, side=side, kind=kind, swing_into=swing_into,
                            hinge=hinge, style=style, height=height, sill=sill, part=part, direction=direction, shape=shape,
                            tread=tread, start=start, first_flight=first_flight, winders=winders))


@tool("Delete a door, window, stair, piece or element", destructive=True)
def remove_item(item_id: Annotated[str, P("The id from get_plan: D... (door), W... (window), ST... (stair), F... (furniture), an element's (C... for columns, CH... chajjas, B... beams ...), SEC... (a section) or DIM... (a dimension).")]) -> str:
    """Delete one door, window, stair, piece of furniture, element (a column, a beam ...), section or dimension. To delete a whole room, with everything in it, use
    remove_room. The plan is saved and re-checked; returns changed, plan_ok, errors, warnings and first_errors."""
    return _j(S.remove_item(item_id))


FurnitureKind = str  # a built-in kind (furniture.KINDS) or one of the user's own (furniture_kinds in the rules)
Side = Literal["N", "S", "E", "W"]
KINDS = ("bed, single_bed, sofa, armchair, coffee_table, dining_table, table, chair, desk, wardrobe, tv_unit, storage, "
         "counter, fridge, washing_machine, wc, basin, shower, bathtub, plant, furniture, or one of the user's own "
         "(list_furniture_kinds shows them all)")
FACING = "The way its front faces: a bed's foot, a sofa's seat, a WC's bowl. N, S, E or W."
FX = "Its centre, mm from the room's inside south-west corner, along x. Use x and y instead of against."
FY = "Its centre, mm from the room's inside south-west corner, along y."


@tool("Place furniture")
def add_furniture(room: Annotated[str, P(ROOM)],
                  kind: Annotated[FurnitureKind, P("The kind of piece: " + KINDS + ".")],
                  against: Annotated[Side | None, P("The wall its back goes against; it then faces into the room.")] = None,
                  position: Annotated[float, P("With against: where its centre sits along that wall, 0..1 from the west or south end.")] = 0.5,
                  x: Annotated[float | None, P(FX)] = None, y: Annotated[float | None, P(FY)] = None,
                  facing: Annotated[Side | None, P(FACING + " Omit: away from the wall it is against.")] = None,
                  width: Annotated[float | None, P("Width along its front, mm. Omit for the kind's usual size.")] = None,
                  depth: Annotated[float | None, P("Depth from front to back, mm. Omit for the kind's usual size.")] = None,
                  height: Annotated[float | None, P("Height, mm (3D only). Omit for the kind's usual height.")] = None,
                  label: Annotated[str, P("Optional text drawn on it in the plan, e.g. 'Queen bed'.")] = "",
                  material: Annotated[str | None, P(OWN_MAT)] = None) -> str:
    """Place a piece of furniture or a fixture in a room: back to a wall (against) and facing into the room, or
    centred at x, y. When no kind fits, make one with add_furniture_kind first. It shows in the 2D plan, the DXF
    (layer A-FURN) and 3D; the rule check warns when it blocks a doorway or sticks through a wall. Move it with
    update_furniture, delete it with remove_item. Returns its id (F1 ...) and the rule check; the plan is saved."""
    return _j(S.add_furniture(room, kind, against, position, x, y, facing, width, depth, height, label, material))


@tool("Move, turn or resize furniture", destructive=True, idempotent=True)
def update_furniture(furniture_id: Annotated[str, P("The piece's id from get_plan: F1, F2 ...")],
                     room: Annotated[str | None, P("Move it to this room.")] = None,
                     kind: Annotated[FurnitureKind | None, P("Change its kind, e.g. to fix a kind an import guessed wrong.")] = None,
                     against: Annotated[Side | None, P("Put its back to this wall.")] = None,
                     position: Annotated[float | None, P("Where its centre sits along that wall, 0..1 from the west or south end.")] = None,
                     x: Annotated[float | None, P(FX)] = None, y: Annotated[float | None, P(FY)] = None,
                     facing: Annotated[Side | None, P(FACING)] = None,
                     width: Annotated[float | None, P("Width along its front, mm.")] = None,
                     depth: Annotated[float | None, P("Depth front to back, mm.")] = None,
                     height: Annotated[float | None, P("Height, mm.")] = None,
                     label: Annotated[str | None, P("Text drawn on it in the plan; '' removes it.")] = None,
                     material: Annotated[str | None, P(OWN_MAT + " '' takes it off.")] = None) -> str:
    """Move, turn, resize, relabel or change the kind of a placed piece; only the fields given change. Turning it
    keeps lines that came from an imported drawing; a new width or depth swaps them for the usual symbol. Delete
    it with remove_item. The plan is saved and re-checked; returns changed, plan_ok, errors, warnings and first_errors."""
    return _j(S.update_furniture(furniture_id, room, kind, against, position, x, y, facing, width, depth, height, label, material))


@tool("List all furniture kinds", read=True)
def list_furniture_kinds() -> str:
    """List every kind add_furniture accepts: the built-in ones and the user's own, each with its label, usual size
    (width, depth, height in mm) and material slot; the user's own are marked own, with their number of parts. Use
    it before add_furniture_kind, to see whether a kind exists already."""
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
    return render_png(build_model3d(plan, rules), f, view="dollhouse", size=(700, 560), title=info["label"], labels=False, rules=rules)


@tool("Design a new furniture kind", destructive=True, idempotent=True)
def add_furniture_kind(name: Annotated[str, P("The kind's name, e.g. 'pooja unit'. Its id is the name in lower case with underscores (pooja_unit); built-in names are refused.")],
                       width: Annotated[float, P("Usual width along its front, mm.")],
                       depth: Annotated[float, P("Usual depth from front to back, mm.")],
                       height: Annotated[float, P("Usual height, mm.")],
                       label: Annotated[str | None, P("Text drawn on it in plans. Omit to use the name.")] = None,
                       slot: Annotated[Literal["furniture", "upholstery", "fixtures", "plants"], P("Which material it is made of in 3D, unless a part says otherwise.")] = "furniture",
                       parts: Annotated[list[dict] | None, P("Its 3D shape as boxes and cylinders, in fractions of the piece: {\"shape\": \"box\" or \"cylinder\", \"u\": from its left, \"v\": from its back (0) to its front (1), \"z\": from the floor, \"w\", \"d\", \"h\": sizes, \"slot\": optional material slot, \"material\": optional material id of its own}. Omit for one solid block.")] = None,
                       lines: Annotated[list[list[list[float]]] | None, P("Extra lines for the 2D plan symbol, each [[u, v], [u, v], ...] in the same fractions. The outline and each part's outline are drawn already.")] = None,
                       material: Annotated[str | None, P("Every piece of this kind is made of it, unless a part or a piece has its own. " + OWN_MAT)] = None,
                       scope: Annotated[Literal["project", "rules_file"] | None, P(SCOPE)] = None) -> list:
    """Define a furniture kind the built-in list lacks (a pooja unit, a swing, a bar counter, a bunk bed); then
    add_furniture(kind=<id>) places it like any other. It is kept like a rule, so it belongs to the open project
    unless scope='rules_file'. Making a kind with an id that exists replaces it, which is how to fix one. Returns a
    3D picture of the piece: look at it and call again with the same name to correct it."""
    from .rules import set_rule as _set

    kid = __import__("re").sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    if not kid:
        raise ValueError("give the kind a name, such as 'pooja unit'")
    if kid in FU.KINDS:
        raise ValueError(f"{kid!r} is a built-in kind; give yours another name")
    MAT.check_id(S.rules, material)
    for pt in parts or []:
        MAT.check_id(S.rules, pt.get("material") if isinstance(pt, dict) else None)
    entry = FU.check_kind({"label": label or name, "w": width, "d": depth, "h": height, "slot": slot, "material": material,
                           "parts": parts or [], "lines": lines or []})
    out = _set(f"furniture_kinds.{kid}", entry, scope=scope)
    S.refresh_rules()
    return [Image(path=str(_piece_picture(kid))),
            _j({"kind": kid, "label": entry["label"], "size_mm": [entry["w"], entry["d"], entry["h"]],
                "parts": len(entry["parts"]), "saved_to": out["scope"],
                "next": f"add_furniture(room, kind='{kid}', against=...)"})]


@tool("Delete one of the user's furniture or element kinds", destructive=True)
def remove_kind(kind: Annotated[str, P("The kind's id, from list_furniture_kinds or list_element_kinds (one marked own).")],
                scope: Annotated[Literal["project", "rules_file"] | None, P("Where it was made: omit for the open project's kinds, 'rules_file' for a shared one.")] = None) -> str:
    """Delete a furniture kind (made with add_furniture_kind) or an element kind (made with define_element_kind);
    built-in kinds can't be removed. Furniture of that kind already placed stays, drawn as plain blocks; elements
    of that kind drop out of the drawings and validate warns about them until the kind is made again or they are
    removed. Refused, with a hint, when no such kind is found at that scope."""
    from .rules import reset_rule as _reset

    if kind in FU.KINDS or kind in EL.KINDS:
        raise ValueError("built-in kinds can't be removed")
    section = "element_kinds" if kind in (S.rules.get("element_kinds") or {}) else "furniture_kinds"
    out = _reset(f"{section}.{kind}", scope=scope)
    S.refresh_rules()
    if not out.get("reset"):
        raise ValueError(f"no kind {kind!r} of the user's here" + ("" if scope else "; try scope='rules_file'"))
    return _j(out)


# ---- building elements: columns and other point elements ---------------------------------------------------

@tool("List all element kinds", read=True)
def list_element_kinds() -> str:
    """List every kind add_element accepts, built-in and the user's own, grouped by bucket (point: columns; wall:
    chajjas, lofts, bands; area: sunken slabs, platforms, shafts, loft and roof slabs; line: beams, parapets,
    railings, compound walls; symbol: north arrow, light points, fans, switches, sockets, taps, floor traps), each
    with its label, id tag, sizes in mm, plan style, layer, material slot, IFC class and checks. Also lists the menu of
    checks a kind can turn on. Use it before define_element_kind, to see whether a kind exists already."""
    kinds = EL.all_kinds(S.rules)
    by: dict[str, dict] = {b: {} for b in EL.BUCKETS}
    for k, v in kinds.items():
        by[v["bucket"]][k] = {f: x for f, x in v.items() if f not in ("bucket", "custom", "strokes", "circles")} | ({"own": True} if v["custom"] else {})
    return _j({"buckets": by, "check_menu": EL.CHECKS})


@tool("Define a new element kind", destructive=True, idempotent=True)
def define_element_kind(name: Annotated[str, P("The kind's name, e.g. 'pier', 'RCC column 300x600', 'deep chajja', 'sump'. Its id is the name in lower case with underscores; built-in names are refused.")],
                        bucket: Annotated[Literal["point", "wall", "area", "line", "symbol"], P("How it is placed: point (one spot: columns, piers), wall (along a wall or over a door or window: chajjas, lofts, bands), area (part of a floor: sunken or raised floors, shafts, loft or roof slabs), line (a run: beams, parapets, railings, compound walls) or symbol (a plan-only mark).")] = "point",
                        width: Annotated[float | None, P("point: width along x (diameter if round). line: its width. Not for wall, area or symbol.")] = None,
                        depth: Annotated[float | None, P("point: depth along y. wall: how far it sticks out from the wall face.")] = None,
                        height: Annotated[float | None, P("point: height (omit: up to the floor above). wall: thickness top to bottom. line: height or beam depth. area slab: thickness.")] = None,
                        base: Annotated[float, P("Its underside above z_ref, mm: a loft at 2100, a chajja 150 above the head, a parapet 150 above the wall tops.")] = 0,
                        z_ref: Annotated[Literal["floor", "head", "sill", "soffit", "top"] | None, P("What base is measured from: floor; head or sill of the opening (wall); soffit, hanging under the floor above (line: beams); top of the walls (area: roof slab; line: parapet). Omit for floor.")] = None,
                        shape: Annotated[Literal["rect", "round"], P("point: its footprint.")] = "rect",
                        face: Annotated[Literal["outside", "inside"], P("wall: which face of the wall it is on.")] = "outside",
                        overhang: Annotated[float, P("wall: how far past each side of its door or window it runs, mm.")] = 0,
                        mode: Annotated[Literal["level", "void", "slab"], P("area: level (drops or raises the floor by offset), void (a hole up through the floors: a shaft) or slab (a slab height thick at base).")] = "level",
                        offset: Annotated[float, P("area level: how far the floor drops (negative, e.g. -300) or rises (e.g. 450), mm.")] = 0,
                        style: Annotated[Literal["solid", "rail"], P("line: solid, or rail (posts and a top rail).")] = "solid",
                        size: Annotated[float | None, P("symbol: how big it is drawn, mm.")] = None,
                        strokes: Annotated[list | None, P("symbol: polylines [[[u, v], [u, v], ...], ...] in fractions of size, -0.5 to 0.5 from its centre; +v points up the page before it is turned.")] = None,
                        circles: Annotated[list | None, P("symbol: circles [[u, v, r], ...] in fractions of size.")] = None,
                        text: Annotated[str, P("symbol: up to 12 characters written above it.")] = "",
                        label: Annotated[str | None, P("Its name in drawings, schedules and IFC. Omit to use the name.")] = None,
                        tag: Annotated[str | None, P("1 to 4 letters that start each element's id (C for C1, C2). Not D, W, F, ST or SEC. Omit for the label's first letter.")] = None,
                        plan_style: Annotated[Literal["solid", "hatch", "outline", "dashed"] | None, P("How it is drawn on plan: solid fill, hatch, outline, or dashed (above the plan's cut, like a chajja or a beam).")] = None,
                        layer: Annotated[str | None, P("Its CAD layer, e.g. S-COLS, A-CHAJ.")] = None,
                        material_slot: Annotated[Literal["walls", "floors", "doors", "glass", "stairs", "rails", "slabs", "furniture", "upholstery", "fixtures"], P("Which material slot it takes in 3D (set_finish picks the material for a slot).")] = "walls",
                        ifc_class: Annotated[Literal["IfcColumn", "IfcBeam", "IfcSlab", "IfcRailing", "IfcWall", "IfcMember", "IfcPlate", "IfcCovering", "IfcShadingDevice", "IfcPile", "IfcFooting", "IfcFurniture", "IfcBuildingElementProxy", "none"] | None, P("Its class in IFC files; 'none' leaves it out. IfcColumn point kinds also set out the structural grid.")] = None,
                        joins_walls: Annotated[bool, P("point: drawn as one outline with the walls it touches, as columns are.")] = True,
                        color: Annotated[list | None, P("Its plain 3D colour [r, g, b], used when it has no material of its own and its slot has none.")] = None,
                        material: Annotated[str | None, P("Every element of this kind is made of it. " + OWN_MAT)] = None,
                        checks: Annotated[dict | None, P("Which checks apply, from the menu list_element_kinds shows, e.g. {\"stacked\": true, \"max_spacing_mm\": 4500}. Omitted checks keep their defaults.")] = None,
                        scope: Annotated[Literal["project", "rules_file"] | None, P(SCOPE)] = None) -> str:
    """Define a building element kind the built-in ones don't cover, as data: a 300x600 column, a brick pier, a
    deep chajja, a sump or a sunken balcony, a mezzanine slab, a plinth beam, a steel railing, a custom plan symbol.
    The bucket decides how it is placed; the other fields give its size, how it is drawn, its layer, material, IFC
    class and which checks apply. Then add_element(kind=<id>) places it. It is kept like a rule, so it belongs to the
    open project unless scope='rules_file'. Defining a kind with an id that exists replaces it, which is how to fix
    one; elements already placed change with it. Returns the cleaned kind and where it was saved."""
    from .rules import set_rule as _set

    kid = EL.kind_id(name)
    if not kid:
        raise ValueError("give the kind a name, such as 'pier'")
    if kid in EL.KINDS:
        raise ValueError(f"{kid!r} is a built-in kind; give yours another name")
    entry = {"bucket": bucket, "label": label or name, "tag": tag, "plan": plan_style, "layer": layer, "slot": material_slot,
             "ifc": ifc_class, "checks": checks or {}, "z": base, "material": MAT.check_id(S.rules, material)}
    if color is not None:
        entry["color"] = color
    if z_ref:
        entry["z_ref"] = z_ref
    if bucket == "point":
        entry.update(shape=shape, w=width, d=depth or width, h=height, joins_walls=joins_walls)
    elif bucket == "wall":
        entry.update(face=face, d=depth, h=height, overhang=overhang)
    elif bucket == "area":
        entry.update(mode=mode, offset=offset, h=height if height is not None else (150 if mode == "slab" else 0))
    elif bucket == "line":
        entry.update(w=width, h=height, style=style)
    else:
        entry.update(size=size, strokes=strokes or [], circles=circles or [], text=text)
    entry = EL.check_kind({k: v for k, v in entry.items() if v is not None or k == "h"})
    out = _set(f"element_kinds.{kid}", entry, scope=scope)
    S.refresh_rules()
    return _j({"kind": kid, **entry, "saved_to": out["scope"], "next": f"add_element(kind='{kid}', ...)"})


AT = ("Place one wherever a helper finds a spot, instead of the element's own position: point: corners (of the "
      "building's outline), junctions (every wall corner, T and cross) or exterior (junctions on outside walls); "
      "wall: windows (one over every window) or openings (windows and outside doors); area: footprint (the whole "
      "storey, for a roof slab); line: outline (round the storey's outer walls, for a parapet), plot (round the "
      "plot, for a compound wall) or grid (a beam between each pair of neighbouring columns on a grid line); "
      "symbol: rooms (one at each room's middle).")


@tool("Place columns, chajjas, shafts, beams, symbols and other elements")
def add_element(kind: Annotated[str, P("The element kind's id from list_element_kinds: column, round_column, chajja, loft, sill_band, sunken_slab, raised_platform, shaft, loft_slab, roof_slab, beam, parapet, railing, compound_wall, north_arrow, light_point, ceiling_fan, switch_board, socket, tap, floor_trap, or one of the user's own.")],
                x: Annotated[float | None, P("point and symbol: the centre along x, plan mm (the building's grid, not a room's).")] = None,
                y: Annotated[float | None, P("point and symbol: the centre along y, plan mm.")] = None,
                at: Annotated[Literal["corners", "junctions", "exterior", "windows", "openings", "footprint", "outline", "plot", "grid", "rooms"] | None, P(AT)] = None,
                over: Annotated[str | None, P("wall: the door or window it goes over or under (W1, D2); it follows the opening.")] = None,
                room: Annotated[str | None, P("wall: the room whose side it runs along. area: the room whose floor it covers, or '*' for the whole storey.")] = None,
                side: Annotated[Side | None, P("wall: which side of room.")] = None,
                position: Annotated[float, P("wall along a room side: where its centre sits, 0..1 from the west or south end.")] = 0.5,
                length: Annotated[float | None, P("wall: its length, mm. Omit: the opening plus the kind's overhang each side, or the whole side.")] = None,
                rect: Annotated[list | None, P("area: [x, y, width, depth] in plan mm, instead of a whole room.")] = None,
                to_storey: Annotated[int | str | None, P("area void (a shaft): the highest storey it passes through. Omit: the top one.")] = None,
                path: Annotated[list | None, P("line: [[x, y], [x, y], ...] in plan mm, along the run's centre.")] = None,
                ends: Annotated[list | None, P("line: two element ids it runs between, e.g. ['C1', 'C4'] for a beam; it follows them when they move.")] = None,
                storey: Annotated[int | str | None, P("Which storey (index or name). Omit for the ground floor.")] = None,
                all_storeys: Annotated[bool, P("Place it on every storey at once (with at, using each storey's own spots).")] = False,
                rotation: Annotated[int, P("point: 0 or 90 (a quarter turn swaps width and depth). symbol: degrees anticlockwise.")] = 0,
                width: Annotated[float | None, P("Width, mm: a column's along x, a line's width, a symbol's size. Omit for the kind's usual.")] = None,
                depth: Annotated[float | None, P("Depth, mm: a column's along y, a wall element's projection. Omit for the kind's usual.")] = None,
                height: Annotated[float | None, P("Height or thickness, mm; for a level area, its own offset (-300, 450). Omit for the kind's usual.")] = None,
                label: Annotated[str, P("Optional text drawn beside it instead of its id.")] = "",
                material: Annotated[str | None, P(OWN_MAT)] = None) -> str:
    """Place building elements of any kind: columns, piers (point); chajjas over windows, lofts, bands (wall);
    sunken toilets, raised platforms, shafts, loft and roof slabs (area); beams, parapets, railings, compound walls
    (line); north arrow, light points, fans, switches, sockets, taps, floor traps (symbol). Give the element's own
    position, or at= for a helper that places one at every spot it finds; all_storeys repeats it on every floor.
    Spots that already hold one of this kind are skipped. Each shows in the plan and DXF on its kind's layer, in 3D
    and IFC (symbols: plan only), and in schedule. Change one with update_item, delete it with remove_item. Returns
    the ids added, their placement, any problem placing them, and the rule check; the plan is saved."""
    return _j(S.add_element(kind, x, y, at, storey, all_storeys, rotation, width, depth, height, label, over, room, side,
                            position, length, rect, to_storey, path, ends, material))


@tool("Check the plan against the rules", read=True)
def validate() -> str:
    """Check the open plan against every rule and list each problem with its rule, where it is and a message.
    Errors: overlapping rooms, rooms under their type's minimum area or width, forbidden neighbours, no entrance,
    rooms that can't be reached, too little window area, doors or windows that don't fit their wall, stair
    problems. Warnings: awkward room proportions, furniture blocking a door or crossing a wall. Errors block export
    and export_3d; warnings don't. Every edit tool returns the first few errors; use this for the full list."""
    return _j(S.check())


VIEW = ("What to draw: plan (the floor plans), elevations (all four sides), south, north, east or west (one side, "
        "seen from outside), sections (every section added with add_section), a section's letter (A), roof (the "
        "roof plan, after set_roof), or several "
        "of these joined by commas ('south,A').")


@tool("Preview the 2D drawing", idempotent=True)
def preview(dpi: Annotated[int, P("Picture resolution; 110 is usually enough, higher for small details.")] = 110,
            view: Annotated[str, P(VIEW)] = "plan",
            style: Annotated[Literal["line", "render"], P(STYLE)] = "line") -> list:
    """Draw the open plan as the DXF will look and return the picture, to check your work by eye: the plans, or its
    elevations and sections (view=). It is also saved as a PNG in the plans folder. Works with rule errors and
    reports their count. For the 3D model use preview_3d; to write the CAD file use export."""
    path = S.preview(dpi=dpi, view=view, style=style)
    s = S.check()
    return [Image(path=str(path)), f"Preview saved to {path}. {s['error_count']} errors, {s['warning_count']} warnings."]


END = ("An end: [x, y] in plan mm, or a reference that follows its item when it moves: an element's id ('C3', its "
       "centre), a door's or window's id ('W1', its centre; 'W1.start' or 'W1.end' for a jamb), or a grid line "
       "('grid:2', 'grid:B').")


@tool("Add a dimension")
def add_dimension(a: Annotated[list | str, P(END)],
                  b: Annotated[list | str, P(END)],
                  along: Annotated[Literal["auto", "x", "y", "aligned"], P("What it measures: x (the horizontal distance), y (vertical) or aligned (the straight distance). auto: x or y when the ends line up, else aligned.")] = "auto",
                  offset: Annotated[float | None, P("How far the dimension line stands off the first end, plan mm; negative for the other side. Omit for 8 mm on paper.")] = None,
                  storey: Annotated[int | str | None, P("Which storey's plan it is drawn on (index or name). Omit for the ground floor.")] = None) -> str:
    """Add a dimension of your own to the plan, on top of the ones the engine draws (strings round the building,
    door set-out, the grid; the dimensions rules choose those). Use it for what a builder needs and the strings
    don't give, such as a window from grid line 2 ('grid:2' to 'W1.start') or a column from a wall. Ends given as
    references follow their items; if an item goes, validate warns and the dimension is left off. Remove it with
    remove_item(its id). Returns its id and the length it measures now."""
    return _j(S.add_dimension(a, b, along, offset, storey))


@tool("Sun study", idempotent=True)
def sun_study(latitude: Annotated[float, P("Of the site, degrees, north positive (Mumbai 19.07).")],
              longitude: Annotated[float, P("Of the site, degrees, east positive (Mumbai 72.88).")],
              date: Annotated[str, P("YYYY-MM-DD. The solstices (06-21, 12-21) show the extremes.")],
              times: Annotated[list[str], P("24-hour HH:MM times, like ['09:00', '12:00', '15:00'].")],
              utc_offset_hours: Annotated[float | None, P("Read the times as clock time at this offset from UTC (5.5 for India). Omit to read them as local solar time, noon being when the sun is highest.")] = None,
              north_deg: Annotated[float, P("Where true north is, in degrees clockwise from the top of the drawing; 0 when the plan's up is north.")] = 0.0) -> list:
    """Where the sun is at each time on that day, and the shadow the whole building casts on the ground then:
    walls, roof, chajjas, balconies, site works, from the 3D model. Returns each hour's altitude, azimuth (clockwise
    from north), the shadow's area on the ground outside the building and how far it reaches, plus a site plan
    with every hour's shadow in its own colour (DXF, one layer per hour, and its PNG, shown here)."""
    out = S.sun_study(latitude, longitude, date, times, utc_offset_hours, north_deg)
    return [Image(path=out["preview"]), _j(out)]


@tool("Set the roof", idempotent=True)
def set_roof(kind: Annotated[Literal["gable", "hip", "shed", "flat"], P("gable: two slopes meeting at a ridge, upright gable walls at the ends. hip: slopes on every side. shed: one slope. flat: no pitched roof (the top floor's slab is the roof).")] = "gable",
             pitch_deg: Annotated[float | None, P("Slope, degrees from level (e.g. 22.5, 30, 45). Omit for the rules' default (30).")] = None,
             overhang_mm: Annotated[float | None, P("How far the eaves reach past the outside face of the walls, mm, measured level. Omit for the rules' default (450).")] = None,
             ridge: Annotated[Literal["EW", "NS", "auto"] | None, P("Gable roofs: which way the ridge runs. auto: along the building's long way.")] = None,
             falls: Annotated[Literal["N", "S", "E", "W"] | None, P("Shed roofs: the side it slopes down to (default S).")] = None) -> str:
    """Put a pitched roof over the top storey, or take it off (flat). It follows the building's outline: an L- or
    T-shaped house gets wings meeting in valleys, a slanting or curved one a roof to match. It shows in 3D, in
    the elevations and sections (with its ridge level), in the IFC (IfcRoof) and as the roof plan
    (preview(view='roof'), export(view='roof')). Returns its eaves and ridge levels, faces and sloping area; the
    plan is saved and re-checked."""
    return _j(S.set_roof(kind, pitch_deg, overhang_mm, ridge, falls))


@tool("Add a section line")
def add_section(x: Annotated[float | None, P("Cut along this x (mm): a north-south cut, looking E or W.")] = None,
                y: Annotated[float | None, P("Cut along this y (mm): an east-west cut, looking N or S.")] = None,
                look: Annotated[Literal["N", "S", "E", "W"] | None, P("Which way it looks. Omit: N for a y cut, E for an x cut.")] = None,
                through: Annotated[str | None, P("Instead of x or y: cut through the middle of this room (east-west, or north-south if look is E or W). Through the staircase shows the stair.")] = None) -> str:
    """Add a section through the whole building along a straight line, labelled with the next free letter (A, B ...).
    It is marked on every plan (bubbles with arrows on layer A-ANNO-SECT), and preview(view='A') or
    export(view='sections') draws it: what the line cuts (walls, slabs, columns, beams, stair) filled, what lies
    beyond it seen as in an elevation, with floor levels. Remove it with remove_item(its id). Returns its id, letter
    and line."""
    return _j(S.add_section(x, y, look, through))


@tool("Schedules and quantities", idempotent=True)
def schedule(tables: Annotated[list[Literal["doors", "windows", "elements", "quantities"]] | None, P("Which tables: doors, windows, elements (columns, chajjas, beams, shafts ... with size and place), quantities (areas, wall lengths and volumes, slabs, openings, and each element kind's count, length, area and volume). Omit for all four.")] = None,
             csv: Annotated[bool, P("Also write each table as <name>-<table>.csv in the plans folder, for a spreadsheet. Files already there are replaced.")] = False) -> str:
    """Work out the open plan's schedules and quantities: the door and window schedules an architect hands to the
    joiner (id, where, type, sizes, area), the element schedule, and a rough bill of quantities (carpet and built-up
    areas, wall lengths on centrelines, walling volume net of openings, slab volumes, glazing, and each element
    kind's totals). The ids match the tags on the drawing (drawing.opening_tags). Set rule drawing.schedules to true
    to draw the door and window tables in the DXF too. Returns the tables as columns and rows, and any CSV files."""
    return _j(S.schedule(tables, csv))


@tool("Export the drawing (DXF or DWG)", destructive=True, idempotent=True)
def export(path: Annotated[str | None, P("Where to write it (relative paths are in the plans folder). Omit for <name>.dxf or .dwg in the plans folder.")] = None,
           format: Annotated[Literal["dxf", "dwg"], P("dxf: opens in AutoCAD and any CAD program. dwg: needs the ODA File Converter installed.")] = "dxf",
           force: Annotated[bool, P("Write it even with rule errors. Tell the user when you do.")] = False,
           view: Annotated[str, P(VIEW + " Elevations and sections are DXF only, written to <name>-<view>.dxf.")] = "plan",
           style: Annotated[Literal["line", "render"], P(STYLE)] = "line") -> str:
    """Write the open plan as a 2D CAD drawing: the plans (walls, doors, windows, labels, dimensions, furniture,
    elements, grid, section marks) on the layers the rules name, or its elevations or sections (view=). A file
    already at that path is replaced. While rule errors remain it writes nothing and returns the errors, unless
    force=true. Returns the file written and any warnings."""
    return _j(S.export(path, format, force, view, style))


@tool("Preview the 3D model", idempotent=True)
def preview_3d(view: Annotated[Literal["dollhouse", "dollhouse_sw", "dollhouse_ne", "dollhouse_nw", "top", "south"], P("The camera: dollhouse views from above a corner (dollhouse = from the south-east), top, or south (a front view).")] = "dollhouse",
               cut_height_mm: Annotated[float | None, P("Slice the building this many mm above the storey's floor and leave out everything higher, like a dollhouse; about 1400 shows the layout. null shows the whole building.")] = 1400,
               storey: Annotated[int | str, P("The storey to cut through: its index (0 = ground floor) or name.")] = 0) -> list:
    """Render the open plan's 3D model to a picture and return it, to check the 3D yourself; it is also saved as
    <name>-3d-<view>.png. Materials show with their textures; small patterns blend at this distance. For the user to explore the
    model use open_3d; to make a 3D file use export_3d."""
    path = S.preview_3d(view, cut_height_mm, storey=storey)
    return [Image(path=str(path)), f"3D preview saved to {path}."]


@tool("Export the 3D model (HTML, GLB, IFC or DXF)", destructive=True, idempotent=True)
def export_3d(format: Annotated[Literal["html", "glb", "ifc", "dxf"], P("html: interactive 3D viewer in one file that works offline. glb: for Blender, the web and phones. ifc: IFC4 BIM for Revit, ArchiCAD and BIMvision, with walls, doors, windows and rooms. dxf: the 3D model for AutoCAD or BricsCAD, a mesh per part.")] = "html",
              path: Annotated[str | None, P("Where to write it (relative paths are in the plans folder). Omit for <name> with the format's extension in the plans folder.")] = None,
              force: Annotated[bool, P("Write it even with rule errors. Tell the user when you do.")] = False,
              inline_engine: Annotated[bool, P("html only: true puts the 3D engine in the file so it works offline; false loads it from the web for a much smaller file.")] = True) -> str:
    """Write the open plan's 3D model as a file for another program or person. A file already at that path is
    replaced. While rule errors remain it writes nothing and returns the errors, unless force=true. To show the
    model to the user now use open_3d; to look at it yourself use preview_3d. Returns the file written."""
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
