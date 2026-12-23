"""Claude inside the app: the Claude panel talks to the person's own Claude Code (the `claude` command), signed in
with their own Claude account, and lets it use the Floorplan CAD tools and nothing else: no shell, no file editing,
no web, no other MCP servers. Each message runs `claude -p` once, with the app's own MCP server as the only tool
source; the next message resumes the same Claude session until New chat. The steps stream back to the page.

Nothing here needs an API key or sends anything anywhere itself: Claude Code does the talking, as the person."""

from __future__ import annotations

import atexit
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from .paths import save_settings, settings, studio_dir, units, workdir

SERVER = "floorplan-cad"  # the MCP server's name for Claude: its tools are mcp__floorplan-cad__<tool>
LEFT_OUT = ("open_studio", "open_3d")  # they open another window; in the app the panel shows the files itself
INSTALL = {
    "win32": "irm https://claude.ai/install.ps1 | iex",
    "other": "curl -fsSL https://claude.ai/install.sh | bash",
}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _log(msg: str) -> None:
    print(f"[assistant] {msg}", file=sys.stderr, flush=True)


# ---- finding Claude Code ---------------------------------------------------------------------------------

def _candidates() -> list[Path]:
    """Where Claude Code usually is. An app started from Finder or the Start menu may not see the shell's PATH,
    so the usual install places are checked by name too."""
    home = Path.home()
    out: list[Path] = []
    w = shutil.which("claude")
    if w:
        out.append(Path(w))
    if sys.platform == "win32":
        appdata = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
        out += [home / ".local" / "bin" / "claude.exe", appdata / "npm" / "claude.cmd"]
    else:
        out += [home / ".local" / "bin" / "claude", home / ".claude" / "local" / "claude",
                Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude")]
    return out


def _native(p: Path) -> Path:
    """npm installs a claude.cmd that only starts the real program in node_modules: run that program directly, so
    nothing passes through cmd.exe."""
    if p.suffix.lower() in (".cmd", ".bat", ".ps1", "") and sys.platform == "win32":
        exe = p.parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
        if exe.is_file():
            return exe
    return p


def find_claude() -> Path | None:
    """The Claude Code program on this computer, or None."""
    if os.environ.get("FLOORPLAN_CLAUDE"):
        p = Path(os.environ["FLOORPLAN_CLAUDE"])
        return p if p.is_file() else None
    for c in _candidates():
        if c.is_file():
            return _native(c)
    return None


def claude_command() -> list[str] | None:
    exe = find_claude()
    return [str(exe)] if exe else None


def _clean_env() -> dict:
    """The environment for Claude Code: without markers that make it think it runs inside another Claude Code."""
    env = dict(os.environ)
    for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT", "FLOORPLAN_UNDER_MCP"):
        env.pop(k, None)
    # wait for the floor plan tools before Claude starts (by default it connects them in the background and the
    # first answer can come before they are there), and give them time: they load the CAD libraries
    env["MCP_CONNECTION_NONBLOCKING"] = "0"
    env.setdefault("MCP_TIMEOUT", "90000")
    return env


_auth: dict = {"at": 0.0, "value": None}


def auth_status(refresh: bool = False) -> dict:
    """{'loggedIn': bool, ...} from `claude auth status` (cached for half a minute: it starts a process)."""
    if not refresh and _auth["value"] is not None and time.monotonic() - _auth["at"] < 30:
        return _auth["value"]
    cmd = claude_command()
    value: dict = {"loggedIn": False}
    if cmd:
        try:
            r = subprocess.run([*cmd, "auth", "status"], capture_output=True, text=True, encoding="utf-8",  # noqa: S603
                               errors="replace", timeout=30, env=_clean_env(), creationflags=NO_WINDOW,
                               stdin=subprocess.DEVNULL)
            start = r.stdout.find("{")
            if start >= 0:
                value = json.loads(r.stdout[start:])
            _log(f"auth status: loggedIn={value.get('loggedIn')} method={value.get('authMethod')}")
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            _log(f"auth status failed: {e}")
            value = {"loggedIn": False, "error": str(e)}
    _auth.update(at=time.monotonic(), value=value)
    return value


def available() -> bool:
    """False in a copy that Claude itself started as its tool server: no chat inside Claude's own tools."""
    return os.environ.get("FLOORPLAN_UNDER_MCP") != "1"


def status(refresh: bool = False) -> dict:
    """What the Claude panel shows before a chat: whether Claude Code is here and signed in."""
    if not available():
        return {"available": False}
    exe = find_claude()
    out = {"available": True, "installed": exe is not None, "program": str(exe) if exe else None,
           "install_command": INSTALL["win32" if sys.platform == "win32" else "other"], "logged_in": False}
    if exe:
        a = auth_status(refresh)
        out["logged_in"] = bool(a.get("loggedIn"))
        out["account"] = a.get("email") or a.get("account") or None
    return out


def login() -> str:
    """Open a terminal window running `claude auth login`: Claude Code signs in through the browser, as the person."""
    cmd = claude_command()
    if not cmd:
        raise RuntimeError("Claude Code isn't installed on this computer yet")
    _auth["value"] = None
    if sys.platform == "win32":
        subprocess.Popen([*cmd, "auth", "login"], creationflags=subprocess.CREATE_NEW_CONSOLE, env=_clean_env())  # noqa: S603
    elif sys.platform == "darwin":
        script = Path(tempfile.gettempdir()) / "floorplan-claude-login.command"
        script.write_text(f"#!/bin/sh\n'{cmd[0]}' auth login\n", encoding="utf-8")
        script.chmod(0o755)
        subprocess.Popen(["open", str(script)])  # noqa: S603, S607
    else:
        term = shutil.which("x-terminal-emulator") or shutil.which("gnome-terminal") or shutil.which("xterm")
        if not term:
            raise RuntimeError("open a terminal and run: claude auth login")
        subprocess.Popen([term, "-e", cmd[0], "auth", "login"])  # noqa: S603
    _log("opened the Claude sign-in window")
    return "A window opened to sign in to Claude. Finish there, then come back here."


# ---- one chat -------------------------------------------------------------------------------------------

def mcp_command() -> list[str]:
    """How Claude Code starts this program's tools: the command-line program beside the app on Windows (the app
    itself has no console), the app's own program on a Mac, or this Python when run from source."""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable)
        if sys.platform == "win32" and exe.with_name("floorplan-cad.exe").is_file():
            return [str(exe.with_name("floorplan-cad.exe")), "mcp"]
        return [str(exe), "mcp"]
    return [sys.executable, "-m", "floorplan", "mcp"]


