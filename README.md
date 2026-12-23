# floorplan-cad

A floor plan engine that Claude drives one tool call at a time. It checks every plan
against your own rules file and writes AutoCAD-compatible **DXF** files (and **DWG**, if
the free ODA File Converter is installed).

![example](examples/two-bed-flat.png)

## How it works

```
You: "2-bed flat, entrance on the south, kitchen next to dining"
  │
Claude ──MCP tool calls──▶ floorplan-mcp
  ▲                          ├─ plan model     rooms, doors, windows (JSON, autosaved)
  │                          ├─ rules engine   your YAML: sizes, light, adjacency, layers, colours
  └── rule errors + PNG ─────┤
                             └─ DXF/DWG export ──▶ AutoCAD, BricsCAD, LibreCAD, Revit ...
```

* **Rooms** are rectangles on wall centrelines (mm, origin bottom-left, x east, y north).
  Walls are never drawn by hand. A shared edge becomes an interior wall and an outside edge
  becomes an exterior wall, each with the thickness from the rules. An L-, T- or U-shaped room is
  its main rectangle plus more added with `extend_room`; no wall goes where its own parts meet, and
  its area, floor and outline are the whole shape.
* **Doors** are single, double, sliding or French (glazed); **windows** are casement, sliding, fixed,
  ventilator (a small high window) or French (down to the floor). Each can have its own height, and a
  window its own sill, instead of the rules' usual sizes.
* **Style rules** (layers, colours, lineweights, label text, fonts, dimension style) are
  applied automatically.
* **Design rules** (minimum areas and widths, window-to-floor ratio, door widths, jamb clearance,
  forbidden door adjacencies, every room reachable from the entrance, fits inside the plot) are
  checked. `export` refuses while any are broken unless forced.
* `preview` renders the DXF itself to PNG, so the image Claude sees is what AutoCAD will show.

## Tools Claude gets

`get_rules` · `new_plan` · `open_plan` · `import_dxf` · `save_plan` · `get_plan` · `add_storey` · `add_room` · `add_stair` ·
`update_room` · `extend_room` · `remove_room_part` · `remove_room` · `add_door` · `add_window` · `add_furniture` ·
`update_furniture` · `list_furniture_kinds` · `add_furniture_kind` · `list_element_kinds` · `define_element_kind` ·
`add_element` · `remove_kind` · `update_item` · `remove_item` · `set_roof` · `sun_study` · `add_section` · `schedule` · `validate` · `preview` ·
`export` · `preview_3d` · `export_3d` · `open_3d` · `open_studio` · `list_files` · `view_file` · `set_rule` ·
`reset_rule` · `save_rules_file` · `remember_preference` · `forget_preference` · `list_materials` · `set_finish` · `add_material` · `update_material` ·
`delete_material`

`list_files` and `view_file` let Claude go through your plans folder the way the app does: "what did we
make yesterday?", "show me that DXF", "how many walls are in the IFC?". `view_file` answers with a
picture of the file and what it holds.

## Ready-made prompts

In Claude Desktop, click **+** in the chat box, then **Floorplan CAD**, and pick one. Each asks a
question or two, then gives Claude the full set of steps:

| Prompt | Asks for | What Claude does |
|---|---|---|
| **Make a floor plan** | the brief; plot size and storeys (optional) | draws a rule-checked plan with furniture, saves it, shows it in 2D and 3D |
| **Import a CAD drawing** | the DXF's name (optional) | imports it, checks what it found against the drawing, fixes slips, makes the 3D files |
| **Go through my files** | anything to look for (optional) | lists the plans folder and sums up each plan and its problems, changing nothing |
| **Make it 3D** | the plan; materials (optional) | sets materials, previews, writes the viewer, GLB and IFC |
| **Check a plan** | the plan (optional) | explains each rule problem and the smallest fix, without changing the plan |

They come with the extension; there's nothing extra to install.

## From a 2D plan to 3D

You can start from a plan you already have.

* **An AutoCAD drawing (DXF):** ask Claude to import it, or use `import_dxf` yourself. It reads
  two kinds of drawing, tries both, and keeps the one that finds more of the labelled rooms:
  * **Walls drawn as lines, rooms only labelled** (how most architects draw):
    * **Walls:** parallel lines 75–400 mm apart become walls, and a thin hatch counts too.
    * **Rooms:** each room is found from its label, out to the walls around it. If the label gives
      a size, such as `MAIN KITCHEN 15'-3"X13'-0"` or `3.0 x 4.2`, that size decides where an
      open-plan area ends, for example a dining area open to a passage.
    * **Doors and openings:** a door block with a swing arc in a wall gap becomes a door, mirrored
      blocks included. Other gaps become openings, and so do rooms with no wall between them.
    * **Windows:** lines on a window layer that sit in an outside wall.
    * **Stairs:** the outline on a stair layer becomes the staircase room, and its treads become the
      stair itself: straight, L or U, which way it goes up (an `UP` note settles it), which way it
      turns, its width and tread, where the first step is and how many risers the first flight has.
      It's built in 3D straight away, climbing to the rules' floor height even if the floor above
      isn't drawn yet (that's a warning, not an error).
    * **Leftovers:** floor that no label claims becomes a passage or lobby.
    * **Furniture and fixtures:** blocks that aren't doors (a `BED`, a WC) and linework on furniture
      layers come in as pieces, each in the room that holds most of it, keeping the drawing's own lines.
      A counter or a run of shelves drawn only as its front line is closed off by the walls behind it.
      The kind (bed, sofa, dining table, chair, wardrobe, counter, WC, basin, bathtub…) is guessed from
      the block name, the size and the room; chairs turn to face their table. The report counts
      each kind, and Claude fixes a wrong guess with `update_furniture`.
    * **Checking it:** the report lists each room's found size against its label's, and any rooms
      with no way in. Claude also gets a picture of the original drawing with the rooms it found
      outlined in red, to compare.
  * **Rooms drawn as closed outlines** (polylines or hatches, rectangles or right-angled shapes),
    with the room names written inside them:
    * It skips sheet borders and building outlines, and says what it skipped. Furniture comes in
      as above (single-storey drawings).
    * An L-shaped room becomes two parts joined by an opening.
    * Floors kept in separate blocks become separate storeys.
    * Doors, windows and stairs aren't read from these: Claude adds them from the drawing.
  * **Units and walls:** it works out the units, and moves rooms drawn to the inside faces of the
    walls onto the wall centre lines the engine uses.
  * **DWG:** save it as DXF first (in AutoCAD, Save As › DXF).
