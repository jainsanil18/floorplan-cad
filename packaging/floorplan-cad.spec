# PyInstaller spec: one self-contained program, FloorplanCAD.exe on Windows (FloorplanCAD on macOS).
#   uv run --group build pyinstaller packaging/floorplan-cad.spec --noconfirm
# Build on the platform you are building for: PyInstaller does not cross-compile.
# FLOORPLAN_MAC_APP=1 builds FloorplanCAD.app instead: the same program as a Mac app with its own window and Dock icon
# (opened with no arguments it shows the window; Claude still starts it with `mcp`).
# FLOORPLAN_WIN_APP=1 (on Windows) builds both Windows programs from one analysis (half the build time):
# FloorplanCAD.exe (the command-line program, which the Claude extension runs) and the app, a FloorplanCAD folder
# with "Floorplan CAD.exe" (no console, its own Edge WebView2 window). The extension is packed from the first and
# copied into the second afterwards (_internal/extension), with app-mode.txt; windows-installer.nsi installs it.
import os
import sys
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

MAC_APP = sys.platform == "darwin" and os.environ.get("FLOORPLAN_MAC_APP") == "1"
WIN_APP = sys.platform == "win32" and os.environ.get("FLOORPLAN_WIN_APP") == "1"
APP = MAC_APP or WIN_APP
datas, binaries, hidden = [], [], []
# Left out of the packages collected whole:
# * ezdxf's Qt programs (its DXF browsers and viewers): Qt is excluded below, so they could never run, and importing
#   each one to look for submodules (and failing) cost half a minute of every build;
# * the libraries' own test suites (shapely ships all of its tests): they import pytest, which pulled pytest's
#   internals and pygments into the program.
_QT_ONLY = ("ezdxf.addons.browser", "ezdxf.addons.acisbrowser", "ezdxf.addons.xqt", "ezdxf.addons.drawing.pyqt",
            "ezdxf.addons.drawing.qtviewer", "ezdxf.addons.hpgl2.viewer")


def _wanted(name):
    parts = name.split(".")
    return not name.startswith(_QT_ONLY) and not any(
        p in ("tests", "test", "testing", "conftest") or p.startswith("test_") for p in parts)


for pkg in ("ifcopenshell", "ezdxf", "trimesh", "shapely", "mapbox_earcut"):
    d, b, h = collect_all(pkg, filter_submodules=_wanted)
    datas += d
    binaries += b
    hidden += h
# the MCP SDK, minus its own command-line tool (needs typer, which this program does not use)
hidden += collect_submodules("mcp", filter=lambda name: not name.startswith("mcp.cli"))
datas += collect_data_files("mcp")
hidden += collect_submodules("floorplan") + collect_submodules("pydantic") + ["matplotlib.backends.backend_agg", "matplotlib.backends.backend_svg"]  # PNG pictures; SVG drawings on the app's pages
# Windows build under Wine: ship Microsoft's C++ runtime DLLs (see packaging/wine/Dockerfile)
import glob, os
if sys.platform == "win32" and os.environ.get("FLOORPLAN_VCREDIST"):
    binaries += [(f, ".") for f in glob.glob(os.path.join(os.environ["FLOORPLAN_VCREDIST"], "*.dll"))]
datas += [("../floorplan/rules/default.yaml", "floorplan/rules"),
          ("../floorplan/viewer/viewer.html", "floorplan/viewer"),
          ("../floorplan/viewer/three.module.min.js", "floorplan/viewer"),
          ("../floorplan/viewer/THREE-LICENSE.txt", "floorplan/viewer"),
          ("../floorplan/studio/studio.html", "floorplan/studio"),
          ("../floorplan/studio/file.html", "floorplan/studio"),
          ("../floorplan/samples/sample-house.json", "floorplan/samples"),
          ("../LICENSE", "."), ("../NOTICE", "."), ("../THIRD-PARTY-NOTICES.txt", ".")]
if MAC_APP:  # the app carries the Claude extension, so installing it is one button in the app
    import re as _re

    _v = _re.search(r'VERSION = "([^"]+)"', open(os.path.join(SPECPATH, "..", "floorplan", "app.py"), encoding="utf-8").read())[1]
    _ext = os.path.join(SPECPATH, "..", "dist", f"FloorplanCAD-{_v}-darwin.mcpb")
    if not os.path.exists(_ext):
        raise SystemExit(f"build the extension first: {_ext} is missing (pyinstaller without FLOORPLAN_MAC_APP, then pack_mcpb.py)")
    datas += [(_ext, "extension"), ("app-mode.txt", ".")]

a = Analysis(
    ["entry.py"],
    pathex=[".."],
    datas=datas,
    binaries=binaries,
    hiddenimports=hidden,
    excludes=["mcp.cli", "typer", "tkinter", *([] if APP else ["webview"]), "PyQt5", "PyQt6", "PySide2", "PySide6", "IPython", "pytest", "_pytest", "py", "pygments", "notebook", "scipy",
              "matplotlib.backends.backend_qt", "matplotlib.backends.backend_tk"],
    noarchive=False,
)
pyz = PYZ(a.pure)
if MAC_APP:
    import re

    VERSION = re.search(r'VERSION = "([^"]+)"', open(os.path.join(SPECPATH, "..", "floorplan", "app.py"), encoding="utf-8").read())[1]

    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="FloorplanCAD", console=False, upx=False)
    coll = COLLECT(exe, a.binaries, a.datas, name="FloorplanCAD", upx=False)
    app = BUNDLE(
        coll,
        name="FloorplanCAD.app",
        icon="icon.png",  # PyInstaller turns it into .icns (needs Pillow, which the program uses anyway)
        bundle_identifier="dev.floorplancad.app",
        version=VERSION,
        info_plist={
            "CFBundleDisplayName": "Floorplan CAD",
            "CFBundleName": "Floorplan CAD",
            "CFBundleShortVersionString": VERSION,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "12.0",
            "NSHumanReadableCopyright": "Floor plans, CAD drawings and 3D, with Claude",
        },
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name="FloorplanCAD",
        console=True,  # Claude talks to it over stdin/stdout; double-clicked it opens a small menu
        icon="icon.ico" if sys.platform == "win32" else None,
        upx=False,
        version="version_info.txt" if sys.platform == "win32" else None,
    )
    if WIN_APP:  # the app, from the same analysis
        app_exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Floorplan CAD", console=False, icon="icon.ico",
                      upx=False, version="version_info.txt")
        # and the command-line program beside it, sharing its _internal folder: the app builds the Claude extension
        # from these two (claude_ext.prepare) instead of carrying a second, 100 MB copy of everything in a .mcpb
        cli_exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="floorplan-cad", console=True, icon="icon.ico",
                      upx=False, version="version_info.txt")
        coll = COLLECT(app_exe, cli_exe, a.binaries, a.datas, name="FloorplanCAD", upx=False)