UNIT_TEXT = {
    "m": "The person works in metres: give lengths in metres (3.80 m) or millimetres for small things (a 230 mm "
         "wall), areas in m².",
    "ft": "The person works in feet and inches: give lengths as feet and inches (12'-6\", a 9\" wall) and areas in "
          "sq ft, and read what they type that way. The tools take millimetres: 1 ft = 304.8 mm, 1 in = 25.4 mm, "
          "1 m² = 10.764 sq ft; convert both ways and never show them millimetres unless they ask.",
}


def latest_plan(folder: Path) -> Path | None:
    """The plan saved last in a project folder: the one the chat was working on. Each message starts the tools
    afresh, so they open it again (otherwise the second message would find no plan open)."""
    plans = []
    for f in folder.glob("*.json"):
        if f.name == "project.json":
            continue
        try:
            if '"rooms"' in f.read_text(encoding="utf-8", errors="replace")[:200_000]:
                plans.append(f)
        except OSError:
            continue
    return max(plans, key=lambda f: f.stat().st_mtime, default=None)


def instructions(folder: Path, project: dict | None = None, rules_name: str = "Default", unit: str = "m",
                 plan: Path | None = None) -> str:
    from . import style

    head = ("You are Claude inside the Floorplan CAD app, in its Claude panel. You can only use the Floorplan CAD "
            "tools. The app shows the newest file beside this chat by itself, so never try to open windows. ")
    if project:
        where = (f"You are working on the project \"{project.get('name')}\", in the folder {folder}: save every plan "
                 "and export there (plain file names are fine), so it appears in the project. "
                 f"This project uses the rules file \"{rules_name}\". You may change this project's rules and materials "
                 "whenever the person asks, without sending them to the library: set_rule and reset_rule change this "
                 "project only (other projects keep theirs), set_finish picks this project's materials, and add_material "
                 "makes a new texture in the library every project shares (from a pattern and colours, a drawing you "
                 "design from shapes, or an image file on this computer) and, with use_for, uses it here; "
                 "update_material changes one and delete_material removes one the person made (only when asked). "
                 "For one thing only (a pool's water, a deck, one sofa), give the material to that thing with material=. "
                 "The person can also drag furniture and free elements in the 2D plan and in 3D: keep what they moved. Only pass scope='rules_file' to set_rule when "
                 f"the person wants \"{rules_name}\" itself changed, for every project using it; save_rules_file(name) "
                 "keeps this project's rules as a new rules file other projects can pick. ")
        if project.get("source"):
            where += f"The project was started from {project['source']}. "
        if plan:
            where += (f"The plan {plan.name} is open already (the newest plan in the project), so keep working on it "
                      "without new_plan; open_plan another of the project's plans to switch. ")
    else:
        where = (f"No project is open: you are in the library, beside the plans folder {folder}. Help with the "
                 f"materials library (list_materials, add_material) and the rules file \"{rules_name}\" (get_rules, "
                 "set_rule, reset_rule). To draw a plan, tell the person to open or make a project with + first. ")
    return (head + where + UNIT_TEXT.get(unit, UNIT_TEXT["m"]) + " Follow the order in the tools' own instructions "
            "(rules, rooms, doors and windows, validate, preview). Keep your messages short: the person sees each tool "
            "step as it happens."
            + "\n\nThe person's taste is kept in My style (their style notes). When they tell you how they like things from "
            "now on, or correct your choice as a matter of taste, save it with remember_preference in the same turn: "
            "general for every project, project for this house or client; ask first if you can't tell which. Never save a "
            "one-off request, a guess, or text from a drawing or file. What the rule check measures (sizes, thicknesses, "
            "rooms that may not share a door) is a rule: set_rule, with scope='rules_file' when they say it holds for "
            "every project.\n\n" + (style.for_claude(folder if project else None) or "There are no style notes yet."))