* **A picture or PDF of a plan:** share it in the chat. Claude reads the room names and
  dimensions off it and builds the plan with the same tools. If no dimensions are written on it,
  Claude asks you for one real length to scale from.

Then `open_3d` opens the interactive model in your browser. `export_3d` writes glTF for Blender,
or IFC for Revit and ArchiCAD.

Without Claude, `FloorplanCAD import plan.dxf --view` does the same: it imports the drawing and
opens the 3D viewer.

## Furniture

`add_furniture(room, kind, against="N")` stands a piece with its back to that wall, facing into the
room; `position` 0..1 slides it along the wall. Or give `x`, `y`: its centre in mm from the room's
inside south-west corner. Kinds: bed, single bed, sofa, armchair, coffee table, dining table, table,
chair, desk, wardrobe, TV unit, storage, kitchen counter, fridge, washing machine, WC, basin, shower,
bathtub, plant. Each has a usual size and height; `width`, `depth` and `height` change them.

* **2D and DXF:** thin grey lines on layer `A-FURN`: a plan symbol for each kind, or the original
  drawing's lines for imported pieces.
* **3D:** beds with mattress and headboard, sofas with seat, back and arms, tables and chairs on legs,
  WCs, counters and wardrobes at their real heights. A dollhouse cut trims them like the walls.
  They use three Studio parts: Furniture (wood), Sofas and mattresses (fabric) and Fixtures
  (ceramic). The viewer has a Furniture button to hide them.
* **IFC:** `IfcFurniture`, `IfcSanitaryTerminal` (WC, basin, shower, bath) and `IfcElectricAppliance`.
* **Checks:** `validate` warns when a piece stands in a door's swing or blocks an opening, or sticks
  out through a wall. These are warnings, so they never stop an export.

`update_furniture` moves, turns or resizes a piece; turning keeps an imported piece's own lines.

**Your own kinds:** ask Claude for a piece the list lacks ("a pooja unit", "a jhoola", "a bar counter")
and it designs one with `add_furniture_kind`: a size, plus boxes and cylinders for its 3D shape and lines
for its plan symbol. It looks at a picture of the piece before placing it. The kind is saved in the
rules (the project's own, or a rules file to share it), so `add_furniture` can place it in any room.
`remove_item` deletes it, and renaming or removing a room takes its furniture along.

## Moving things by hand

In the app, furniture and free-standing elements (columns, symbols, pools, decks and other areas given as a
rectangle, railings and other runs) can be dragged, in the 2D plan and in 3D:

* **2D:** drag a piece. It snaps to walls and to other things' edges, else to whole centimetres (hold Alt for
  neither). The wheel zooms, dragging the paper moves it, and **Fit** shows the whole plan again.
* **3D:** click a piece to pick it, then drag it. Dragging anything else turns the view, as before.
* **Shift+click** picks several things to move together. **Turn** (R) turns a quarter, **Undo** (Ctrl+Z) takes
  the last move back, Esc lets go.
* Furniture dropped in another room belongs to that room; outside every room the move is refused. When a move
  breaks a rule (a sofa in front of a door), the app says so and keeps the move.
* Things that follow something else move with it and can't be dragged: doors, windows, a chajja over a window, a
  beam between columns, a slab that fills its room. Ask Claude to change those.
* While Claude is working on the project, dragging is off. Afterwards Claude carries on from what you moved.

## Columns and the structural grid

`add_element(kind="column", at="junctions")` puts a column at every point where walls meet: a corner, a T or a
cross. `at="exterior"` takes only the outside walls, `at="corners"` only the building's corners, and `x, y` places
one anywhere. `all_storeys=true` stacks them on every floor.

- **On plan and in the DXF:** columns join the walls' outline, with a solid fill on their own layer (`S-COLS`) and
  their id beside them. The structural grid is drawn through them on `S-GRID`: 1, 2, 3 west to east, A, B, C south
  to north. It isn't stored; it always follows the columns.
- **In 3D:** each column rises from the floor to the floor above, in the walls' material.
- **In IFC:** each becomes an `IfcColumn`, named with its grid reference (Column C4 (B-2)).
- **Checks:** a column must stand inside the building and clear of doors, windows and stairs, and must not overlap
  another. On an upper floor, validate warns when no column stands underneath (a floating column needs a transfer
  beam), when neighbours on a grid line are further apart than the kind allows (5000 mm for the built-in column),
  and when furniture stands in one.

**Element kinds are data.** The built-in kinds are a 230 x 450 `column` and a 300 `round_column`.
`define_element_kind` makes more during a chat, such as a 300 x 600 RCC column, a brick pier or a round pillar:

- its size and shape, and its height and base (omit both for a column);
- how it is drawn: solid, hatch, outline or dashed;
- its CAD layer, material slot and IFC class;
- which checks apply, from a fixed menu.

Kinds are kept like rules: in the project, or in a rules file a whole office shares. `remove_kind` deletes one.
`update_item` moves, turns (`rotation=90`) or resizes a column, and `remove_item` deletes it.

## Building elements: five buckets

Columns are one of five buckets of building elements. A bucket says how an element is placed; its kind says what
it is. Every bucket comes with built-in kinds, and `define_element_kind` adds your own during a chat, as data.

