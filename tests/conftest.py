"""Every test run (every pytest-xdist worker too) gets its own empty Studio folder and plans folder, and starts
the app on a free port. So the user's (or a developer's) own rules, materials and plans never change what the
tests see, a running copy of the app is never reached, and parallel workers never write to the same folder."""

import atexit
import os
import shutil
import tempfile

os.environ["FLOORPLAN_STUDIO"] = tempfile.mkdtemp(prefix="floorplan-studio-test-")
os.environ["FLOORPLAN_WORKDIR"] = tempfile.mkdtemp(prefix="floorplan-plans-test-")  # not ./output, shared by workers
for _d in (os.environ["FLOORPLAN_STUDIO"], os.environ["FLOORPLAN_WORKDIR"]):
    atexit.register(shutil.rmtree, _d, ignore_errors=True)
os.environ["FLOORPLAN_PORT"] = "0"  # not 8723, where the installed app (or another worker) may be listening
os.environ.setdefault("FLOORPLAN_NO_BROWSER", "1")

import pytest  # noqa: E402


@pytest.fixture()
def studio(tmp_path, monkeypatch):
    """A fresh, empty Studio folder for one test."""
    monkeypatch.setenv("FLOORPLAN_STUDIO", str(tmp_path / "Studio"))
    return tmp_path / "Studio"


@pytest.fixture(autouse=True)
def _no_app_left_running():
    """A test that fails before stopping the app it started must not hand that app to the next test."""
    yield
    from floorplan.studio import _running

    if "httpd" in _running:
        _running["httpd"].shutdown()
        _running["httpd"].server_close()
    _running.clear()
