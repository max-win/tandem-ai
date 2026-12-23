"""What the watch assistant knows besides the current screen.

- The text the user is working on, read from the Mac each turn (selection,
  text around the caret, a terminal's last lines): `format_text`.
- A short timeline of what the user did (app and window switches, plus an
  occasional one-line caption of the screen): `Activity`.
- The Claude Code or Codex session the user is driving: see `agents.py`.
- Tandem's own conversation, kept across restarts: `load_turns` /
  `save_turns`.

All of it goes into the newest user message only, as a block marked as coming
from Tandem, so the stored history holds just the user's words.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import current

MEMORY_FILE = Path.home() / "Library/Application Support/Lookout/live-memory.json"
MEMORY_MAX_AGE_S = 2 * 3600


def _clip(text: str, n: int, *, tail: bool = False) -> str:
    text = text.strip()
    if len(text) <= n:
        return text
    return "…" + text[-n:].lstrip() if tail else text[:n].rstrip() + "…"


def clean_terminal(text: str) -> str:
    """A terminal's text: no trailing blanks, no runs of empty lines."""
    lines = [ln.rstrip() for ln in text.replace("\r", "").split("\n")]
    out: list[str] = []
    for ln in lines:
        if ln or (out and out[-1]):
            out.append(ln)
    return "\n".join(out).strip("\n")


_GLYPHS = re.compile(r"[^\w\s\"'()\[\]{}<>@#$%&*+=/\\.,:;!?~|–—-]+")


def plain_title(title: str) -> str:
    """A window title without spinners and status marks ("⠂ Fix it" and
    "✳ Fix it" are the same window)."""
    return " ".join(_GLYPHS.sub(" ", title).split())


def misheard(text: str) -> bool:
    """True for speech-to-text junk: no words at all, or mostly a script other
    than English and Chinese when the user speaks only those (the `languages` setting)."""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return not any(c.isdigit() for c in text)
    if not current().speaks_only("English", "Chinese"):
        return False
    ours = sum(c < "\u0250" or "\u3400" <= c <= "\u9fff" or "\uf900" <= c <= "\ufaff" for c in letters)
    return ours < 0.7 * len(letters)


def format_text(snap: dict | None) -> str:
    """The Mac's text snapshot as lines for the model."""
    if not snap or not snap.get("app"):
        return ""
    head = f"App in front: {snap['app']}"
    if snap.get("window"):
        head += f' — window "{_clip(str(snap["window"]), 120)}"'
    lines = [head]
    if snap.get("terminal"):
        lines.append("It is a terminal; write pastes at its prompt, only submit presses Enter.")
        tail = clean_terminal(str(snap.get("before") or ""))
        if tail:
            lines.append("Terminal, last lines:\n" + _clip(tail, 3000, tail=True))
        return "\n".join(lines)
    lines.append("Text cursor in a text field: " + ("yes" if snap.get("field") else "no"))
    if snap.get("selection"):
        lines.append("Selected text:\n" + _clip(str(snap["selection"]), 2000))
    if snap.get("before"):
        lines.append("Text before the cursor:\n" + _clip(str(snap["before"]), 2500, tail=True))
    if snap.get("after"):
        lines.append("Text after the cursor:\n" + _clip(str(snap["after"]), 500))
    return "\n".join(lines)


@dataclass
class Event:
    t: float  # wall clock
    text: str


class Activity:
    """App and window switches and screen captions, newest last."""

    def __init__(self, keep: int = 30):
        self.keep = keep
        self.events: list[Event] = []
        self.place: tuple[str, str] | None = None  # (app, window) last seen

    def see(self, snap: dict | None, now: float | None = None) -> bool:
        """Record a switch of app or window; True when there was one."""
        if not snap or not snap.get("app"):
            return False
        place = (str(snap["app"]), plain_title(str(snap.get("window") or "")))
        if place == self.place:
            return False
        self.place = place
        where = place[0] + (f' — "{_clip(place[1], 80)}"' if place[1] else "")
        self.add(f"in {where}", now)
        return True

    def add(self, text: str, now: float | None = None) -> None:
        """Add an event. One already among the last few moves to the end
        instead, so flipping between two windows does not fill the list."""
        self.events = [e for i, e in enumerate(self.events)
                       if e.text != text or i < len(self.events) - 6]
        self.events.append(Event(time.time() if now is None else now, text))
        del self.events[:-self.keep]

    def recent(self, n: int = 10, now: float | None = None) -> str:
        now = time.time() if now is None else now
        out = []
        for e in self.events[-n:]:
            ago = max(0, int(now - e.t))
            when = f"{ago // 60} min ago" if ago >= 60 else "just now" if ago < 15 else f"{ago} s ago"
            out.append(f"- {when}: {e.text}")
        return "\n".join(out)

    def dump(self) -> list[dict]:
        return [{"t": e.t, "text": e.text} for e in self.events]

    def load(self, items: Any) -> None:
        if isinstance(items, list):
            self.events = []
            for i in items:
                if isinstance(i, dict) and "t" in i and "text" in i:
                    self.add(plain_title(str(i["text"])), float(i["t"]))


# ----------------------------------------------------------------- persisting
def load_memory(path: Path | None, *, now: float | None = None, max_age_s: float = MEMORY_MAX_AGE_S) -> dict:
    if path is None:
        return {}
    try:
        d = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    now = time.time() if now is None else now
    if not isinstance(d, dict) or now - float(d.get("saved", 0)) > max_age_s:
        return {}
    return d


def save_memory(path: Path | None, turns: list[list[dict]], activity: list[dict]) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"saved": time.time(), "turns": turns, "activity": activity}))
        os.chmod(tmp, 0o600)
        tmp.replace(path)
    except OSError:
        pass
