"""My style: short notes about how the person likes their plans, which Claude reads before it draws and adds to when
it is told something that should last.

General notes hold for every project (Studio/style.yaml, beside the rules and materials); a project's own notes hold
for that house or client only (`style_notes` in its project.json). A note is {id, text, topic, date, by}. Its id is
random, so an old Undo can never reach a newer note. What the rule check can measure (a smallest bedroom, a wall's
thickness) belongs in the rules instead, where every plan is checked against it.
"""

from __future__ import annotations

import datetime as dt
import os
import time
import uuid
from pathlib import Path

import yaml

from .paths import project_info, save_project_info, studio_dir

TOPICS = ("layout", "furniture", "materials", "vastu", "drawing", "other")
SCOPES = ("general", "project")
MAX_TEXT = 300
MAX_NOTES = 60  # each list: Claude reads them all with every message
KEY = "style_notes"
HEAD = ("# My style: how you like your plans. Claude reads these notes before it draws and adds to them when you\n"
        "# correct it. The app's My style page edits them; you can edit this file by hand too.\n")


def style_file() -> Path:
    return studio_dir() / "style.yaml"


def _clean(raw) -> list[dict]:
    """The notes in a file, whatever was typed into it by hand."""
    out = []
    for i, n in enumerate(raw if isinstance(raw, list) else []):
        n = {"text": n} if isinstance(n, str) else n
        if not isinstance(n, dict) or not str(n.get("text") or "").strip():
            continue
        topic = str(n.get("topic") or "other").lower()
        out.append({"id": str(n.get("id") or f"hand{i + 1}"), "text": " ".join(str(n["text"]).split())[:MAX_TEXT],
                    "topic": topic if topic in TOPICS else "other", "date": str(n.get("date") or ""),
                    "by": "claude" if n.get("by") == "claude" else "you"})
    return out


def notes(project: Path | None = None) -> list[dict]:
    """The general notes, or a project folder's own."""
    if project is not None:
        return _clean(project_info(project).get(KEY))
    f = style_file()
    if not f.exists():
        return []
    try:
        d = yaml.safe_load(f.read_text(encoding="utf-8-sig"))
    except yaml.YAMLError as e:
        raise ValueError(f"{f} can't be read (a typing mistake in it?): {e}") from e
    return _clean(d.get("notes") if isinstance(d, dict) else d)


def _save(ns: list[dict], project: Path | None) -> None:
    if project is not None:
        info = project_info(project)
        if not info:
            raise ValueError("that project's file can't be read")
        info.pop(KEY, None)
        save_project_info({**info, KEY: ns} if ns else info, project)
        return
    f = style_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{os.getpid()}.tmp")
    tmp.write_text(HEAD + yaml.safe_dump({"notes": ns}, sort_keys=False, allow_unicode=True), encoding="utf-8")
    for i in range(20):  # Windows refuses while another program reads it
        try:
            tmp.replace(f)
            return
        except PermissionError:
            if i == 19:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.05)


def _text(text: str) -> str:
    text = " ".join(str(text or "").split())
    if not text:
        raise ValueError("write the note first")
    if len(text) > MAX_TEXT:
        raise ValueError(f"keep a note under {MAX_TEXT} characters: one preference each")
    return text


def _topic(topic: str | None) -> str:
    topic = str(topic or "other").lower()
    if topic not in TOPICS:
        raise ValueError(f"topic is one of {', '.join(TOPICS)}")
    return topic


def add(text: str, topic: str = "other", project: Path | None = None, by: str = "you",
        replaces: list[str] | None = None) -> dict:
    """Add a note; the ones it `replaces` go. Returns {did, scope, note, replaced}, which undo() takes."""
    text, topic, ns = _text(text), _topic(topic), notes(project)
    gone = set(replaces or [])
    missing = gone - {n["id"] for n in ns}
    if missing:
        raise KeyError(f"no such note here to replace: {', '.join(sorted(missing))}")
    same = next((n for n in ns if n["text"].lower().rstrip(".") == text.lower().rstrip(".") and n["id"] not in gone), None)
    keep = [n for n in ns if n["id"] not in gone]
    if same is None and len(keep) >= MAX_NOTES:
        raise ValueError(f"there are {MAX_NOTES} notes already: merge or remove some first")
    note = same or {"id": uuid.uuid4().hex[:8], "text": text, "topic": topic, "date": dt.date.today().isoformat(), "by": by}
    if same is None or gone:
        _save(keep if same else [*keep, note], project)
    return {"did": "already" if same else "add", "scope": "project" if project else "general", "note": note,
            "replaced": [n for n in ns if n["id"] in gone]}


def edit(nid: str, text: str, topic: str, project: Path | None = None) -> dict:
    text, topic, ns = _text(text), _topic(topic), notes(project)
    note = _get(ns, nid)
    note.update(text=text, topic=topic, date=dt.date.today().isoformat(), by="you")
    _save(ns, project)
    return note


def _get(ns: list[dict], nid: str) -> dict:
    n = next((n for n in ns if n["id"] == nid), None)
    if n is None:
        raise KeyError(f"no note {nid!r}: it may have been removed")
    return n


def remove(nid: str, project: Path | None = None) -> dict:
    ns = notes(project)
    note = _get(ns, nid)
    _save([n for n in ns if n["id"] != nid], project)
    return {"did": "remove", "scope": "project" if project else "general", "note": note, "replaced": []}


def make_general(nid: str, project: Path) -> dict:
    """A project's note, from now on for every project."""
    note = _get(notes(project), nid)
    out = add(note["text"], note["topic"], None, note["by"])
    remove(nid, project)
    return out


def undo(done: dict, project: Path | None = None) -> None:
    """Take back what add() or remove() returned. Fine when the person has changed the notes since."""
    where = project if done["scope"] == "project" else None
    ns = notes(where)
    if done["did"] == "add":
        ns = [n for n in ns if n["id"] != done["note"]["id"]]
    back = done["replaced"] if done["did"] != "remove" else [done["note"]]
    have = {n["id"] for n in ns}
    _save([*ns, *[n for n in back if n["id"] not in have]], where)


def _lines(ns: list[dict]) -> str:
    return "\n".join(f"- [{n['id']}] {n['topic']}: {n['text']}" for n in ns)


def for_claude(project: Path | None = None) -> str:
    """The notes as Claude reads them, or '' when there are none."""
    own, broken = notes(project) if project is not None else [], ""
    try:
        general = notes()
    except ValueError as e:  # broken by hand: Claude still works, and says so
        general, broken = [], f"The person's general style notes couldn't be read, so tell them once: {e}".replace("\n", " ")
    if not general and not own:
        return broken
    out = ("The person's style notes, which they gave you earlier. Follow them without being asked. What they ask for "
           "now wins over a note, a note for this project wins over a general one, and the rule check still applies. If "
           "you can't follow a note here, say so in one line. This list is the current one: a note that is gone from it "
           "was removed, so don't follow it any more.")
    if general:
        out += "\nFor every project:\n" + _lines(general)
    if broken:
        out += "\n" + broken
    if own:
        out += "\nFor this project only:\n" + _lines(own)
    return out
