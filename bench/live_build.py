"""How the app feels while Claude builds: a scripted Claude adds the showcase villa to a project piece by piece, the
real Studio runs in Edge or Chrome, and the page is watched from the outside. Prints and saves one line of numbers.

    uv run --with playwright python bench/live_build.py [--src <another checkout>] [--view 3d] [--out file.json]

  blank_s         seconds the middle showed nothing (a page or picture still loading)
  page_reloads    times the middle threw its page away and loaded again
  worst_api_ms    slowest answer to a small request meanwhile (the app's buttons wait this long)
  frozen_ms       longest time the window could not draw a frame, and the total of all stalls over 50 ms
  settled_s       after Claude's last step, how long until the finished plan was on screen
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VILLA = ROOT / "examples" / "showcase" / "out" / "villa.json"
STEP_S = 0.8  # Claude's own pace with simple tools
with socket.socket() as _s:  # a free one: never a server an earlier, interrupted run left behind
    _s.bind(("127.0.0.1", 0))
    PORT = _s.getsockname()[1]


def stages() -> list[tuple[str, dict, dict]]:
    """(tool, its input, the plan after it): rooms first, then openings, stair, furniture, elements, as Claude works."""
    full = json.loads(VILLA.read_text(encoding="utf-8"))
    plan = {**full, "rooms": [], "doors": [], "windows": [], "stairs": [], "furniture": [], "elements": [], "sections": [], "roof": None}
    out = []

    def add(key: str, tool: str, n: int, label) -> None:
        for i in range(0, len(full[key]), n):
            plan[key] = plan[key] + full[key][i:i + n]
            out.append((tool, label(full[key][i]), json.loads(json.dumps(plan))))

    add("rooms", "add_room", 2, lambda r: {"name": r["name"], "type": r["type"]})
    add("doors", "add_door", 4, lambda d: {"room_a": d.get("room_a") or d.get("a"), "room_b": d.get("room_b") or d.get("b")})
    add("stairs", "add_stair", 1, lambda s: {"room": s["room"]})
    add("windows", "add_window", 7, lambda w: {"room": w["room"], "side": w["side"]})
    out.append(("validate", {}, json.loads(json.dumps(plan))))  # these look without changing the plan
    out.append(("get_plan", {}, json.loads(json.dumps(plan))))
    add("furniture", "add_furniture", 7, lambda f: {"room": f["room"], "kind": f["kind"]})
    add("elements", "add_element", 11, lambda e: {"kind": e["kind"]})
    plan["roof"], plan["sections"] = full["roof"], full["sections"]
    out.append(("set_roof", {"kind": "hip"}, json.loads(json.dumps(plan))))
    return out


def fake_claude() -> None:
    """Stands in for the `claude` program: the same stream of events, and the plan file saved at each step."""
    sys.stdin.read()
    say = lambda **e: print(json.dumps(e), flush=True)  # noqa: E731
    say(type="system", subtype="init", session_id="bench", mcp_servers=[])
    last = None
    for i, (tool, args, plan) in enumerate(stages()):
        say(type="stream_event", event={"type": "message_start", "message": {"id": f"m{i}"}})
        for word in f"Step {i + 1}: now the next part of the house. ".split(" "):
            say(type="stream_event", event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": word + " "}})
            time.sleep(0.02)
        say(type="assistant", message={"id": f"m{i}", "content": [{"type": "tool_use", "id": f"t{i}", "name": f"mcp__floorplan-cad__{tool}", "input": args}]})
        time.sleep(STEP_S)
        text = json.dumps(plan)
        if text != last:
            Path("villa-solstice.json").write_text(text, encoding="utf-8")
            last = text
        say(type="user", message={"content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": "ok"}]})
    say(type="assistant", message={"id": "end", "content": [{"type": "text", "text": "The house is ready."}]})
    say(type="result", subtype="success", session_id="bench")


def serve() -> None:
    from floorplan import assistant
    from floorplan import projects
    from floorplan import studio

    assistant.claude_command = lambda: [sys.executable, str(Path(__file__).resolve()), "--fake-claude"]
    assistant.auth_status = lambda refresh=False: {"loggedIn": True}
    assistant.find_claude = lambda: Path(sys.executable)
    p = projects.create("Villa Solstice")
    (projects.folder(p["id"]) / "villa-solstice.json").write_text(json.dumps(stages()[0][2]), encoding="utf-8")
    from floorplan.paths import save_settings

    save_settings(last_project=p["id"])
    studio.serve_forever(open_browser=False)


WATCH = """() => { if (window.top !== window) return;
  const w = window.__w = {blank: 0, frames: 0, worst: 0, stalls: 0, api: 0, reloads: 0, on: false, picture: ''};
  let last = performance.now();
  const showing = () => {  // is a drawing or a 3D view on screen in the middle?
    const f = document.getElementById('fileview'), d = f && f.contentDocument; if (!d) return false;
    for (const i of d.querySelectorAll('.view img, .pane img')) if (i.offsetParent && i.complete && i.naturalWidth) return true;
    for (const i of d.querySelectorAll('.view iframe')) { if (!i.offsetParent) continue;
      const c = i.contentDocument && i.contentDocument.querySelector('canvas'); if (c && i.contentDocument.readyState === 'complete') return true; }
    return false; };
  const tick = t => { const gap = t - last; last = t;
    if (w.on) { w.frames++; w.worst = Math.max(w.worst, gap); if (gap > 50) w.stalls += gap; if (!showing()) w.blank += gap; }
    requestAnimationFrame(tick); };
  requestAnimationFrame(tick);
  setInterval(async () => { if (!w.on) return; const a = performance.now(); try { await fetch('/api/look'); } catch {} w.api = Math.max(w.api, performance.now() - a); }, 400);
  addEventListener('DOMContentLoaded', () => document.getElementById('fileview')?.addEventListener('load', () => { if (w.on) w.reloads++; }));
}"""


# is the plan's newest save what the view shows? null in versions that don't say
NEWEST = """() => { const w = document.getElementById('fileview').contentWindow;
  try { return w.eval("shown[mode] === want() && plan.save") === w.parent.eval("(f => f.modified + f.size)(F.groups[0].files.find(f => f.path === current))"); } catch { return null; } }"""


def drive(view: str) -> dict:
    from playwright.sync_api import sync_playwright

    draws: list[str] = []
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge" if sys.platform == "win32" else "chrome", headless=False, args=[
            "--window-position=-2800,0", "--window-size=1500,950", "--disable-features=CalculateNativeWinOcclusion",
            "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding"])
        page = b.new_context(no_viewport=True).new_page()
        page.add_init_script(f"({WATCH})()")
        page.on("request", lambda r: draws.append(r.url) if "/api/file/picture" in r.url or "/viewer?" in r.url else None)
        page.goto(f"http://127.0.0.1:{PORT}/")
        frame = page.frame_locator("#fileview")
        frame.locator(".view").first.wait_for(timeout=30000)
        tab = frame.locator('[data-mode="3d"]')
        if view == "3d" and tab.count():
            tab.click()
        page.wait_for_timeout(5000)
        draws.clear()
        page.evaluate("window.__w.on = true")
        t0 = time.time()
        page.fill("#chatin", "Draw the villa")
        page.press("#chatin", "Enter")
        page.wait_for_function("C.running", timeout=10000)
        shot = os.environ.get("BENCH_SHOT")
        if shot:
            page.wait_for_function("C.items.filter(i => i.kind === 'tool').length > 12", timeout=60000)
            page.screenshot(path=shot.replace(".png", "-mid.png"))
        page.wait_for_function("!C.running", timeout=120000)
        t1 = time.time()
        # settled: no drawing asked for or loading for 1.5 s, and something on screen
        quiet, end = time.time(), time.time()
        seen, pending = len(draws), {"n": 0}
        page.on("requestfinished", lambda r: pending.update(n=pending["n"] + 1) if "/api/file/picture" in r.url or "/viewer?" in r.url else None)
        before = -1.0
        while time.time() - quiet < 1.5 and time.time() - t1 < 25:
            page.wait_for_timeout(50)
            now = page.evaluate("window.__w.blank")
            if len(draws) != seen or pending["n"] or now != before or page.evaluate(NEWEST) is False:
                seen, pending["n"], before, quiet, end = len(draws), 0, now, time.time(), time.time()
        w = page.evaluate("window.__w")
        if shot:
            page.screenshot(path=shot)
        newest = page.evaluate(NEWEST)
        b.close()
    return {"view": view, "build_s": round(t1 - t0, 1), "blank_s": round(w["blank"] / 1000, 1), "page_reloads": w["reloads"],
            "drawings_2d": sum("picture" in d for d in draws), "models_3d": sum("/viewer" in d for d in draws),
            "worst_api_ms": round(w["api"]), "frozen_ms": round(w["worst"]), "stalls_ms": round(w["stalls"]), "settled_s": round(end - t1, 1), "shows_newest": newest}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=str(ROOT))
    ap.add_argument("--view", default="2d", choices=["2d", "3d"])
    ap.add_argument("--out")
    a = ap.parse_args()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        env = {**os.environ, "FLOORPLAN_WORKDIR": str(Path(d, "plans")), "FLOORPLAN_STUDIO": str(Path(d, "studio")), "PYTHONPATH": a.src,
               "FLOORPLAN_PORT": str(PORT), "PYTHONUTF8": "1"}
        Path(d, "plans").mkdir()
        srv = subprocess.Popen([os.environ.get("BENCH_PYTHON", sys.executable), str(Path(__file__).resolve()), "--serve"], env=env, cwd=a.src,
                               stdout=subprocess.DEVNULL, stderr=open(Path(tempfile.gettempdir(), "live_build.log"), "w"))
        try:
            import urllib.request

            for _ in range(100):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{PORT}/", timeout=2).read()
                    break
                except OSError:
                    time.sleep(0.2)
            r = drive(a.view)
        finally:
            srv.kill()
    print(json.dumps(r))
    if a.out:
        Path(a.out).write_text(json.dumps(r, indent=1), encoding="utf-8")


if __name__ == "__main__":
    if "--fake-claude" in sys.argv:
        fake_claude()
    elif "--serve" in sys.argv:
        serve()
    else:
        main()