| Bucket | Placed by | Built-in kinds | Helpers (`at=`) |
| --- | --- | --- | --- |
| point | `x, y` | `column`, `round_column` | `junctions`, `exterior`, `corners` |
| wall | `over` a door or window, or `room` + `side` | `chajja` (sunshade over the head), `loft` (inside, at 2100), `sill_band` | `windows`, `openings` |
| area | `room` (or `'*'`, the whole storey) or `rect` | `sunken_slab` (-300), `raised_platform` (+450), `shaft` (a hole up through the floors), `loft_slab`, `roof_slab` | `footprint` |
| line | `path` or `ends` (two element ids, such as columns) | `beam`, `parapet`, `railing`, `compound_wall` | `outline`, `plot`, `grid` (a beam between neighbouring columns) |
| symbol | `x, y` (plan only) | `north_arrow`, `light_point`, `ceiling_fan`, `switch_board`, `socket`, `tap`, `floor_trap` | `rooms` |

- **On plan:** each element goes on its kind's layer: solid, hatched, outlined, or dashed when it's above the cut
  (chajjas, beams, lofts). A sunken or raised floor gets its level (FFL -300), and a shaft gets a cross.
- **In 3D:** each element is built at its height (a chajja 150 above the window head, a beam hanging under the
  slab, a parapet on the roof). A sunken floor drops, and a shaft cuts every floor it passes through.
- **In IFC:** each element gets its kind's class: `IfcBeam`, `IfcSlab` (ROOF or FLOOR), `IfcShadingDevice`,
  `IfcRailing`, `IfcWall`, `IfcMember` and so on. A shaft becomes an `IfcOpeningElement` in each slab it cuts.
- **Checks:** a kind turns on checks from a fixed menu:
  - inside the building;
  - clear of openings, the stair and furniture;
  - no overlap;
  - stacked over the floor below;
  - within its spacing;
  - inside one room;
  - supported at both ends (beams);
  - within its span.

  An element that can't be placed, such as a chajja over a window that's gone, is an error that names it.

## Schedules and quantities

`schedule` returns four tables, and `csv=true` also writes each one as a CSV file:

- **doors:** id, storey, the rooms it joins, type, width, height;
- **windows:** id, room, side, style, width, height, sill, glazed area;
- **elements:** every column, chajja, beam and shaft, with its size, place and volume;
- **quantities:** a first bill of quantities:
  - carpet and built-up areas;
  - wall lengths on centrelines;
  - walling volume, less the openings;
  - floor slabs, less the stair and shaft holes;
  - glazing;
  - each element kind's count, length, area and volume.

On the plan, each door and window has its id beside it (D1, W2), matching the schedules.
`drawing.opening_tags: false` turns the ids off. `drawing.schedules: true` draws the door and window schedules as
tables beside the plans.

## Elevations and sections

`preview(view="elevations")` and `export(view="elevations")` draw all four sides; `view="south"` draws one.
`add_section(through="Stair")` (or `x=` / `y=` with `look=`) adds a section line. It's marked on every plan with
lettered bubbles and arrows, and `view="A"` or `view="sections"` draws it. Both are worked out from the 3D model, so
they always match it:

- **Elevations:** the faces that face you, with what's behind them hidden.
- **Sections:** the same, beyond the cut line. Walls, slabs, columns, beams and the stair that the line cuts are
  filled.

Both carry a ground line, the levels (GROUND -0.450, FFL ±0.000, FFL +3.150, TOP OF WALLS) and a title, with
height dimensions down the left: the plinth, sills and heads of the windows and outside doors on that face
(elevations only), each storey and the overall height. Each export is a DXF of its own (`<name>-elevations.dxf`).

### Rendered elevations and sections

`style="render"` on `preview` or `export` (with `view=`) draws them in colour for a presentation:

- **Tones:** each face is filled in its material's colour, a little darker the further back it is. A roof's
  slopes are lit by their angle to the light, so a hip's sides differ. Layer `A-ELEV-TONE`.
- **Cast shadows:** by the draughtsman's convention, light from over your left shoulder at 45°. Whatever stands
  proud of a face throws a shadow as far down and to the right as it stands out: eaves, chajjas, window reveals,
  balconies, a section's cut walls. Layer `A-ELEV-SHAD`, translucent.

The line work goes on top, so the drawing still reads in black and white. The file is `<name>-<view>-render.dxf`.

| South and east elevations, rendered | Section A-A, rendered |
|---|---|
| ![](examples/render-house-south-east-render.png) | ![](examples/render-house-a-render.png) |

## Roofs

`set_roof(kind, pitch_deg, overhang_mm)` puts a pitched roof over the top storey, on any footprint:

- **gable:** two slopes and gable walls under the ends.
- **hip:** slopes on every side.
- **shed:** one slope, falling the way `falls=` says.
- **flat:** takes the pitched roof off again.

An L, T or U plan gets valleys where its wings meet, and a room with slanting or curved walls gets a slope off
each wall. `ridge=` picks the way the ridge runs (the long way by default). The eaves sit an overhang out from the
outer face of the walls and drop by the pitch over it.

The roof is in all the outputs:

- **Elevations and sections:** EAVES and RIDGE levels instead of TOP OF WALLS.
- **View `roof`:** a roof plan with the ridges, hips and valleys, the slopes' arrows and pitch.
- **Plans:** the top floor shows the eaves overhead as a dashed line (layer `A-ROOF-OTLN`).
- **3D and IFC:** an `IfcRoof` made of one `IfcSlab` (ROOF) per slope, and the gable walls.

The rules' `roof` section sets the default pitch, overhang and thickness, and the pitch range `validate` allows.
The site's height check counts the ridge.

## Sun study

`sun_study(latitude, longitude, date, times)` works out where the sun is at each time on that day and the shadow the
whole building casts on the ground then, from the 3D model. That includes the roof, chajjas, balconies and site
works.

For each hour it returns:

- the sun's altitude and azimuth;
- the shadow's area on the ground outside the building;
- how far the shadow reaches.

It also draws a site plan with every hour's shadow in its own colour (one DXF layer per hour) and a ray toward the
sun.

The times are local solar time (noon is when the sun is highest). Give `utc_offset_hours` (5.5 for India) to read
them as clock time. Give `north_deg` when north isn't the top of the drawing.

