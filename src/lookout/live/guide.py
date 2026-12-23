"""Showing the user how to do something, one step at a time.

The model names the next thing to use and what to say about it. The app marks
it (arrow, number, words) and this waits until the user has done it: they
clicked in it, changed it, or it went away. Then the model gets a note with the
new screen and gives the next step. Tandem itself clicks nothing."""
from __future__ import annotations

import asyncio
import re
import sys
import time
from io import BytesIO
from typing import Any

from PIL import Image, ImageChops, ImageDraw

from .resolve import describe, match_name

POLL_S = 0.5
WAIT_S = 240.0      # no step done for this long: the marks go away
TYPED_S = 2.0       # a field is filled in once its text has been still this long
FIELD_IDLE_S = 10.0  # clicked in the field but nothing readable typed: go on
STEPS = 25
LATE_S = 2.5
RESIZE_S = 3.0
SAME = 12           # fewer changed squares than this: the step did nothing
STILL_S, STILL_MAX_S = 0.9, 5.0  # after a step the app may still be loading: look once it is quiet
FIELDS = {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"}

# "Stop", "cancel that", "stop guiding. Now ...", but not "stop the video" (that may be the next question).
ENOUGH = re.compile(r"\s*(?:(?:ok(?:ay)?|please|no|computer|tandem|lookout)[\s,.]+)*(?:stop(?: (?:it|that|this|now|here|guiding|showing)(?: me)?)?|cancel(?: (?:it|that|this))?"
                    r"|never ?mind|forget it|that'?s enough|(?:請|请)?停(?:止|下來|下来)?|不用了|算了|取消)(?: (?:please|now|thanks))?\s*(?:[.,!。，！]|$)", re.I)
LABEL = re.compile(r"\b(headers?|labels?|ruler)\b", re.I)
BESIDE = re.compile(r"\b(above|below|under|beneath|next to|beside|left of|right of)\b", re.I)
DRAG = re.compile(r"(?:\bdrag\b.*?\b(?:onto|into|over to|on top of|above|to)\s+|拖.*?(?:到|至|進|进))(.+?)[.!。！]?$", re.I)

# A line copied from the list as it stands: button "New Project"
LISTED = re.compile(r'@?(field|item|menubar|button|menu|checkbox|row|tab|link|text)?\s*["“](.+?)["”]\s*(field|item|menubar|button|menu|checkbox|row|tab|link|text)?')

# macOS's own apps, which the model knows; any other app is looked up before the first step.
KNOWN = {"finder", "system settings", "safari", "mail", "notes", "calendar", "calculator", "reminders", "messages", "photos",
         "music", "maps", "preview", "textedit", "contacts", "facetime", "clock", "weather", "app store", "terminal",
         "activity monitor", "shortcuts", "podcasts", "tv", "books", "stickies", "voice memos", "disk utility", "dock"}


def changed_outside(before, after, window: list[int] | None, box: list[int]) -> int | None:
    """How many small squares (4 px) of the window look different, the marked place left out:
    a button lights up when clicked even if it did nothing. None when it cannot be told."""
    if before is None or after is None or (before.width, before.height) != (after.width, after.height):
        return None
    x, y, w, h = window or [0, 0, before.width, before.height]
    pics = []
    for f in (before, after):
        with Image.open(BytesIO(f.jpeg)) as im:
            pics.append(im.convert("L"))
    diff = ImageChops.difference(*pics)
    ImageDraw.Draw(diff).rectangle((box[0] - 8, box[1] - 8, box[0] + box[2] + 8, box[1] + box[3] + 8), fill=0)
    diff = diff.crop((max(0, x), max(0, y), min(diff.width, x + w), min(diff.height, y + h)))
    small = diff.resize((max(1, diff.width // 4), max(1, diff.height // 4)), Image.BOX)
    return sum(small.histogram()[14:])


def _plain(target: str, named: dict) -> str:
    """The name in such a line, with its kind when the name alone is not enough."""
    m = LISTED.fullmatch(target.strip())
    if m is None:
        return target
    name, kind = m[2], m[1] or m[3] or ""
    return name if name.lower() in named or kind in ("", "text") else f"{name} {kind}"


def _same(a: dict, b: dict) -> bool:
    """The same element at another moment; its value may have changed."""
    keys = ("role", "title", "label", "placeholder", "id")
    if any((a.get(k) or "") != (b.get(k) or "") for k in keys):
        return False
    if any(a.get(k) for k in keys[1:]) or a.get("value") == b.get("value"):
        return True
    # A field known only by its text is the same one while it stays in its place.
    return a.get("role") in FIELDS and (a["x"], a["y"]) == (b["x"], b["y"])


def _nearest(el: dict, els: list[dict]) -> dict | None:
    same = [e for e in els if e.get("front") is not False and e["w"] > 1 and e["h"] > 1 and _same(el, e)]
    return min(same, key=lambda e: abs(e["x"] - el["x"]) + abs(e["y"] - el["y"]), default=None)


def beside(place: str) -> str:
    """"above the clip" was found as the clip itself: say that the empty place is meant."""
    m = BESIDE.search(place)
    return f"{place} (the empty place just {m[1].lower()} it, not on it)" if m else place


class Guide:
    def __init__(self, agent):
        self.a = agent
        self.goal = ""
        self.plan = ""   # the way there, as looked up: the pages are gone from the history by step 2
        self.step = 0
        self.done: list[str] = []
        self.key = ""
        self.redo = ""  # a step that did nothing: still to do
        self.before = None  # the screen when the step was given
        self.used: set[str] = set()  # what the finished steps used
        self.searches: list[str] = []  # what was looked up since Tandem started
        self.no_drop = ""
        self.reading = False  # the next search is for the guide
        self.again = False  # a finished step was named again and refused, this turn
        self.task: asyncio.Task | None = None
        self.clicked = asyncio.Event()
        self.shown: tuple | None = None
        self.app = ""    # the marks belong to this app...
        self.to: tuple[int, int] | None = None  # where to drop it, for a drag
        self.win = None  # ...and this place of its window

    @property
    def on(self) -> bool:
        return self.task is not None and not self.task.done()

    async def find(self, target: str) -> tuple[dict | None, list[int]] | None:
        """(element, its box): element None when it was found on the picture only."""
        els = [e for e in await self.a.s.ax_query() or [] if e.get("front") is not False and e["w"] > 1 and e["h"] > 1]
        el = None
        if f := self.a.named.get(" ".join(target.lower().split())):  # a name from the list ("Search field", "Edit #2")
            el = min((e for e in els if describe(e) == f.label or f.via == "text" and f.label in str(e.get("value") or "")),
                     key=lambda e: abs(e["x"] + e["w"] / 2 - f.x) + abs(e["y"] + e["h"] / 2 - f.y), default=None)
        el, f = el or match_name(target, els), None
        if el is None and (f := await self.a.resolver.find(target, wait_s=2.0)) and f.via == "ax":
            el = min((e for e in els if describe(e) == f.label), key=lambda e: abs(e["x"] + e["w"] / 2 - f.x) + abs(e["y"] + e["h"] / 2 - f.y), default=None)
        if el is not None:
            return el, [el["x"], el["y"], el["w"], el["h"]]
        if f is None:
            behind = sum(e.get("front") is False for e in await self.a.s.ax_query() or [])
            print(f"guide: {target!r} not found; {len(els)} listed, {behind} in windows behind, window {self.a.s.front_window()}", file=sys.stderr, flush=True)
        return (None, [f.x - 36, f.y - 13, 72, 26]) if f else None

    def unread(self) -> str:
        """The app in front when nothing was looked up about it yet."""
        app = (self.a.s.front_app or "").strip()
        names = [w for w in re.findall(r"\w+", app.lower()) if len(w) > 3] or [app.lower()]
        if not app or app.lower() in KNOWN or any(n in q for q in self.searches for n in names):
            return ""
        return app

    async def show(self, goal: str, target: str, say: str, plan: str = "", drag_to: str = "") -> dict[str, Any]:
        goal, say = goal.strip(), " ".join(say.split())
        if not target.strip() or not say:
            return {"ok": False, "error": "needs a target and what to say"}
        if goal and goal != self.goal and not self.a.guided_note:
            self.step, self.plan, self.done, self.used, self.redo = 0, "", [], set(), ""
        self.goal = goal or self.goal
        self.plan = plan.strip()[:1500] or self.plan
        if self.step >= STEPS:
            await self.stop()
            return {"ok": False, "error": f"{STEPS} steps done", "next": "Stop and tell the user where it stands."}
        target = _plain(target, self.a.named)
        if not drag_to and (m := DRAG.search(say)):  # the model often leaves it to the sentence
            drag_to = m[1]
        if LABEL.search(drag_to):  # a title dropped on the "V1" label landed before the video, not over it
            return {"ok": False, "error": f"{drag_to!r} is a label, not a place to drop something",
                    "next": "Call guide again, in say and drag_to, with the open place where it should land, "
                            "e.g. 'empty space above the clip on the timeline'."}
        key = target.lower() + (" (drag)" if drag_to.strip() else "")  # clicked first, dragged next: two steps
        if self.a.guided_note and not self.again and (say in self.done or key in self.used):
            self.again = True  # once: "Next" may well come twice
            return {"ok": False, "error": f"{target!r} was already used in an earlier step", "look": True,
                    "next": "Look at the new picture for what that step brought, and guide them to what comes after it. "
                            "Only if it is really needed a second time, call guide with it again."}
        found = await self.find(target)
        if found is None:
            return {"ok": False, "error": f"{target!r} is not on the screen",
                    "next": "Use an exact name from the list, or guide them to what leads there."}
        if found[0] and found[0].get("off"):
            return {"ok": False, "error": f"{target!r} is greyed out: it cannot be used yet",
                    "next": "Guide them to what it needs first, usually clicking the item it should work on."}
        self.to = None
        if drag_to.strip():
            end = await self.find(beside(_plain(drag_to, self.a.named)))
            if end is None and drag_to != self.no_drop:  # once: the picture may have been misread
                self.no_drop = drag_to
                return {"ok": False, "error": f"the place to drop it, {drag_to!r}, is not on the screen", "look": True,
                        "next": "Something that belongs there is probably missing. Guide them to put that there first. "
                                "If the place is there, call guide again with other words for it in drag_to."}
            if end:
                x, y, w, h = end[1]
                self.to = (x + w // 2, y + h // 2)
        self.no_drop = ""
        self._cancel()
        self.app, self.win = self.a.s.front_app, self.a.s.front_window()
        self.step += 1
        self.key = key
        self.clicked = asyncio.Event()
        self.shown = None
        el, box = found
        self.before = self._frame()
        await self._mark(box, say)
        self.task = asyncio.get_running_loop().create_task(self._wait(target, el, box, say))
        return {"ok": True, "step": self.step, "said": say}

    async def _mark(self, box: list[int], say: str) -> None:
        if self.shown != (*box, say):
            self.shown = (*box, say)
            to = {"to_x": self.to[0], "to_y": self.to[1]} if self.to else {}
            await self.a.s.emit("live.guide", on=True, step=self.step, text=say, x=box[0], y=box[1], w=box[2], h=box[3], **to)

    def _frame(self):
        ring = getattr(self.a.s, "ring", None)
        return ring.newest() if ring is not None else None

    async def _unmark(self) -> None:
        if self.shown is not None:
            self.shown = None
            await self.a.s.emit("live.guide", on=False)

    def _cancel(self) -> None:
        if self.task is not None and self.task is not asyncio.current_task():
            self.task.cancel()
        self.task = None

    def heard(self, text: str) -> None:
        """The user's own "stop" always takes the marks away, whatever the model makes of it."""
        if self.on and ENOUGH.match(text):
            self.stopping = asyncio.create_task(self.stop())

    async def stop(self) -> None:
        self._cancel()
        self.goal, self.plan, self.step = "", "", 0
        await self._unmark()

    async def _wait(self, target: str, el: dict | None, box: list[int], say: str) -> None:
        how = await self._done(target, el, box, say)
        await self._unmark()
        if how is None:
            self.goal, self.plan, self.step = "", "", 0
            return
        self.a.trace.append({"t": round(self.a.s.clock.now(), 3), "guide": how, "step": self.step})
        self.a.step_t = self.a.s.clock.now() - 0.1
        self.again = False
        await self._quiet()
        n, late = None, time.monotonic() + LATE_S
        while True:  # a dialog may take a moment to open: "nothing" is only believed after a while
            await self.a.s.ax_query()
            if self.a.s.front_window() != self.win or self.a.s.front_app != self.app:
                n = None
                break
            n = await asyncio.to_thread(changed_outside, self.before, self._frame(), self.win, box)
            if n is None or n >= SAME or time.monotonic() > late:
                break
            await asyncio.sleep(0.3)
        nothing = n is not None and n < SAME
        redo, self.redo = self.redo, say if nothing else ""
        if not nothing:
            self.done.append(say)
            self.used.add(self.key)
            if redo == say:
                redo = ""
        print(f"guide: step {self.step} {how}; {n} squares changed", file=sys.stderr, flush=True)
        while not self.a.closed and getattr(self.a.backend, "busy", lambda: False)():
            await asyncio.sleep(0.2)  # the user is asking something: that goes first
        if self.a.closed or self.task is not asyncio.current_task():
            return
        self.a.guided_note = True
        send = getattr(self.a.backend, "send_note", None) or self.a.backend.send_text
        await send(f"[Tandem: step {self.step} {'was tried' if nothing else 'is done'} ({how}): {say}] You are showing the user how to: {self.goal or 'do what they asked'}\n"
                   + (f"Your plan: {self.plan}\n" if self.plan else "")
                   + ("Done so far, do not ask for these again: " + " | ".join(self.done[-12:]) + "\n" if self.done else "")
                   + ("NOTHING ELSE CHANGED on the screen after it, so it most likely did nothing yet: guide them to what it needs first "
                      "(usually clicking the item it should work on, so that it is selected).\n" if nothing else "")
                   + (f"This step did nothing the first time and is still to do, ask for it again now: {redo}\n" if redo and not nothing else "") +
                   "Look at the screen now. If the last step brought nothing (still empty, something had to be selected first), "
                   "guide them to what is missing. If the goal is reached, say so in one short sentence and do not call guide. "
                   "Otherwise call guide with the next step only.")

    async def _quiet(self) -> None:
        """Until nothing on the screen has changed for a moment."""
        await self.a.settle()
        ring, now = getattr(self.a.s, "ring", None), self.a.s.clock.now
        end = now() + STILL_MAX_S
        while ring is not None and now() < end:
            last = max((f.t for f in ring.latest(8) if f.changed), default=0.0)
            if now() - max(last, self.a.step_t) >= STILL_S:
                return
            await asyncio.sleep(0.1)

    async def _done(self, target: str, el: dict | None, box: list[int], say: str) -> str | None:
        """Waits for the step; how it was done, or None when nothing happened for long."""
        s = self.a.s
        start, field = time.monotonic(), el is not None and el.get("role") in FIELDS
        was = now = str((el or {}).get("value") or "")
        missing, gone_t, typed_t, click_t = 0, 0.0, 0.0, None
        while time.monotonic() - start < WAIT_S and not self.a.closed:
            try:
                await asyncio.wait_for(self.clicked.wait(), POLL_S)
                self.clicked.clear()
                if not field:
                    return "they clicked it"
                click_t = click_t or time.monotonic()
            except asyncio.TimeoutError:
                pass
            if click_t and now == was and time.monotonic() - click_t > FIELD_IDLE_S:
                return "they clicked in it"
            els = await s.ax_query()
            if els is None:
                continue
            if s.front_app != self.app:  # they looked at another app: no marks over it, and wait
                await self._unmark()
                missing = 0
                continue
            if el is None:  # found on the picture: by name if it has one by now
                el = match_name(target, [e for e in els if e.get("front") is not False and e["w"] > 1 and e["h"] > 1])
                if el is None:
                    if s.front_window() != self.win:  # full screen, or moved: look for it again
                        await self._unmark()
                        self.win = s.front_window()
                        found = await self.find(target)
                        if found is None:
                            continue
                        el, box = found
                    if el is None:
                        await self._mark(box, say)
                        continue
                field, was = el.get("role") in FIELDS, str(el.get("value") or "")
                now = was
            here = _nearest(el, els)
            if here is None:
                missing += 1
                gone_t = gone_t if missing > 1 else time.monotonic()
                if missing >= 2 and s.front_window() != self.win and time.monotonic() - gone_t < RESIZE_S:
                    await self._unmark()  # going full screen takes the buttons away for a moment
                    continue
                if missing >= 2:
                    return "it is no longer there: the screen went on"
                continue
            if missing:
                missing, self.win = 0, s.front_window()
            value = str(here.get("value") or "")
            if value != now:
                now, typed_t = value, time.monotonic()
            if now != was and (not field or time.monotonic() - typed_t >= TYPED_S):
                return f"it is now {now[:60]!r}" if now else "they changed it"
            el = here
            await self._mark([here["x"], here["y"], here["w"], here["h"]], say)
        return None
