"""Starting before the user has finished talking.

Two things begin early on the open mic:
- `opening`: "open Safari and ..." names an app to open while the rest of the
  sentence is still being said. Only opening (or bringing forward) an installed
  app: it changes nothing and is easily closed. Clicks, typing and sending wait
  for the whole sentence.
- `Early`: at the first short pause the model starts on the words so far. What
  it says and does is held until the longer pause shows the user has finished;
  if they go on talking it is thrown away.
"""

from __future__ import annotations

import asyncio
import re
from functools import lru_cache
from pathlib import Path

from .base import LiveEvent

APP_DIRS = ("/Applications", "/Applications/Utilities", "/System/Applications", "/System/Applications/Utilities",
            "/System/Library/CoreServices/Applications", str(Path.home() / "Applications"))
# What people call an app when it is not its file name.
SAID = {"chrome": "Google Chrome", "vs code": "Visual Studio Code", "word": "Microsoft Word", "excel": "Microsoft Excel",
        "powerpoint": "Microsoft PowerPoint", "outlook": "Microsoft Outlook", "teams": "Microsoft Teams",
        "zoom": "zoom.us", "settings": "System Settings"}
_START = re.compile(
    r"^[\s,.，。、]*(?:(?:please|can you|could you|would you|ok|okay|so|um+|uh+|now|just|first|請|请|幫我|帮我|先)[\s,，、]*)*"
    r"(?:open(?:\s+up)?\s+|launch\s+|switch\s+to\s+|打開|打开|開啟|开启)\s*(?:the\s+|my\s+)?", re.I)
# The name is complete only when the sentence goes on after it.
_GOES_ON = re.compile(r"^(?:\s+app)?(?:\s*[,，、]?\s*(?:and\s+then|and|then|然後|然后|並|并|再)\s*)(?P<rest>\S.*)$", re.I | re.S)
_TAKEN_BACK = re.compile(r"\b(?:no|not|don'?t|wait|actually|i mean|never ?mind|sorry|cancel)\b|不要|不是|等等|算了", re.I)
_BROWSER = re.compile(r"^(?:web\s*)?browser\b|^(?:浏览器|瀏覽器)", re.I)


@lru_cache(maxsize=1)
def installed() -> dict[str, str]:
    """Lower-case name -> name of every app on this Mac."""
    out = {"finder": "Finder"}
    for d in APP_DIRS:
        for p in Path(d).glob("*.app"):
            out.setdefault(p.stem.lower(), p.stem)
    for said, name in SAID.items():
        if name.lower() in out:
            out.setdefault(said, name)
    return out


def opening(text: str, apps: dict[str, str] | None = None) -> str | None:
    """The app to open now, from the words so far; None if that is not certain yet."""
    m = _START.match(text or "")
    if not m or _TAKEN_BACK.search(text):
        return None
    rest = text[m.end():]
    apps = installed() if apps is None else apps
    if b := _BROWSER.match(rest):
        name, end = "browser", b.end()
    else:
        low = rest.lower()
        key = max((k for k in apps if low.startswith(k)), key=len, default=None)
        if key is None:
            return None
        name, end = apps[key], len(key)
    return name if _GOES_ON.match(rest[end:]) else None


class HeldQueue:
    """The event queue, but what is put in waits for `release`."""

    def __init__(self, q: asyncio.Queue):
        self.q = q
        self.held: list[LiveEvent] | None = []
        self.used = False

    async def put(self, ev: LiveEvent) -> None:
        self.used = True
        if self.held is None:
            await self.q.put(ev)
        else:
            self.held.append(ev)

    def release(self) -> None:
        held, self.held = self.held or [], None
        for ev in held:
            self.q.put_nowait(ev)


class Early:
    """One early start: the words so far, and the model's first answer to them."""

    def __init__(self, stt: asyncio.Future, q: asyncio.Queue):
        self.stt = stt
        self.out = HeldQueue(q)
        self.text: str | None = None      # the request the model was given
        self.heard = asyncio.Event()      # text is known (or will not be)
        self.task: asyncio.Task | None = None  # -> (messages, show, content, calls)

    def cancel(self) -> None:
        if self.task is not None:
            self.task.cancel()