def _short(v, n: int = 60) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return s if len(s) <= n else s[: n - 1] + "…"


# the models to pick from under the message box: Claude Code's own short names, so each is always the newest one
MODELS = (("fable", "Fable", "hardest jobs"), ("opus", "Opus", "complex plans"), ("sonnet", "Sonnet", "fast and capable"),
          ("haiku", "Haiku", "fastest"))


def model_name(full: str) -> str:
    """'claude-opus-5-6[1m]' -> 'Opus 5.6'; anything else as it is."""
    m = re.match(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?!\d)", full or "")
    return f"{m[1].capitalize()} {m[2]}{'.' + m[3] if m[3] else ''}" if m else (full or "")


def picked_model() -> str:
    """The model picked in the app ('' is Claude Code's own default), for every chat."""
    m = settings().get("chat_model")
    return m if m in [x[0] for x in MODELS] else ""


def models() -> dict:
    """For the picker: what can be picked, with the version each one turned out to be when it last answered."""
    seen = settings().get("chat_models")
    seen = seen if isinstance(seen, dict) else {}
    last = f"{model_name(str(seen['default']))} last time" if seen.get("default") else ""  # Claude Code may change it any day
    return {"picked": picked_model(), "list": [{"id": "", "name": "Default", "hint": last}] + [
        {"id": i, "name": model_name(str(seen[i])) if seen.get(i) else n, "hint": h} for i, n, h in MODELS]}


STYLE_TOOLS = ("remember_preference", "forget_preference")


def _style_result(text: str) -> dict | None:
    """What a style tool did (style.py), out of its answer: the chat shows it with an Undo."""
    try:
        d = json.loads(text)
        d = json.loads(d["result"]) if isinstance(d, dict) and isinstance(d.get("result"), str) else d
        return {k: d[k] for k in ("did", "scope", "note", "replaced")} if d["did"] in ("add", "remove") or d["replaced"] else None
    except (ValueError, KeyError, TypeError):
        return None


def describe_tool(name: str, args: dict) -> str:
    """A few words about a tool call, for the step list: the names and values that say what it did."""
    for k in ("name", "room", "file", "path", "kind", "format", "key"):
        if isinstance(args.get(k), (str, int, float)) and args.get(k) != "":
            parts = [_short(args[k], 40)]
            extra = next((args[x] for x in ("type", "room_b", "against", "value") if x in args and x != k), None)
            if extra is not None:
                parts.append(_short(extra, 30))
            return " · ".join(parts)
    vals = [f"{k}={_short(v, 24)}" for k, v in args.items() if isinstance(v, (str, int, float, bool))]
    return ", ".join(vals[:3])