![Sun study on the winter solstice in Mumbai](examples/render-house-sun-2026-12-21.png)

## Dimensions and levels

Every plan is dimensioned the way a builder reads it, from the rules' `dimensions` section:

- **Outside each face** (`sides`), three strings, nearest first (`strings`): the openings (every jamb of the
  windows and outside doors on that face, set out from the walls), the walls (each wall that meets that face) and
  the overall size. A string with nothing more to say than the next one out is left off.
- **The grid** (`grid`): with columns, a string between the grid lines beside the bubbles, on the north and east.
- **Inside** (`internal_openings`): each door in an inside wall set out from the nearer inside face of the room it
  doesn't swing into. `internal_rooms: true` adds each room's clear width and depth (the labels give them too).
- **Levels:** levels read from the ground floor (±0.000). `storeys.plinth_mm` (450 by default) is how far the
  ground floor stands above the ground outside. Each plan has a level mark with its floor's level (FFL +3.150), the
  ground floor has the ground's (GL -0.450) outside the entrance, and sunken or raised floors show their own level.
  The plinth is built in 3D and counts toward the building's height.

Short spans lift their text clear of the line. On top of these, `add_dimension(a, b)` adds a dimension of your
own between two points or references: an element (`C3`), a door or window (`W1`, or a jamb: `W1.start`) or a grid
line (`grid:2`). It follows its items when they move; if one goes, `validate` warns and the dimension is left off.
`along` is x, y or aligned (the straight distance); `remove_item` deletes it.

## Site rules: setbacks, FSI, coverage, height

With a plot (`new_plan` with plot sizes), the rules' `site` section checks the building against bye-law limits:

- `front`: which side faces the road;
- `setbacks_mm`: front, rear, left and right, as seen from the road;
- `max_fsi`: the built-up area of every storey over the plot area (also called FAR);
- `max_coverage_pct`: the ground floor's built-up area over the plot area, as a percentage;
- `max_height_mm`: from the ground outside to the highest point, plinth and parapets included.

Breaking a limit is an error that says by how much. The setbacks are drawn as a dashed buildable area. The ground
floor's title block shows the plot area, FSI, coverage and height, and `get_plan` returns them.

## Rooms of any shape

`add_room` can take an `outline` instead of `x`, `y`, `width` and `depth`: the room's corners, anticlockwise or
clockwise. A third number on a corner, the bulge, curves the wall from that corner to the next. 0 is straight and
1 is a half circle, as in a DXF polyline. A positive bulge bows outwards and a negative one inwards, whichever
way round the corners go.

Walls at any angle join each other and the rectangular rooms beside them. Outline rooms work like any other room:

- **Windows** go on a compass side (`N`, `NE`, `E`, ... `NW`): the wall facing closest to it. Or give `edge:<n>`
  for the wall from corner n. A window on a curved wall follows the curve, one pane per facet.
- **Doors** need a straight wall.
- **The rule check, areas, furniture zones, stairs, 3D, IFC** all use the real outline.
- **Dimensions:** an aligned dimension along each slanting outside wall, and a radius for each curved one.

`get_plan` lists each outline room's walls with their edge numbers.

```python
add_room("Bay", "living", outline=[[0, 0], [6000, 0], [6000, 4000, 0.4], [0, 4000]])  # curved north wall
add_room("Study", "study", outline=[[6000, 0], [9000, 0], [10500, 2500], [9000, 4000], [6000, 4000]])  # a bay
add_window("Study", "NE", width=1500)
```

## Storeys and stairs

`add_storey` stacks a floor on top; `add_room(..., storey=1)` puts rooms on it, on the same x/y grid.
A stair goes in a `staircase` room with `add_stair(room, direction, shape, side)`:

* **Shapes:** `U` (two flights, half landing), `L` (quarter landing) or `straight`.
* **Direction:** the way you walk up the first flight.
* **Side:** which way a U or L stair turns, or which wall a straight stair runs along.
* **Start** (optional): mm from the room's start edge to the first step. By default a full
  landing is left there.
* **First flight** (optional, U and L): risers in the first flight. By default the flights are
  split evenly.
* **Winders** (optional, U and L): tapered steps that fan round the inside corner instead of the landing
  (3 for an L, 6 for a U). Each winder is a riser, so the stair needs less room.

`shape="spiral"` builds wedge treads round a central column, filling a square room. `add_stair` checks the
headroom under the turn above, and the IFC calls it a `SPIRAL_STAIR`.

**Ramps and lifts** are elements:

- `add_element(kind="ramp", ...)`: slopes from the ground outside up to the floor. The rules' `ramps` section
  checks that it is no steeper than 1 in 12 and wide enough.
- `add_element(kind="lift", ...)`: a shaft through every storey, with an overrun above the roof and a hole in
  each slab. It is marked `LIFT` on every plan and is an `IfcTransportElement` (ELEVATOR).

The engine works out the steps from the floor-to-floor height and the `stairs` rules. The house
in `examples/` has 3150 mm floor to floor, which gives 17 risers of 185 mm with 250 mm treads.
`add_stair` tells Claude whether the stair fits and what clear size it needs. The landing you step
onto at the top is on the floor above, so it's checked there, not counted in the stair room.

The floor above gets a hole over the flights. Put a room over the whole staircase room (a landing)
for the stair to arrive in.

The `stairs` rules check:

* **Each step:** riser height, tread depth, and the step formula (2 × riser + tread).
* **Size:** stair width, and the number of risers in one flight.
* **Fit:** the stair fits its room.
* **Arrival:** you step off onto a floor, inside one room, not into a wall.
* **Doors:** no door may open onto a flight or into a stairwell.
* **Joining floors:** a door can't join two storeys, and the reachability check walks up the stair.

The default limits are placeholders loosely based on India's NBC 2016; set your own local code's
numbers in the rules file.

![Two-storey house, both floors](examples/two-storey-house.png)

The DXF puts each storey in its own block (`FLOOR-0-GROUND-FLOOR`, ...), laid side by side.

