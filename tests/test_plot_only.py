"""A plan with only a plot (no rooms yet): the site plan draws, and 3D says plainly that it needs rooms."""

import ezdxf
import pytest

from floorplan.session import PlanSession


def _plot_only(**kw):
    s = PlanSession()
    s.new_plan("plot only", 12192, 15240)
    return s


def test_plot_only_plan_draws_plot_road_north_and_sizes():
    s = _plot_only()
    out = s.export()
    assert out["exported"] is True and not out.get("forced_with_errors")
    doc = ezdxf.readfile(out["file"])
    kinds = [e.dxftype() for e in doc.modelspace()]
    assert kinds.count("DIMENSION") == 2  # the plot's two sizes
    texts = " ".join(getattr(e, "text", "") or "" for e in doc.modelspace() if e.dxftype() == "MTEXT")
    assert "ROAD" in texts and "SITE PLAN" in texts and "N" in texts.split()


@pytest.mark.parametrize("call", ["preview_3d", "export_3d", "open_3d"])
def test_plot_only_3d_says_it_needs_rooms(call):
    with pytest.raises(ValueError, match="needs at least one room"):
        getattr(_plot_only(), call)()


def test_plot_only_sun_study_says_it_needs_rooms():
    with pytest.raises(ValueError, match="needs at least one room"):
        _plot_only().sun_study(19.07, 72.88, "2026-12-21", ["09:00"])


def test_no_plot_and_no_rooms_is_still_an_error():
    s = PlanSession()
    s.new_plan("nothing")
    assert s.check()["error_count"] == 1