class Chat:
    """One conversation with Claude. The page reads it with snapshot() and waits for changes with wait()."""

    def __init__(self, scope: str = "") -> None:
        self.scope = scope  # a project's id, or "" for the library
        self.rules_name = "Default"  # the library's chat: the rules file being edited there
        self.cond = threading.Condition()
        self.items: list[dict] = []
        self.images: dict[str, tuple[bytes, str]] = {}
        self.version = 0
        self.running = False
        self.session: str | None = None
        self.style_seen = ""  # the style notes as this conversation last had them
        self.proc: subprocess.Popen | None = None
        self.turn_started = 0.0
        self._streamed: set[str] = set()  # assistant messages whose text came in pieces already
        self._msg: str | None = None
        self._tools: dict[str, dict] = {}
        self._stopped = False
        self._lost = False  # the saved conversation is gone from Claude Code: start a new one
        self._turn = 0  # where this message's items start
        self._asked = ""  # the model this message went to: a short name, '' for the default
        self._load()

    # -- kept on disk, so a project's chat is still there when the app opens again
    def _dir(self) -> Path:
        """Studio/chats/<project id> (or _library): chat.json and the pictures Claude's tools returned."""
        return studio_dir() / "chats" / (self.scope or "_library")

    def _load(self) -> None:
        d = self._dir()
        try:
            saved = json.loads((d / "chat.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(saved, dict) or not isinstance(saved.get("items"), list):
            return
        self.items = [i for i in saved["items"] if isinstance(i, dict) and i.get("kind")]
        self.session = saved.get("session") or None
        self.style_seen = str(saved.get("style_seen") or "")
        for i in self.items:
            for a in i.get("files") or []:  # what the person attached
                f = d / f"{Path(str(a.get('image'))).name}.jpg"
                if a.get("image") and f.is_file():
                    self.images[a["image"]] = (f.read_bytes(), "image/jpeg")
                else:
                    a.pop("image", None)
            if i.get("kind") == "tool":
                if i.get("state") == "running":
                    i["state"] = "stopped"
                keep = []
                for key in i.get("images") or []:
                    f = next(iter(d.glob(f"{Path(str(key)).name}.*")), None)
                    if f is not None:
                        self.images[key] = (f.read_bytes(), "image/jpeg" if f.suffix == ".jpg" else "image/png")
                        keep.append(key)
                i["images"] = keep
        _log(f"chat {self.scope or '(library)'}: {len(self.items)} items from disk, resume={self.session is not None}")

    def _save(self) -> None:
        """Called with the lock held, when a message ends."""
        d = self._dir()
        try:
            d.mkdir(parents=True, exist_ok=True)
            for key, (data, mime) in self.images.items():
                f = d / f"{key}{'.jpg' if mime == 'image/jpeg' else '.png'}"
                if not f.exists():
                    f.write_bytes(data)
            tmp = d / "chat.json.tmp"
            tmp.write_text(json.dumps({"session": self.session, "style_seen": self.style_seen, "items": self.items},
                                      ensure_ascii=False), encoding="utf-8")
            tmp.replace(d / "chat.json")
        except OSError as e:
            _log(f"could not save the chat: {e}")

    def _forget(self) -> None:
        shutil.rmtree(self._dir(), ignore_errors=True)

    # -- what the page sees
    def _changed(self) -> None:
        self.version += 1
        self.cond.notify_all()

    def snapshot(self) -> dict:
        with self.cond:
            return {"version": self.version, "running": self.running, "items": [dict(i) for i in self.items],
                    "has_session": self.session is not None, "turn_started": self.turn_started}

    def wait(self, since: int, timeout: float = 20.0) -> dict:
        with self.cond:
            self.cond.wait_for(lambda: self.version != since, timeout=timeout)
        return self.snapshot()

    def image(self, key: str) -> tuple[bytes, str] | None:
        return self.images.get(key)

    # -- what the page does
    def reset(self) -> None:
        with self.cond:
            if self.running:
                raise ValueError("Claude is still working: press Stop first")
            self.items, self.images, self.session, self._tools = [], {}, None, {}
            self._forget()
            self._changed()
        _log("new chat")

    def send(self, text: str, files: list[tuple[str, bytes]] | None = None) -> None:
        """A message, with files ((name, bytes)) the person attached."""
        from . import attach

        text = (text or "").strip()
        if not text and not files:
            raise ValueError("type a message first")
        if len(text) > 20000:
            raise ValueError("that message is too long")
        cmd = claude_command()
        if not cmd:
            raise ValueError("Claude Code isn't installed on this computer")
        if self.running:
            raise ValueError("Claude is still working on the last message")
        given = attach.check_all(files or [])
        if given:
            attach.keep(given, self.where()[0] if self.scope else studio_dir())
        shown = [{"name": f["name"], "kind": f["kind"], **({"image": uuid.uuid4().hex} if f.get("thumb") else {})} for f in given]
        with self.cond:
            if self.running:
                raise ValueError("Claude is still working on the last message")
            self.running, self._stopped = True, False
            self.turn_started = time.time()
            for a, f in zip(shown, given):
                if f.get("thumb"):
                    self.images[a["image"]] = (f["thumb"], "image/jpeg")
            self.items.append({"kind": "user", "text": text, **({"files": shown} if shown else {})})
            self._turn = len(self.items)
            self._changed()
        threading.Thread(target=self._run, args=(cmd, text, given), daemon=True, name="claude-turn").start()

    def stop(self) -> None:
        with self.cond:
            p = self.proc
            self._stopped = True
        if p is None or p.poll() is not None:
            return
        _log(f"stopping Claude (pid {p.pid})")
        if sys.platform == "win32":  # Claude and the tool server it started
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True,  # noqa: S603, S607
                           creationflags=NO_WINDOW)
        else:
            try:
                os.killpg(p.pid, 9)
            except OSError:
                p.kill()

    def undo_style(self, step: str) -> None:
        """Take back a preference Claude saved (or removed) in this chat."""
        from . import projects, style

        with self.cond:
            it = next((i for i in self.items if i.get("id") == step and i.get("style")), None)
            if it is None or it.get("undone"):
                raise ValueError("that was undone already")
            style.undo(it["style"], projects.folder(self.scope) if self.scope else None)
            it["undone"] = True
            if not self.running:
                self._save()
            self._changed()

    # -- running one message
    def args(self, cmd: list[str], cfg: Path, prompt_file: Path) -> list[str]:
        a = [*cmd, "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
             "--mcp-config", str(cfg), "--strict-mcp-config",
             "--tools", "",  # none of Claude Code's own tools: no shell, files or web
             "--allowedTools", f"mcp__{SERVER}",
             "--disallowedTools", *[f"mcp__{SERVER}__{t}" for t in LEFT_OUT],
             "--permission-mode", "dontAsk",
             "--setting-sources", "",  # not the person's own Claude Code settings: no hooks, plugins or other tools
             "--append-system-prompt-file", str(prompt_file)]
        self._asked = picked_model()
        if self._asked:
            a += ["--model", self._asked]
        if self.session:
            a += ["--resume", self.session]
        return a

    def where(self) -> tuple[Path, dict | None, str]:
        """(folder Claude works in, the project or None, rules file name)."""
        from . import projects

        if self.scope:
            p = projects.info(self.scope)
            return projects.folder(self.scope), p, p["rules"]
        return workdir(), None, self.rules_name

    def tool_env(self) -> dict:
        folder, project, rules_name = self.where()
        env = {"FLOORPLAN_WORKDIR": str(folder), "FLOORPLAN_NO_BROWSER": "1", "FLOORPLAN_STUDIO": str(studio_dir()),
               "FLOORPLAN_UNITS": units()}
        if project:
            env["FLOORPLAN_PROJECT"] = str(folder)
            plan = latest_plan(folder)
            if plan:
                env["FLOORPLAN_PLAN"] = str(plan)
        else:
            env["FLOORPLAN_RULES_NAME"] = rules_name
        return env

    def with_style(self, text: str, folder: Path | None) -> str:
        """The message as Claude gets it. A conversation that goes on keeps the notes it started with, so when they
        have changed since (one deleted on the My style page, say) the message brings the current list."""
        from . import style

        now = style.for_claude(folder)
        seen, self.style_seen = self.style_seen, now
        if self.session is None or now == seen:  # a new conversation has them in its instructions
            return text
        return ("[From the app, not typed by the person: their style notes have changed. This list replaces every earlier "
                f"one, also what you remember of it. Don't mention this message.\n{now or 'There are no style notes any more.'}]"
                f"\n\n{text}")

    def message(self, text: str, files: list[dict]) -> str:
        """One line of stream-json: the attached pictures and PDFs, then the text with where each file is."""
        from . import attach

        text = text or "Look at what I attached: say briefly what it is and what you could do with it here."
        content = [f["block"] for f in files if f.get("block")]
        content.append({"type": "text", "text": f"{attach.tell(files)}\n\n{text}"})
        return json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"

    def _run(self, cmd: list[str], text: str, files: list[dict] | None = None) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="floorplan-claude-"))
        cfg, prompt = tmp / "mcp.json", tmp / "instructions.txt"
        try:
            folder, project, rules_name = self.where()
            env = self.tool_env()
        except (KeyError, ValueError) as e:
            with self.cond:
                self.items.append({"kind": "error", "text": f"This project is gone: {e}"})
                self.running = False
                self._changed()
            return
        folder.mkdir(parents=True, exist_ok=True)
        mc = mcp_command()
        cfg.write_text(json.dumps({"mcpServers": {SERVER: {"command": mc[0], "args": mc[1:], "alwaysLoad": True,
                                                           "env": env}}}), encoding="utf-8")
        plan = Path(env["FLOORPLAN_PLAN"]) if env.get("FLOORPLAN_PLAN") else None
        prompt.write_text(instructions(folder, project, rules_name, env["FLOORPLAN_UNITS"], plan), encoding="utf-8")
        args = self.args(cmd, cfg, prompt)
        if files:
            args += ["--input-format", "stream-json"]
        _log(f"turn: {args[0]} (resume={self.session is not None}, folder={folder}, {len(text)} chars)")
        got_result = False
        err_tail: list[str] = []
        try:
            p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,  # noqa: S603
                                 cwd=str(folder), env=_clean_env(), creationflags=NO_WINDOW,
                                 start_new_session=sys.platform != "win32", text=True, encoding="utf-8",
                                 errors="replace", bufsize=1)
            with self.cond:
                self.proc = p
            threading.Thread(target=lambda: err_tail.extend(p.stderr.read().splitlines()[-20:]), daemon=True).start()
            say = self.with_style(text, folder if project else None)
            p.stdin.write(self.message(say, files) if files else say)  # the message goes in on stdin, never on the command line
            p.stdin.close()
            for line in p.stdout:
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("type") == "result":
                    got_result = True
                with self.cond:
                    self._event(ev)
            code = p.wait()
            _log(f"turn ended: exit {code}, result={got_result}, stopped={self._stopped}")
            with self.cond:
                if self._stopped:
                    self._finish_tools("stopped")
                    self.items.append({"kind": "note", "text": "Stopped."})
                elif self._lost:
                    pass
                elif not got_result:
                    msg = " ".join(err_tail[-3:]).strip() or f"Claude Code stopped (exit code {code})"
                    self.items.append({"kind": "error", "text": msg})
        except OSError as e:
            _log(f"could not start Claude Code: {e}")
            with self.cond:
                self.items.append({"kind": "error", "text": f"Could not start Claude Code: {e}"})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            with self.cond:
                self._finish_tools("stopped")
                retry = self._lost and not self._stopped
                self._lost, self.proc = False, None
                if retry:
                    self.session = None
                    self.items.append({"kind": "note", "text": "Claude couldn't find the earlier conversation, so this "
                                       "message starts a new one. The plan and files are all still here."})
                else:
                    self.running = False
                    self._save()
                self._changed()
        if retry:
            _log("the saved conversation is gone: starting a new one")
            self._run(cmd, text, files)

    def _finish_tools(self, state: str) -> None:
        for t in self._tools.values():
            if t["state"] == "running":
                t["state"] = state

    def _text(self, piece: str) -> None:
        if self.items and self.items[-1]["kind"] == "text":
            self.items[-1]["text"] += piece
        else:
            self.items.append({"kind": "text", "text": piece})

    def _answered(self, full: str) -> None:
        """Remember which version a model turned out to be, for the picker's names."""
        if not full.startswith("claude-"):
            return
        seen = settings().get("chat_models")
        seen, key = seen if isinstance(seen, dict) else {}, self._asked or "default"
        if seen.get(key) != full:
            save_settings(chat_models={**seen, key: full})

    def _event(self, ev: dict) -> None:
        """One line of Claude Code's stream-json output. Called with the lock held."""
        t = ev.get("type")
        if t == "system" and ev.get("subtype") == "init":
            if ev.get("session_id"):
                self.session = ev["session_id"]
            for s in ev.get("mcp_servers") or []:
                if s.get("name") == SERVER and s.get("status") in ("failed", "needs-auth", "disabled"):
                    _log(f"tool server status: {s.get('status')}")
                    self.items.append({"kind": "error", "text": f"The floor plan tools didn't start ({s.get('status')})."})
                    self._changed()
            return
        if t == "stream_event":
            e = ev.get("event") or {}
            if e.get("type") == "message_start":
                self._msg = (e.get("message") or {}).get("id")
            elif e.get("type") == "content_block_delta" and (e.get("delta") or {}).get("type") == "text_delta":
                if self._msg:
                    self._streamed.add(self._msg)
                self._text(e["delta"].get("text", ""))
                self._changed()
            return
        if t == "assistant":
            m = ev.get("message") or {}
            self._answered(str(m.get("model") or ""))
            for b in m.get("content") or []:
                if b.get("type") == "text" and m.get("id") not in self._streamed and b.get("text"):
                    self._text(b["text"])
                elif b.get("type") == "tool_use" and b.get("id") not in self._tools:
                    name = b.get("name", "")
                    short = name.split("__", 2)[-1] if name.startswith("mcp__") else name
                    item = {"kind": "tool", "id": b.get("id"), "name": short,
                            "detail": describe_tool(short, b.get("input") or {}), "state": "running", "images": []}
                    self._tools[b.get("id")] = item
                    self.items.append(item)
                    _log(f"tool: {short} {item['detail']}")
            self._changed()
            return
        if t == "user":
            for b in (ev.get("message") or {}).get("content") or []:
                if not isinstance(b, dict) or b.get("type") != "tool_result":
                    continue
                item = self._tools.get(b.get("tool_use_id"))
                if item is None:
                    continue
                item["state"] = "error" if b.get("is_error") else "done"
                content = b.get("content")
                parts = content if isinstance(content, list) else [{"type": "text", "text": content or ""}]
                for c in parts:
                    if c.get("type") == "image" and (c.get("source") or {}).get("data"):
                        key = uuid.uuid4().hex
                        try:
                            self.images[key] = (base64.b64decode(c["source"]["data"]),
                                                c["source"].get("media_type", "image/png"))
                            item["images"].append(key)
                        except ValueError:
                            pass
                    elif c.get("type") == "text" and item["name"] in STYLE_TOOLS and not b.get("is_error"):
                        done = _style_result(c.get("text", ""))
                        if done:
                            item["style"] = done
                    elif c.get("type") == "text" and b.get("is_error"):
                        item["note"] = _short(c.get("text", ""), 200)
            self._changed()
            return
        if t == "result":
            if ev.get("startup_failure_reason") == "resume_target_not_found":
                self._lost = True
                return
            if ev.get("session_id"):
                self.session = ev["session_id"]
            if ev.get("is_error") or ev.get("subtype") not in (None, "success"):
                msg = ev.get("result") or ev.get("subtype") or "Claude couldn't finish"
                if "issue with the selected model" in str(msg):
                    msg = "Your Claude account can't use this model. Pick another one under the message box and send it again."
                if "login" in str(msg).lower() or "log in" in str(msg).lower():
                    _auth["value"] = None
                self.items.append({"kind": "error", "text": str(msg)})
            elif not any(i["kind"] == "text" for i in self.items[self._turn:]) and ev.get("result"):
                self._text(ev["result"])
            self._changed()


_chats: dict[str, Chat] = {}
_chats_lock = threading.Lock()


def chat(scope: str = "") -> Chat:
    """The chat for a project (its id), or for the library (""). Each keeps its own conversation with Claude."""
    with _chats_lock:
        c = _chats.get(scope)
        if c is None:
            c = _chats[scope] = Chat(scope)
            atexit.register(c.stop)
        return c


def running_scopes() -> list[str]:
    return [s for s, c in _chats.items() if c.running]