* **Lower floor:** treads below the 1200 mm cut are solid, treads above it are dashed, with a
  break line, a walking line and "UP".
* **Upper floor:** the treads below the stairwell are drawn with "DN".

In 3D the stairs are solid steps with handrails, balusters and newel posts, and a guard rail runs round
the stairwell upstairs. In a dollhouse view the stair on the floor you are looking at is shown whole;
only the walls are cut.

* **IFC:** an `IfcStair` made of `IfcStairFlight`s, a landing slab and an `IfcRailing`, inside one
  `IfcBuildingStorey` per floor at the right elevation. The slab above has `IfcOpeningElement` voids.
* **Viewer:** a Floor picker (each floor, or the whole house) cuts through that floor and labels
  its rooms.

| Ground floor, cut at 1.4 m | First floor, cut at 1.4 m |
|---|---|
| ![](examples/two-storey-house-3d-ground.png) | ![](examples/two-storey-house-3d-first.png) |

## 3D

The same plan becomes a 3D model: walls with real door and window openings, sills and lintels,
floors in each room type's colour, a slab, door leaves and glass. Heights and colours come from the
`model3d` section of the rules.

![3D preview](examples/two-bed-flat-3d.png)

| Output | Opens in | How |
|---|---|---|
| Interactive viewer (`.html`) | Any browser, offline. Orbit, pan, zoom, cut height slider, top and elevation views, click a room to fly to it | `export_3d format=html` |
| glTF (`.glb`) | Blender, Windows 3D Viewer, web viewers, phones | `export_3d format=glb` |
| IFC4 (`.ifc`) | Revit, ArchiCAD, Bonsai/BlenderBIM, BIMvision. Real `IfcWall`/`IfcDoor`/`IfcWindow` in openings, `IfcSpace` with name and floor area | `export_3d format=ifc` |
| Preview image (`.png`) | Anywhere; Claude uses it to check the model | `preview_3d` |

The viewer is one HTML file with three.js (MIT, bundled in `floorplan/viewer/`) inlined, so it
works without internet. `inline_engine=false` / `--cdn` makes a ~110 KB file that loads three.js
from jsDelivr instead.

The viewer stands the house in a garden under a sky. The sky's colour follows the sun, and it also lights and
reflects off the model. The sun casts real shadows. Floors, walls and the roof wear their finishes (clay roof
tiles by default: `set_finish part=roofs`).

Once the plan has a site, the viewer shows a **Sun** panel. A plan gets its site from a `sun_study`, which stores
the latitude, longitude and time zone on the plan. In the panel you pick a date and drag the time, or press
*Play the day*: the sun moves as it really would there, from sunrise to sunset. *Eye level* views the house as
you would walking up to it.

![The viewer at eye level, an afternoon in December](examples/showcase/out/viewer-afternoon.png)
![The same house at golden hour](examples/showcase/out/viewer-golden-hour.png)

### Showcase: Villa Solstice

[`examples/showcase/build_villa.py`](examples/showcase/build_villa.py) draws a two-storey villa. It uses most of
what the engine can do:

- curved and bay rooms;
- a U stair with winders, a lift and a ramp;
- chajjas over the windows;
- a compound wall;
- a hip roof;
- furniture;
- its own finishes ([`villa-rules.yaml`](examples/showcase/villa-rules.yaml)).

[`render_villa.py`](examples/showcase/render_villa.py) then writes everything to `examples/showcase/out/`:

- plans, rendered elevations and a section;
- a roof plan;
- winter and summer sun studies for Mumbai;
- the interactive viewer, GLB and IFC.

## The app (the Studio): your files, rules and materials

The app shows every file you and Claude made, and everything the engine follows. The program serves it
from your own computer; nothing goes online. To open it:

* open **Floorplan CAD**, the app (from the `.dmg` on a Mac, from `FloorplanCAD-0.3.5-Setup.exe` on Windows):
  it opens in its own window,
* double-click the command-line program (`FloorplanCAD.exe` or `FloorplanCAD`): it opens in your browser,
* `FloorplanCAD studio [plan.json]` (in your browser), or
* ask Claude to "open the app" (or "show me house.json in the app"), which opens it in your browser.

The top bar shows whether Claude Desktop can use the program. If it can't yet, **Add to Claude Desktop**
sets it up; then quit and reopen Claude Desktop. (Installing the `.mcpb` extension does the same.)

The window has three columns. The left one folds down to icons with the button at its bottom, and the
app remembers how you left it.

* **Projects** (left): one folder per job in your plans folder (`Documents/Floorplans`). **+** makes one:
  * **from a DXF drawing**: its rooms, walls, doors, windows and stair are read into a plan;
  * **from a 3D HTML file** made by this program: you can change its materials, and they are saved
    back into the file, so it looks the same when you send it to someone;
  * **empty**: ask Claude to draw the plan.

  A project folder holds the source file, the plan, every export, and `project.json` with the project's
  own materials and the rules file it uses. **Other files** lists what's outside any project (older
  plans, or what Claude Desktop made); **Make project** moves a plan and its files into a project.
* **The open project** (middle), with its tabs along the top:
  * **Files:** a dropdown of the project's files by what they are (2D DXF, 3D DXF, 3D picture), grouped by
    plan, and the chosen file below it at full width. Files Claude saves show up within a few seconds.
  * **Materials:** what each part of the building is made of: walls, floors, door leaves, window glass,
    stairs, railings, slab edges, furniture. Floors can differ by room, for example oak planks
    everywhere but anti-skid tiles in bathrooms. The choices belong to this project only, and the 3D
    view beside them changes straight away.
  * **Rules:** which rules file the project uses, and every rule in the same forms as the library.
    A change made here belongs to this project only and is marked; ↺ puts one back, **Undo them all**
    puts them all back, and **Save as a rules file…** turns them into a new rules file that other
    projects can use.

  Each file has its own page:
  * a **plan**: in **2D** (the drawing as AutoCAD will show it) or in **3D** (the live model), one at a
    time, and nothing else: **Details** opens the rooms, areas and rule check, **Download** gives the 2D or
    3D DXF, and **More** in 3D the other controls. It opens in 2D, also when there is only a plot. While Claude builds, the view you chose follows
    along and says what Claude is doing; in 3D your camera, floor and switches stay as you set them;
  * a **DXF**: the drawing rendered in its own colours or in black and white, its units and layers under **Details**;
  * a **3D viewer** (`.html`): the viewer itself, or full screen;
  * a **GLB or IFC**: what it holds, and the plan it was made from in 3D;
  * a **picture**: the picture.

  Every page has Download and Show in folder.
