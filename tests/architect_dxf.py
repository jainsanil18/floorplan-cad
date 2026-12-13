"""A DXF drawn the way an architect might: room outlines on the inside faces of 150 mm walls, in
centimetres with no units set, an L-shaped living room, wall lines, a bed, a door arc, a sheet
border, a north point and labels with area lines. Used by the importer test."""

import ezdxf
from shapely.geometry import Polygon, box

WALL = 150  # mm, every wall
ORIGIN = (120000, 50000)  # cm: drawings rarely sit at 0,0
TRUTH = {  # centre-line rectangles (mm) the importer should recover; Living is L-shaped
    "Living": [(0, 0, 5000, 4000), (0, 4000, 2500, 6500)],
    "Kitchen": [(2500, 4000, 5000, 6500)],
    "Master Bedroom": [(5000, 0, 8500, 4000)],
    "Bath": [(5000, 4000, 6500, 6500)],
    "Bedroom 2": [(6500, 4000, 8500, 6500)],
}
LABELS = {"Living": "LIVING / DINING", "Kitchen": "KITCHEN", "Master Bedroom": "MASTER BEDROOM", "Bath": "BATH", "Bedroom 2": "BEDROOM 2"}


def cm(x, y):
    return (ORIGIN[0] + x / 10, ORIGIN[1] + y / 10)


def write(path):
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 0
    msp = doc.modelspace()
    for name, rects in TRUTH.items():
        outline = Polygon(box(*rects[0]))
        for r in rects[1:]:
            outline = outline.union(box(*r))
        inner = outline.buffer(-WALL / 2, join_style="mitre")
        msp.add_lwpolyline([cm(*p) for p in list(inner.exterior.coords)[:-1]], close=True, dxfattribs={"layer": "0"})
        c = inner.representative_point()
        msp.add_text(LABELS[name], dxfattribs={"layer": "TEXT", "height": 15}).set_placement(cm(c.x, c.y))
        msp.add_text("18.7 m²", dxfattribs={"layer": "TEXT", "height": 10}).set_placement(cm(c.x, c.y - 300))
        msp.add_text("4.85 x 3.85", dxfattribs={"layer": "TEXT", "height": 10}).set_placement(cm(c.x, c.y - 500))
        for a, b in zip(list(inner.exterior.coords), list(inner.exterior.coords)[1:]):  # wall faces as plain lines
            msp.add_line(cm(*a), cm(*b), dxfattribs={"layer": "WALLS"})
    msp.add_lwpolyline([cm(5500, 500), cm(7300, 500), cm(7300, 2500), cm(5500, 2500)], close=True, dxfattribs={"layer": "FURN"})  # bed
    msp.add_arc(cm(5075, 3000), 90, 0, 90, dxfattribs={"layer": "DOORS"})
    msp.add_lwpolyline([cm(-3000, -3000), cm(12000, -3000), cm(12000, 10000), cm(-3000, 10000)], close=True, dxfattribs={"layer": "BORDER"})
    msp.add_text("N", dxfattribs={"height": 30}).set_placement(cm(10000, 8000))
    msp.add_text("GROUND FLOOR PLAN", dxfattribs={"height": 40}).set_placement(cm(0, -2000))
    doc.saveas(path)
    return path
