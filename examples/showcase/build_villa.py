"""Villa Solstice: a two-storey house built through the MCP tools, as Claude would, to show what the engine can do.

Curved and slanting walls (a bowed living room, a bay), windows that follow the curve, an L stair with winders,
a lift through both floors, an entrance ramp, chajjas, a hip roof, a section, a plot with a compound wall,
furniture. Run from the repo root:  uv run python examples/showcase/build_villa.py
"""

import json
from pathlib import Path
import re

from floorplan import server as sv

OX, OY = 4500, 5500  # the building's south-west corner on the plot
import os

STAIR_SHAPE, STAIR_SIDE = os.environ.get("STAIR", "U right").split()
STAIR_DOOR, LANDING_DOOR = float(os.environ.get("SD", 0.15)), float(os.environ.get("LD", 0.85))


def P(x, y, *b):
    return [x + OX, y + OY, *b]


def room(name, rtype, x0, y0, x1, y1, storey=0):
    return sv.add_room(name, rtype, x0 + OX, y0 + OY, x1 - x0, y1 - y0, storey=storey)


def j(out):
    return json.loads(out) if isinstance(out, str) else out


sv.new_plan("Villa Solstice", plot_width_mm=21000, plot_depth_mm=24000,
            rules_file=str(Path(__file__).with_name("villa-rules.yaml")))

# ---- ground floor -------------------------------------------------------------------------------------------------
BOW = [P(0, 0, 0.22), P(7000, 0), P(7000, 6000), P(0, 6000)]  # the south wall bows out 770 mm
BAY = [P(7000, 0), P(11500, 0), P(11500, 1500), P(12700, 2400), P(12700, 3600), P(11500, 4500), P(11500, 6000), P(7000, 6000)]
sv.add_room("Living", "living", outline=BOW)
sv.add_room("Dining", "kitchen", outline=BAY)
room("Stair", "staircase", 0, 6000, 2800, 11000)
room("Foyer", "corridor", 2800, 6000, 4800, 11000)
room("Guest", "bedroom", 4800, 6000, 8800, 11000)
room("Utility", "utility", 8800, 6000, 11500, 8500)
room("Bath", "bathroom", 8800, 8500, 11500, 11000)

sv.add_door("Foyer", "outside", side="N", width=1200)
sv.add_door("Living", "Foyer")
sv.add_door("Dining", "Living", style="sliding", width=1800, position=0.7)
sv.add_door("Guest", "Foyer", position=0.25)
sv.add_door("Bath", "Guest", position=0.5)
sv.add_door("Utility", "Dining", position=0.5)
sv.add_door("Stair", "Foyer", position=STAIR_DOOR)

sv.add_window("Living", "S", width=4800, style="sliding")  # round the curve, a pane per facet
sv.add_window("Living", "W", width=1800)
sv.add_window("Dining", "E", width=1000)  # the bay's front
sv.add_window("Dining", "NE", width=800)
sv.add_window("Dining", "SE", width=800)
sv.add_window("Dining", "S", width=1800)
sv.add_window("Guest", "N", width=1800)
sv.add_window("Bath", "E", width=900)
sv.add_window("Utility", "E", width=900)
sv.add_window("Stair", "W", width=1200)

sv.add_stair("Stair", direction="N", shape=STAIR_SHAPE, side=STAIR_SIDE, winders=True)

# ---- first floor --------------------------------------------------------------------------------------------------
sv.add_storey(name="First floor")
sv.add_room("Master", "bedroom", outline=BOW, storey=1)
sv.add_room("Study", "study", outline=BAY, storey=1)
room("Landing", "staircase", 0, 6000, 2800, 11000, storey=1)
room("Family", "living", 2800, 6000, 8800, 11000, storey=1)
room("Lobby", "corridor", 8800, 6000, 11500, 8500, storey=1)
room("Bath 2", "bathroom", 8800, 8500, 11500, 11000, storey=1)

sv.add_door("Landing", "Family", position=LANDING_DOOR)
sv.add_door("Master", "Family", position=0.45)
sv.add_door("Study", "Family", position=0.5)
sv.add_door("Bath 2", "Family", position=0.5)
sv.add_door("Lobby", "Family", position=0.5)

sv.add_window("Master", "S", width=4800, style="french")
sv.add_window("Master", "W", width=1500)
sv.add_window("Study", "E", width=1000)
sv.add_window("Study", "NE", width=800)
sv.add_window("Study", "SE", width=800)
sv.add_window("Study", "S", width=1500)
sv.add_window("Family", "N", width=2400)
sv.add_window("Bath 2", "E", width=900)
sv.add_window("Lobby", "E", width=900)
sv.add_window("Landing", "W", width=1200)

# ---- elements, site, roof -----------------------------------------------------------------------------------------
sv.add_element(kind="lift", x=OX + 10150, y=OY + 7250)  # in the utility room, rising to the lobby
sv.add_element(kind="ramp", x=OX + 3800, y=OY + 11115 + 2700)  # down from the front door to the garden
sv.add_element(kind="chajja", at="windows", all_storeys=True)
for e in j(sv.validate())["errors"]:  # the bay's corners: a chajja each side of a corner would collide
    m = re.search(r"overlaps (CH\d+)", e["message"])
    if e["rule"] == "element-overlap" and m:
        sv.remove_item(m.group(1))
sv.add_element(kind="compound_wall", at="plot")
sv.add_element(kind="north_arrow", x=19000, y=22000)
sv.add_section(through="Stair")
sv.set_roof(kind="hip", pitch_deg=26, overhang_mm=600)

# ---- furniture ----------------------------------------------------------------------------------------------------
for args in [("Living", "sofa", "W"), ("Dining", "dining_table", None),
             ("Guest", "bed", "W"), ("Guest", "wardrobe", "E"),
             ("Bath", "wc", "N"), ("Bath", "basin", "S"), ("Bath", "shower", "E"),
             ("Utility", "washing_machine", "N")]:
    r, k, wall = args
    sv.add_furniture(r, k, against=wall) if wall else sv.add_furniture(r, k)
for args in [("Master", "bed", "W"), ("Master", "wardrobe", "N"), ("Study", "desk", "N"), ("Study", "armchair", "W"),
             ("Family", "sofa", "N"), ("Bath 2", "bathtub", "N"), ("Bath 2", "wc", "E"),
             ("Bath 2", "basin", "S")]:
    r, k, wall = args
    sv.add_furniture(r, k, against=wall) if wall else sv.add_furniture(r, k)

sv.add_furniture("Living", "tv_unit", against="E", position=0.2)
f = j(sv.add_furniture("Dining", "counter", against="N"))
sv.update_furniture(f["furniture"]["id"], x=1350)  # the west end of the wall: clear of the utility door
sv.add_furniture("Family", "coffee_table", x=2400, y=3300)
sv.update_furniture([f for f in j(sv.get_plan())["furniture"] if f["kind"] == "dining_table"][0]["id"], x=2300, y=2000)

v = j(sv.validate())
print("errors:", v["error_count"], "warnings:", v["warning_count"])
for e in v["errors"] + v["warnings"]:
    print(" ", e["severity"] if "severity" in e else "", e["rule"], e.get("where", ""), e["message"])
