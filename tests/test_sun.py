"""Sun study: solar position against known values, shadows that follow the sun, the site plan it draws."""

import datetime as dt
import json
import math

import pytest

from floorplan.sun import sun_position, toward_sun


def _j(x):
    if isinstance(x, list):
        x = next(s for s in x if isinstance(s, str) and s.startswith("{"))
    return json.loads(x)


@pytest.mark.parametrize("lat, lon, when, off, alt, az", [
    # equinox noon on the equator at Greenwich: the sun nearly overhead
    (0.0, 0.0, dt.datetime(2026, 3, 20, 12, 7), 0.0, 89.5, None),
    # Mumbai, winter solstice, local solar noon: 90 - 19.07 - 23.44 = 47.5, due south
    (19.07, 72.88, dt.datetime(2026, 12, 21, 12, 0), 72.88 / 15, 47.5, 180.0),
    # London, summer solstice, solar noon: 90 - 51.5 + 23.44 = 61.9
    (51.5, 0.0, dt.datetime(2026, 6, 21, 12, 2), 0.0, 61.9, 180.0),
])
def test_sun_position(lat, lon, when, off, alt, az):
    a, z = sun_position(lat, lon, when, off)
    assert a == pytest.approx(alt, abs=0.6)
    if az is not None:
        assert z == pytest.approx(az, abs=4)


def test_morning_sun_is_in_the_east_and_north_turns_it():
    a, z = sun_position(19.07, 72.88, dt.datetime(2026, 12, 21, 9, 0), 5.5)
    assert 0 < a < 45 and 100 < z < 160
    s = toward_sun(a, z, 0)
    assert s[0] > 0 and s[1] < 0  # east and south of the house, on a plan with north up
    s90 = toward_sun(a, z, 90)  # north to the right of the sheet: the sun's bearing turns with it
    assert math.degrees(math.atan2(s90[0], s90[1])) % 360 == pytest.approx((z + 90) % 360, abs=0.01)


def test_sun_study_on_a_house(studio):
    import ezdxf

    from floorplan import server

    server.new_plan("Sun house")
    server.add_room("Living", "living", 0, 0, 8000, 6000)
    server.add_door("Living", "outside", side="S")
    server.add_window("Living", "S", width=2400, position=0.25)
    server.add_window("Living", "N", width=2400)
    server.set_roof(kind="gable", pitch_deg=30)
    out = _j(server.sun_study(latitude=19.07, longitude=72.88, date="2026-12-21",
                              times=["09:00", "12:00", "15:00", "21:00"], utc_offset_hours=5.5))
    h = {r["time"]: r for r in out["hours"]}
    assert h["12:00"]["altitude_deg"] > h["09:00"]["altitude_deg"] > 0
    assert h["12:00"]["shadow_area_m2"] < h["09:00"]["shadow_area_m2"]
    assert h["12:00"]["shadow_area_m2"] > 0  # in December the noon sun is in the south: a shadow to the north
    assert h["21:00"]["shadow_area_m2"] is None and "down" in h["21:00"]["note"]
    assert "UTC+5.5" in out["clock"]
    doc = ezdxf.readfile(out["file"])
    layers = {L.dxf.name for L in doc.layers}
    assert {"A-SUN-SHAD-0900", "A-SUN-SHAD-1200", "A-SUN-SHAD-1500", "A-SUN-BLDG"} <= layers
    noon = [e for e in doc.modelspace().query("HATCH") if e.dxf.layer == "A-SUN-SHAD-1200"]
    from shapely.geometry import Polygon
    from shapely.ops import unary_union

    shade = unary_union([Polygon([v[:2] for v in p.vertices]) for e in noon for p in e.paths[:1]])
    assert shade.centroid.y > 6000 and shade.bounds[3] > 8000  # it falls to the north of the house
    assert out["preview"].endswith(".png")
    with pytest.raises(Exception, match="HH:MM"):
        server.sun_study(latitude=19, longitude=72, date="2026-12-21", times=["9am"])
    with pytest.raises(Exception, match="YYYY-MM-DD"):
        server.sun_study(latitude=19, longitude=72, date="21/12/2026", times=["09:00"])


def test_the_plan_remembers_its_site_for_the_3d_sun(studio):
    """A sun study stores the site on the plan; the 3D viewer gets it (its sun then follows date and time) and the
    pitched roof, which wears the roofs finish (clay tiles by default)."""
    from floorplan import server
    from floorplan.model import Plan
    from floorplan.viewer import model_json

    server.new_plan("Site house")
    server.add_room("Living", "living", 0, 0, 8000, 6000)
    server.add_door("Living", "outside", side="S")
    server.set_roof(kind="hip", pitch_deg=25)
    assert model_json(server.S.plan, server.S.rules)["site"] is None  # no site yet: a fixed sun
    server.sun_study(latitude=19.07, longitude=72.88, date="2026-12-21", times=["12:00"], utc_offset_hours=5.5)
    site = server.S.plan.location
    assert site == {"latitude": 19.07, "longitude": 72.88, "north_deg": 0.0, "utc_offset": 5.5}
    assert Plan.from_dict(json.loads(json.dumps(server.S.plan.to_dict()))).location == site  # saved and read back
    m = model_json(server.S.plan, server.S.rules)
    assert m["site"] == site and m["roof"] is True
    roof = next(p for p in m["parts"] if p["kind"] == "roof")
    assert roof.get("material") == "clay_roof_tiles" or "clay_roof_tiles" in json.dumps(m["materials"])