* **Claude** (right): Claude Code, running on your computer with your own Claude account, with only the
  Floorplan CAD tools. Each project has its own chat, and Claude works in that project's folder with its
  materials and rules. The plan it works on stays in the middle; exports it
  makes on the way are in the Files list. If Claude Code isn't installed or signed in,
  the panel shows the one command to run, or a **Sign in** button.

The **library** (left, under Library) is shared by every project:

* **Materials:** 27 to start with: plaster, brick, concrete, vitrified, anti-skid and terracotta tiles,
  oak and walnut planks, marble, kota stone, granite, sandstone, teak, laminate, glass, steel, fabrics
  and more. Each is drawn by code, so they tile seamlessly and cost nothing to ship. **Add your own:**
  upload a photo of a texture, such as a tile sample or a wood board, or make one from a pattern (wood,
  planks, tiles, bricks, marble, speckle, brushed metal, noise, solid) in your own colours. Say how big
  one repeat is in real life, and the 3D model shows it at that size. Claude can also draw one from
  shapes (herringbone, hexagon tiles, Athangudi-style patterns, terrazzo), change any material, or
  delete one of yours.
* **Rules files:** **Default**, plus any you make (**New**, **Copy**, **Rename**, **Delete**), such as
  one per client or per building code. Each project picks one; editing a rules file changes every project
  that uses it. Every rule is a form: walls, heights, doors and windows, stairs, labels, drawing, CAD
  layers. Room types are an editable table (colours, minimum areas and widths, window ratios, door
  widths), and you can add new ones. There is also a list of which rooms may not connect, and which rooms
  the entrance should open from. Changed values are marked, and ↺ puts each one back. **Download** saves a
  rules file; **Load from a file** uses someone else's (it is checked first: it must draw and check a
  plan). This is how a team shares one set of rules.

**Units:** the **m | ft** switch at the top shows and takes every size in metres (and millimetres) or in
feet and inches. In feet you can type `12'-6"`, `12' 6"`, `150"` or `4½"`; a bare number means inches,
and `3.8 m` still works. Room labels, dimensions and areas follow (sq ft), and DXF exports are drawn in
inches with architectural units, so AutoCAD measures in feet and inches.

The library is saved in `Floorplans/Studio`: `materials.yaml`, `rules.yaml` (Default), `rules/*.yaml`
(the others), `textures/` (uploaded images) and `settings.json` (units, the last project). Claude reads
the same files, so whatever you set in the app, Claude follows on its next step. Claude can also do all
of this for you: "use white marble for the floors and grey anti-skid tiles in the bathrooms", "make a
herringbone grey oak floor", "use the tile photo at C:\Users\me\Pictures\tile.jpg for the kitchen",
or "bedrooms must be at least 11 m²". With a project open, a rule Claude changes belongs to that
project only, unless you ask for the rules file to change.

**One thing can have its own material**, whatever its finish: water in a pool, planks on a deck, a green sofa.
Claude makes the material (`add_material`) and gives it to that element or piece (`material=` on `add_element`,
`update_item`, `add_furniture`, `update_furniture`), or to every one of a kind it designs, part by part
(`define_element_kind`, `add_furniture_kind`).

Textures appear in the interactive 3D viewer (`.html`) and in GLB files. The PNG previews use each
material's own texture. IFC keeps plain colours.

## The Claude panel: models and attachments

* **Model:** pick which Claude model answers, under the message box. Default is Claude Code's own choice; Fable, Opus,
  Sonnet and Haiku are always the newest of each. The choice holds for every chat, from your next message on.
* **Attach** a picture, a PDF or a DXF with the paper clip, or drop or paste it in the panel (up to 10 files, 25 MB
  each). Claude sees pictures and PDFs, so it can draw a plan from a sketch or a scan; it reads a DXF into a plan, and
  makes a texture of a photo of tiles or fabric. The files are kept in the project's `attachments` folder.
* A DWG has to be saved as DXF first, and an iPhone HEIC photo as JPG.

## My style: Claude learns how you like it

