"""Write THIRD-PARTY-NOTICES.txt: the license of every library the Windows and Mac apps bundle.

    uv run --group build python scripts/make_notices.py

Run it in the environment the app is built from, after changing dependencies. It walks the
dependencies of floorplan-cad (plus pywebview, which the apps add) and copies each one's license
files from its installed metadata. A package that ships no license file gets the one saved in
packaging/licenses/<name>.txt (taken from the project's repository). three.js is bundled as a file, not a
package, and Python itself comes with the app, so both are added by hand.
"""
from __future__ import annotations

import re
import sys
from importlib import metadata
from pathlib import Path

from packaging.markers import default_environment
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parent.parent
SAVED = ROOT / "packaging" / "licenses"
OUT = ROOT / "THIRD-PARTY-NOTICES.txt"
TOP = ["floorplan-cad", "pywebview", "pyinstaller",  # pyinstaller: its bootloader runs the app
       "pluggy"]  # not a dependency, but PyInstaller picks it up and the Windows app ships it
SKIP = {"floorplan-cad", "pip", "setuptools", "wheel", "pytest", "iniconfig", "pyinstaller-hooks-contrib",
        "altgraph", "pefile", "macholib", "pywin32-ctypes"}  # build-time only: used to make the app, not shipped in it
LICENSE_FILE = re.compile(r"(?i)(^|/)(licen[cs]e|copying|notice|authors)[^/]*$")


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def closure() -> list[metadata.Distribution]:
    env = default_environment()
    seen: dict[str, metadata.Distribution] = {}
    done: set[tuple[str, str]] = set()  # (package, extra): an extra such as pyjwt[crypto] brings more packages
    todo = [(n, "") for n in TOP]
    while todo:
        name, extra = todo.pop()
        name = norm(name)
        if (name, extra) in done:
            continue
        done.add((name, extra))
        try:
            dist = seen.get(name) or metadata.distribution(name)
        except metadata.PackageNotFoundError:
            print(f"[notices] not installed, skipped: {name}", file=sys.stderr)
            continue
        seen[name] = dist
        for raw in dist.requires or []:
            req = Requirement(raw)
            if req.marker and not req.marker.evaluate({**env, "extra": extra}):
                continue
            if not extra or (req.marker and "extra" in str(req.marker)):  # under an extra: only what it adds
                todo.append((req.name, ""))
                todo += [(req.name, e) for e in req.extras]
    return sorted((d for n, d in seen.items() if n not in SKIP), key=lambda d: norm(d.metadata["Name"]))


def license_name(dist: metadata.Distribution) -> str:
    m = dist.metadata
    if m.get("License-Expression"):
        return m["License-Expression"]
    classifiers = [c.split(" :: ")[-1] for c in m.get_all("Classifier") or [] if c.startswith("License ::")]
    if classifiers:
        return ", ".join(classifiers)
    lic = (m.get("License") or "").strip()
    return lic.splitlines()[0][:80] if lic else "see license text"


def texts(dist: metadata.Distribution) -> list[tuple[str, str]]:
    out = []
    for f in dist.files or []:
        if LICENSE_FILE.search(str(f).replace("\\", "/")):
            p = Path(dist.locate_file(f))
            if p.is_file():
                out.append((p.name, p.read_text(encoding="utf-8", errors="replace").strip()))
    saved = SAVED / f"{dist.metadata['Name']}.txt"
    if not out and saved.is_file():
        out.append((f"{saved.name} (from the project's repository)", saved.read_text(encoding="utf-8").strip()))
    if not out and dist.metadata.get("License") and len(dist.metadata["License"]) > 200:
        out.append(("License", dist.metadata["License"].strip()))
    return out


def main() -> None:
    dists = closure()
    rule = "=" * 78
    parts = [
        "Third-party software in Floorplan CAD",
        "",
        "Floorplan CAD is licensed under the Apache License 2.0 (see LICENSE). The Windows and Mac apps",
        "also include the libraries below, each under its own license, reproduced here.",
        "",
        "LGPL libraries (ifcopenshell, with the Open CASCADE geometry kernel it bundles, and GEOS, which",
        "shapely bundles) are shipped as separate files in the app's _internal folder, so you can replace",
        "them with your own build of the same version. Their source is available from the project pages listed.",
        "",
        "The Windows installer also installs Microsoft's Visual C++ runtime, under Microsoft's",
        "redistributable license.",
        "",
        "Summary:",
        f"  Python {sys.version.split()[0]}  PSF-2.0  https://www.python.org",
        "  three.js  MIT  https://threejs.org",
    ]
    for d in dists:
        m = d.metadata
        url = m.get("Home-page") or next((u.split(", ", 1)[-1] for u in m.get_all("Project-URL") or []), "")
        parts.append(f"  {m['Name']} {d.version}  {license_name(d)}  {url}".rstrip())
    three = (ROOT / "floorplan" / "viewer" / "THREE-LICENSE.txt").read_text(encoding="utf-8").strip()
    py = Path(sys.base_prefix) / "LICENSE.txt"
    parts += ["", rule, f"Python {sys.version.split()[0]}", rule, "", py.read_text(encoding="utf-8").strip()]
    parts += ["", rule, "three.js", rule, "", three]
    missing = []
    for d in dists:
        m = d.metadata
        parts += ["", rule, f"{m['Name']} {d.version} ({license_name(d)})", rule]
        body = texts(d)
        if not body:
            missing.append(m["Name"])
            parts += ["", f"License: {license_name(d)}. No license file is included in the package; see its project page."]
        for fname, text in body:
            parts += ["", f"--- {fname}", "", text]
    OUT.write_text("\n".join(parts) + "\n", encoding="utf-8", newline="\n")
    print(f"[notices] {len(dists) + 2} components -> {OUT.name}")
    if missing:
        print(f"[notices] no license file found for: {', '.join(missing)}", file=sys.stderr)


if __name__ == "__main__":
    main()
