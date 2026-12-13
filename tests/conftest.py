"""Every test run gets its own empty Studio folder, so the user's (or a developer's) own rules and
materials never change what the tests see."""

import os
import tempfile

os.environ["FLOORPLAN_STUDIO"] = tempfile.mkdtemp(prefix="floorplan-studio-test-")
os.environ.setdefault("FLOORPLAN_NO_BROWSER", "1")

import pytest  # noqa: E402


@pytest.fixture()
def studio(tmp_path, monkeypatch):
    """A fresh, empty Studio folder for one test."""
    monkeypatch.setenv("FLOORPLAN_STUDIO", str(tmp_path / "Studio"))
    return tmp_path / "Studio"