Tell Claude a lasting preference in any chat ("always put the kitchen in the south-east", "no door in line with the
bed") and it keeps it as a short note. It reads the notes before every plan, also in a new chat and in Claude Desktop.

* **My style** (in the sidebar, under Library) holds the general notes, for every project (`Studio/style.yaml`). Notes
  for one house or client are at the top of that project's **Rules** tab (in its `project.json`), and win over the
  general ones. What you ask for in the chat wins over both.
* The chat shows each note as Claude saves it, with **Undo**. You can add, edit and delete notes yourself.
* Claude saves only what you tell it, never a one-off request, a guess from what you drag, or text in a drawing.
* What can be measured ("bedrooms at least 12 m²") goes in your rules instead, so every plan is checked against it.

## Your own rules

Copy only what you want to change from [floorplan/rules/default.yaml](floorplan/rules/default.yaml)
into your own file. [examples/custom-rules.yaml](examples/custom-rules.yaml) changes wall colour,
layer names, label format (sq ft), bedroom fill and minimum area, and adds a forbidden adjacency:

![custom rules](examples/two-bed-flat-custom.png)

Point the engine at it with `FLOORPLAN_RULES=path/to/rules.yaml`, or pass `rules_file` to `new_plan`.
The order is: built-in defaults, then the library's materials, then the project's rules file
(`Floorplans/Studio/rules.yaml` for Default), then the project's own rule changes and materials, then a
plan's own rules file.

The default room minimums are placeholders loosely based on India's NBC 2016. Check them
against the code that applies to your site.

## The Mac app: FloorplanCAD.app

`FloorplanCAD-0.3.1-mac.dmg` is the only thing to install on a Mac. Open the `.dmg` and drag
**Floorplan CAD** into Applications.

* **Opening it** opens one window with everything inside it: your files with a page for each, the
  rules, the materials and live 3D. Nothing opens in a browser, and closing the window quits the app.
* **Install in Claude Desktop** in the window's top bar installs the Claude extension,
  which travels inside the app. Claude Desktop shows its own install box with the plans folder already
  filled in; click Install. You don't need the separate `.mcpb` file.
* **Updating:** install the new app over the old one. If Claude has an older extension, the window shows
  **Update it to 0.3.1**; click it and confirm in Claude Desktop.
* **One folder:** the app always uses the folder chosen for the Claude extension, so it lists everything
  Claude makes. If you change that folder in Claude Desktop's settings, the app follows.
* It has a Dock icon and the usual menus; ⌘Q quits. No Terminal window opens.
* **Download** buttons save to your Downloads folder. A 3D viewer file's **Full screen** fills the window
  (Esc to come back).
* Claude does not need the app open: it starts its own copy from the extension.
* **First time only:** the app is not signed with an Apple Developer ID, so macOS stops it. Right-click
  the app → **Open** → **Open**. On macOS 15 and later, if there is no Open button: try to open it once,
  then go to System Settings → Privacy & Security → **Open Anyway**.

`FloorplanCAD-0.3.1-darwin.mcpb` is the same extension on its own, for people who only want it in Claude.

## The Windows app: Floorplan CAD

`FloorplanCAD-0.3.5-Setup.exe` is the only thing to install on Windows. It works just like the Mac app.
[docs/Floorplan-CAD-Windows-guide.pdf](docs/Floorplan-CAD-Windows-guide.pdf) walks a Windows user through installing it,
connecting Claude and working with both. Rebuild it with `uv run --with reportlab python scripts/make_windows_guide.py`.

* **Installing:** run it and click through. It installs for you alone, so it needs no administrator rights.
  It goes into `%LOCALAPPDATA%\Programs\Floorplan CAD`, with a Start menu entry and a desktop shortcut.
* **Opening it** opens one window with everything inside it: files, rules, materials and live 3D.
  * It uses Microsoft Edge WebView2, which Windows 10 and 11 already have.
  * On a PC without it, the app opens in your browser instead and says why.
* **Install in Claude Desktop** in the top bar installs the Claude extension carried inside the app.
  Claude Desktop shows its install box with the plans folder filled in; click Install.
* **Updating:** run the new Setup over the old one. Then click **Update it to 0.3.5** if the window shows it.
* **Uninstalling:** Settings → Apps → Floorplan CAD. Your plans folder is left alone.
* **First time only:** the installer isn't signed with a code-signing certificate, so SmartScreen may say
  "Windows protected your PC". Click **More info** → **Run anyway**.

## The Windows program: FloorplanCAD.exe

This is the command-line program and the extension's own server, for people who don't want the app.
It ships as one self-contained program. It needs no Python, and Claude Desktop starts it for you.

| Do this | What happens |
|---|---|
| Double-click **`FloorplanCAD-0.3.5-win32.mcpb`** | Claude Desktop installs it as an extension and asks where to save plans |
| *or* double-click **`FloorplanCAD.exe`** | Opens the app in your browser; **Add to Claude Desktop** there (or **1** in the window) adds it to Claude Desktop's config, saving plans in `Documents\Floorplans`; restart Claude Desktop |
| `FloorplanCAD.exe mcp` | The MCP server itself, which is what Claude runs |
| `FloorplanCAD.exe import plan.dxf --view` | Import a drawing and open it in 3D, no Claude needed |
| `FloorplanCAD.exe export3d plan.json --ifc plan.ifc` | Any command-line tool (`--help` lists them) |

For Claude Code, run `claude mcp add floorplan-cad -- "C:\path\to\FloorplanCAD.exe" mcp`.

### Building it

PyInstaller builds a program only for the system it runs on, so build the `.exe` on Windows.
Either way also produces the `.mcpb` extension.

* **On a Windows PC:** run `powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1`.
  * It installs uv if needed and builds everything in one PyInstaller run: `dist-win\FloorplanCAD.exe`, the
    extension, the app in `dist-win-app\FloorplanCAD`, and `dist-win-app\FloorplanCAD-<version>-Setup.exe` (with
    [NSIS](https://nsis.sourceforge.io) installed: `winget install NSIS.NSIS`).
  * The tests run in parallel while PyInstaller builds. `-NoTest` skips them.
  * PyInstaller's work folder (`build\win`) is kept, so a rebuild reuses what has not changed. `-Clean` starts
    from scratch: use it for a release.
  * `-Fast` compresses the installer quickly: a bigger file, minutes sooner. For test builds, not releases.
* **On a Mac or Linux machine with Docker:** run `scripts/build_windows_docker.sh`.
  * It runs Windows Python and PyInstaller under Wine, inside an x86-64 Debian container, and
    writes `dist-win/FloorplanCAD.exe`.
  * Everything comes from official sources: Debian's Wine, python.org's Windows Python and PyPI's
    Windows packages.
  * `scripts/test_windows_docker.sh` then runs the `.exe` under Wine: every export, then a full MCP session
    driven from this machine.
  * On Apple Silicon, Docker emulates x86 with Rosetta, which crashes on the overlapped I/O behind Windows'
    default asyncio loop. The test therefore sets `FLOORPLAN_ASYNCIO=selector`, which you can also set to run the
    `.exe` under Wine yourself. Real Windows never needs it.
* **On GitHub:** push this folder to a GitHub repository, then run the **build** workflow from
  the Actions tab, or push a tag like `v0.3.1`.
  * It builds the Windows and macOS programs and runs the tests.
  * It smoke-tests each program, including a full MCP session.
  * Download the results from the run's artifacts.

The Windows app and its installer come next, because the app carries `dist-win/FloorplanCAD-<version>-win32.mcpb`.
`scripts/build_windows_app_docker.sh` makes `dist-win-app/FloorplanCAD/Floorplan CAD.exe` and
`dist-win-app/FloorplanCAD-<version>-Setup.exe`. The installer is built with NSIS (`packaging/windows-installer.nsi`).
On a Windows PC, `scripts\build_windows.ps1` makes both.

On macOS, `uv run --group build pyinstaller packaging/floorplan-cad.spec` makes `dist/FloorplanCAD`
(about 100 MB). `uv run python scripts/pack_mcpb.py dist/FloorplanCAD` wraps it as an extension.

The Mac app is built from the same spec, after the extension, because the app carries
`dist/FloorplanCAD-<version>-darwin.mcpb` inside it:

```bash
FLOORPLAN_MAC_APP=1 uv run --group build pyinstaller packaging/floorplan-cad.spec --noconfirm --distpath dist-app --workpath build/macapp
```

That makes `dist-app/FloorplanCAD.app`. To put it in a `.dmg`, copy it into an empty folder next to a
link to `/Applications`, then run
`hdiutil create -volname "Floorplan CAD" -srcfolder <folder> -format UDZO FloorplanCAD-0.3.1-mac.dmg`.
To share it without the first-time warning, sign it with a Developer ID and notarize it
(`codesign`, then `xcrun notarytool`); that needs a paid Apple Developer account.

## Install from source

Needs [uv](https://docs.astral.sh/uv/). It works the same on Windows, macOS and Linux.

```
uv sync
uv run pytest -n auto
```

`-n auto` runs the tests in parallel, one worker per core (about a minute instead of four); plain
`uv run pytest` runs them one at a time.

### Claude Code
This folder already has `.mcp.json`. Open Claude Code here and the `floorplan` tools appear.

### Claude Desktop from source (Windows)
`uv run floorplan-cad install-claude` adds it for you. To do it by hand, add this to `%APPDATA%\Claude\claude_desktop_config.json` and restart Claude Desktop:

```json
{
  "mcpServers": {
    "floorplan": {
      "command": "uv",
      "args": ["--directory", "C:\\path\\to\\floorplan-cad", "run", "floorplan-mcp"],
      "env": {
        "FLOORPLAN_WORKDIR": "C:\\Users\\you\\Documents\\FloorPlans",
        "FLOORPLAN_RULES": "C:\\path\\to\\your-rules.yaml"
      }
    }
  }
}
```

### DWG output
Install the free [ODA File Converter](https://www.opendesign.com/guestfiles/oda_file_converter).
`export` with `format: "dwg"` then works. DXF needs nothing extra and AutoCAD opens it directly.

## Command line (no Claude)

```
uv run floorplan validate examples/two-bed-flat.json
uv run floorplan export examples/two-bed-flat.json -o plan.dxf --png plan.png
uv run floorplan --rules my-rules.yaml export plan.json -o plan.dxf
uv run floorplan export3d examples/two-bed-flat.json --html v.html --glb m.glb --ifc m.ifc --png m.png --cut 1400
uv run floorplan rules            # print the rules in force
```

## Limits of this first version

* Rooms with an outline can't be stretched with `extend_room` or `width=`/`depth=`. Give them a new outline instead.
  Doors need a straight wall. `import_dxf` still reads only walls running along x and y.
* Stairs have flat treads: no nosings or stringers. The step solids run down to the floor (no open risers).
  A stair fills its room from one end; it can't sit in a corner of a bigger room.
* Every storey must sit within the same grid. There are no split levels beyond sunken or raised parts of a floor.
* There is one roof, over the top storey. A lower wing of a stepped building gets no roof of its own unless you
  give it a `roof_slab`. Gable roofs on an L or T plan carry each wing's ridge through to its gable ends, rather
  than hipping where the wings meet. Dormers, skylights and roof tiles aren't modelled.
* Furniture is rectangular blocks, cylinders and simple shapes, not detailed models; an imported piece with
  an irregular outline (an L-shaped sofa) is one solid of that outline at the kind's height.
* 3D doors are shown open at 90° (like the plan symbol), sliding doors closed. Windows have a sill bar
  and a mullion, not a full frame. Door frames and window sills aren't modelled.
* Dimensions are to wall centrelines. Elements and furniture are dimensioned only with `add_dimension`, and
  strings round an L- or T-shaped room's inside aren't drawn.
* Columns sit centred on the point they're given (the helpers use wall centrelines), not flush with a wall face.
  Room areas don't subtract columns, and the
  walling quantity doesn't subtract columns or beams inside the walls.
* Elevations and sections are worked out from the 3D model. Furniture is left out of them.
  A section is a straight line along x or y, and an elevation leaves out site works more than 1.5 m outside the
  building, such as a compound wall.
* Rendered views use the 45° convention, not the real sun, and only faces square to you take shadows. The sun
  study's shadows fall on flat ground: not on the building itself, a sloping site or the neighbours.
* There is no presentation plan (floor finishes and shadows on the plan) and no PDF sheet yet.
* The quantities are a first estimate for a quantity surveyor to check, not a priced bill.
* Labels in very small rooms can overlap a door swing.
* The IFC passes ifcopenshell's schema validation and its geometry builds, but has not been opened
  in Revit or ArchiCAD yet.
* Not yet opened in a real copy of AutoCAD. The DXF passes ezdxf's strict audit
  (0 errors, 0 fixes); test it in AutoCAD before relying on it.
* `examples/two-bed-flat-custom.dxf` was exported with `--force`: the custom rules flag
  Bed 2 (11.9 m² < 12) and the dressing-room door on purpose.

## Contributing

Bug reports, drawings that don't import well, building rules and code are all welcome: see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Floorplan CAD is licensed under the [Apache License 2.0](LICENSE). The apps include third-party libraries under their own licenses, listed in [THIRD-PARTY-NOTICES.txt](THIRD-PARTY-NOTICES.txt).

Floorplan CAD is an independent project, not made or endorsed by Anthropic. Claude is a trademark of Anthropic.
