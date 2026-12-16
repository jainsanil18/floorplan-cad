"""Smoke test of a built program's Studio: start `<exe> studio`, ask for a plan's drawing as SVG and its live 3D page.

The Studio's pages draw plans as SVG (matplotlib's SVG backend). A frozen build that leaves a module out still runs
every command-line export, so only asking the Studio shows it. Run by scripts/build_windows.ps1 after a build:

    FLOORPLAN_EXE=dist-win/FloorplanCAD/floorplan-cad.exe python scripts/smoke_studio.py
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(url: str, timeout: float = 120) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def main() -> int:
    exe = os.environ.get("FLOORPLAN_EXE")
    if not exe:
        print("set FLOORPLAN_EXE to the program to test")
        return 2
    work = Path(tempfile.mkdtemp(prefix="fp-smoke-studio-"))
    plans, studio = work / "plans", work / "studio"
    plans.mkdir()
    shutil.copyfile(ROOT / "examples" / "two-bed-flat.json", plans / "two-bed-flat.json")
    port = free_port()
    env = {**os.environ, "FLOORPLAN_WORKDIR": str(plans), "FLOORPLAN_STUDIO": str(studio),
           "FLOORPLAN_PORT": str(port), "PYTHONUTF8": "1"}
    log = open(work / "studio.log", "w", encoding="utf-8")
    proc = subprocess.Popen([exe, "studio", "--no-browser"], env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    ok = True
    try:
        for _ in range(120):  # the program unpacks and imports first: up to a minute on a cold start
            try:
                if get(base + "/", timeout=2)[0] == 200:
                    break
            except OSError:
                pass
            if proc.poll() is not None:
                break
            time.sleep(0.5)
        else:
            print("[smoke-studio] the Studio never answered")
            ok = False
        if ok:
            for what, url, want in [
                ("plan drawing as SVG", "/api/file/picture?path=two-bed-flat.json&fmt=svg", "<svg"),
                ("plan picture as PNG", "/api/file/picture?path=two-bed-flat.json", None),
                ("live 3D page", "/viewer?plan=two-bed-flat.json", "three"),
            ]:
                try:
                    status, body = get(base + url)
                except OSError as e:  # a request that crashes the handler closes the connection unanswered
                    status, body = f"none ({type(e).__name__})", ""
                good = status == 200 and (want is None or want in body[:200000])
                print(f"[smoke-studio] {'ok ' if good else 'BAD'} {what}: HTTP {status}, {len(body)} chars")
                ok &= good
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
    if not ok:
        print((work / "studio.log").read_text(encoding="utf-8", errors="replace")[-3000:])
    shutil.rmtree(work, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
