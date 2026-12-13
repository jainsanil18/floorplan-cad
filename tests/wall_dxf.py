"""A made-up floor plan drawn the way architects usually draw: walls as pairs of lines (no room outlines),
doors as blocks with a swing arc in wall gaps, windows as lines on a window layer, a stair on a stair layer,
and rooms only as labels, some with sizes. Living and dining share one open space with no wall between.
Furniture: a sofa, a dining table and two chairs on a furniture layer, a bed and a WC as blocks, and an L of
kitchen counter drawn only as its front line (the walls close it off), as architects draw counters."""

from pathlib import Path

import ezdxf
from shapely.geometry import LineString, box
from shapely.ops import unary_union

EXT, INT = 230, 115

# wall centre lines (mm): the outer box and the partitions
OUTER = [((0, 0), (9000, 0)), ((9000, 0), (9000, 8000)), ((9000, 8000), (0, 8000)), ((0, 8000), (0, 0))]
INNER = [((6000, 0), (6000, 4000)),           # dining | kitchen
         ((0, 4000), (9000, 4000)),           # front rooms | corridor
         ((0, 5200), (9000, 5200)),           # corridor | back rooms
         ((4500, 5200), (4500, 8000)),        # bedroom | toilet
         ((6500, 5200), (6500, 8000))]        # toilet | stair
# gaps cut through the walls: (x0, y0, x1, y1, what)
DOORS = [(5940, 1550, 6060, 2450, "door"),      # dining -> kitchen, 900
         (-120, 4200, 120, 5100, "door"),       # entrance into the corridor, 900
         (2000, 5140, 2900, 5260, "door"),      # corridor -> bedroom
         (5000, 5140, 5750, 5260, "door"),      # corridor -> toilet, 750
         (1000, 3940, 2000, 4060, "gap"),       # living -> corridor, open 1000
         (6800, 5140, 8800, 5260, "gap")]       # corridor -> stair, open 2000
WINDOWS = [(500, -120, 2500, 120), (1000, 7880, 2500, 8120), (8880, 1000, 9120, 2500)]
LABELS = [(1700, 2000, "LIVING\\P3.39 x 3.77"), (4700, 2000, "DINING\\P2.39 x 3.77"),
          (7500, 2000, "KITCHEN\\P9'-3\"X12'-4\""), (2200, 6600, "BEDROOM\\P4.33 x 2.63"),
          (5500, 6600, "TOILET"), (4500, -1500, "GROUND FLOOR PLAN")]


def make(path: Path) -> Path:
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 4  # mm
    for name in ("WALLS", "WINDOW", "DOOR", "STAIRS", "TEXT", "FURNITURE"):
        doc.layers.add(name)
    blk = doc.blocks.new("DOOR_LEAF")
    blk.add_line((0, 0), (0, 1), dxfattribs={"layer": "DOOR"})
    blk.add_arc((0, 0), 1, 0, 90, dxfattribs={"layer": "DOOR"})
    msp = doc.modelspace()

    walls = unary_union([LineString(s).buffer(EXT / 2, cap_style=2, join_style=2) for s in OUTER]
                        + [LineString(s).buffer(INT / 2, cap_style=2, join_style=2) for s in INNER])
    walls = walls.difference(unary_union([box(*d[:4]) for d in DOORS] + [box(*w) for w in WINDOWS]))
    for poly in getattr(walls, "geoms", [walls]):
        for ring in [poly.exterior, *poly.interiors]:
            pts = list(ring.coords)
            for a, b in zip(pts, pts[1:]):
                msp.add_line(a, b, dxfattribs={"layer": "WALLS"})
    for x0, y0, x1, y1 in WINDOWS:  # three lines along each window: outer frame, glass, inner frame
        if x1 - x0 > y1 - y0:
            for y in (y0 + 5, (y0 + y1) / 2, y1 - 5):
                msp.add_line((x0, y), (x1, y), dxfattribs={"layer": "WINDOW"})
        else:
            for x in (x0 + 5, (x0 + x1) / 2, x1 - 5):
                msp.add_line((x, y0), (x, y1), dxfattribs={"layer": "WINDOW"})
    for x0, y0, x1, y1, what in DOORS:
        if what != "door":
            continue
        if x1 - x0 > y1 - y0:  # a gap in a horizontal wall: hinge at the left end, leaf swings up
            w = x1 - x0
            msp.add_blockref("DOOR_LEAF", (x0, y1), dxfattribs={"xscale": w, "yscale": w, "zscale": w, "rotation": 0})
        else:  # a gap in a vertical wall, mirrored the way CAD users often place doors
            w = y1 - y0
            msp.add_blockref("DOOR_LEAF", (x1, y0), dxfattribs={"xscale": -w, "yscale": w, "zscale": w, "rotation": 90})
    for k in range(10):  # a straight flight: treads every 250 mm, plus its outline
        msp.add_line((6800, 5500 + 250 * k), (8700, 5500 + 250 * k), dxfattribs={"layer": "STAIRS"})
    msp.add_lwpolyline([(6800, 5500), (8700, 5500), (8700, 7750), (6800, 7750)], close=True, dxfattribs={"layer": "STAIRS"})
    msp.add_text("UP", dxfattribs={"layer": "STAIRS", "height": 150, "insert": (7600, 5600)})
    msp.add_lwpolyline([(400, 400), (2400, 400), (2400, 1300), (400, 1300)], close=True, dxfattribs={"layer": "FURNITURE"})  # a sofa
    msp.add_lwpolyline([(3700, 1600), (4900, 1600), (4900, 2400), (3700, 2400)], close=True, dxfattribs={"layer": "FURNITURE"})  # table
    for y in (2500, 1050):  # a chair each side of it
        msp.add_lwpolyline([(4075, y), (4525, y), (4525, y + 450), (4075, y + 450)], close=True, dxfattribs={"layer": "FURNITURE"})
    msp.add_lwpolyline([(6058, 600), (8400, 600), (8400, 3942)], dxfattribs={"layer": "FURNITURE"})  # counter front
    bed = doc.blocks.new("BED_DOUBLE")
    bed.add_lwpolyline([(0, 0), (1800, 0), (1800, 2000), (0, 2000)], close=True)
    for x in (100, 950):
        bed.add_lwpolyline([(x, 1600), (x + 750, 1600), (x + 750, 1900), (x, 1900)], close=True)
    msp.add_blockref("BED_DOUBLE", (150, 5880))  # clear of the bedroom door's swing
    wc = doc.blocks.new("WC")
    wc.add_lwpolyline([(0, 0), (400, 0), (400, 180), (0, 180)], close=True)
    wc.add_circle((200, 400), 190)
    msp.add_blockref("WC", (6200, 7880), dxfattribs={"rotation": 180})  # back to the north wall
    for x, y, t in LABELS:
        m = msp.add_mtext(t, dxfattribs={"layer": "TEXT", "char_height": 150})
        m.set_location((x, y), attachment_point=5)
    doc.saveas(path)
    return path
