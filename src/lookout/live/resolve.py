"""Resolve a spoken target ("the search field", "the second result") to a point.

Order, cheapest first:
1. the accessibility tree from the client (zero model cost, a few ms);
2. a vision model on the newest frame (the chat model).

The live model never sends raw coordinates it is unsure of: it names the
target and this module finds it.
"""
from __future__ import annotations

import asyncio
import re
import time
from io import BytesIO
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from PIL import Image

from ..providers.base import Message
from ..types import Frame

TEXT_ROLES = {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"}
BUTTON_ROLES = {"AXButton", "AXMenuButton", "AXPopUpButton", "AXLink", "AXCheckBox", "AXRadioButton", "AXTab", "AXMenuItem"}
ROLE_WORDS: dict[str, set[str]] = {
    "field": TEXT_ROLES,
    "box": TEXT_ROLES,
    "input": TEXT_ROLES,
    "textbox": TEXT_ROLES,
    "searchbox": TEXT_ROLES,
    "bar": TEXT_ROLES,
    "button": BUTTON_ROLES,
    "link": {"AXLink"},
    "checkbox": {"AXCheckBox"},
    "tab": {"AXTab", "AXRadioButton"},
    "menubar": {"AXMenuBarItem"},
    "menu": {"AXMenuItem", "AXMenuButton", "AXPopUpButton", "AXMenuBarItem"},
}
ORDINALS = {
    "first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4,
    "fifth": 5, "5th": 5, "sixth": 6, "6th": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
    "last": -1,
}
STOP = {"the", "a", "an", "on", "in", "of", "to", "at", "for", "please", "that", "this", "it", "one", "item", "element", "named", "called", "labeled", "with", "list", "page", "screen", "window", "click", "open", "press", "tap"}
INTERACTIVE = TEXT_ROLES | BUTTON_ROLES | {"AXCell", "AXRow", "AXMenuBarItem", "AXDisclosureTriangle", "AXImage", "AXStaticText"}


def words(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        out.append(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w)
    return out


@dataclass
class Found:
    x: int
    y: int
    label: str
    via: str  # "ax" | "picture"
    ms: float
    score: float = 1.0
    role: str = ""
    h: int = 0  # of the window, when it stands for one
    box: tuple[int, int, int, int] | None = None  # x, y, w, h, when known

    def as_dict(self) -> dict[str, Any]:
        return {"x": self.x, "y": self.y, "label": self.label, "via": self.via, "ms": round(self.ms, 1)}


def candidate_text(c: dict) -> str:
    return " ".join(str(c.get(k) or "") for k in ("title", "label", "placeholder", "id", "value"))


def describe(c: dict) -> str:
    name = next((c[k] for k in ("title", "label", "placeholder", "value", "id") if c.get(k)), "")
    return f"{c.get('role', '')} '{name}'".strip()


def score_candidate(target_words: list[str], roles: set[str] | None, c: dict) -> float:
    cw = set(words(candidate_text(c)))
    if not target_words:
        s = 0.6 if roles else 0.0
    else:
        hit = sum(1 for w in target_words if w in cw or any(x.startswith(w) or len(x) > 3 and w.startswith(x) for x in cw if len(x) > 2))  # "allow" is not "All iCloud"
        s = hit / len(target_words)
    role = c.get("role", "")
    if roles:
        s = s + 0.3 if role in roles else s * 0.5
    if role == "AXStaticText":
        s *= 0.8
    elif role not in INTERACTIVE:
        s *= 0.6
    if c.get("w", 1) <= 0 or c.get("h", 1) <= 0:
        s = 0.0
    return min(s, 1.0)


_WHERE = re.compile(r"\s+(?:in|on|at|from|under|inside|of)\s+(?:the|this|that|my)\s+.*$", re.I)
_ROLE_END = re.compile(r"\s+(?:button|field|box|link|tab|menubar|menu bar|menu|checkbox|item|row|icon|option|page|folder)$", re.I)


def match_name(target: str, candidates: list[dict]) -> dict | None:
    """The element called exactly this. Names come before word matching: "Menu Bar"
    is a page in Settings, not some menu button."""
    t = " ".join(target.lower().split()).removeprefix("the ")
    short = _WHERE.sub("", t)
    for name in dict.fromkeys((t, _ROLE_END.sub("", t), short, _ROLE_END.sub("", short))):
        same = [c for c in candidates if c.get("w", 1) > 0 and c.get("h", 1) > 0
                and any(" ".join(str(c.get(k) or "").lower().split()) == name for k in ("title", "label", "placeholder", "value"))]
        if same:
            wanted = {r for w in words(target) for r in ROLE_WORDS.get(w, ())}
            return max(same, key=lambda c: (c.get("role") in wanted, c.get("role") in TEXT_ROLES | BUTTON_ROLES | {"AXRow"}))
    return None


def match_ax(target: str, candidates: list[dict], threshold: float = 0.6) -> tuple[dict, float] | None:
    """Best AX candidate for a description, with ordinals ("second result")."""
    if exact := match_name(target, candidates):
        return exact, 1.0
    toks = words(_WHERE.sub("", target)) or words(target)  # "the clip in the Media Pool" is not the Media Pool button
    ordinal = next((ORDINALS[t] for t in toks if t in ORDINALS), None)
    roles: set[str] | None = None
    for t in toks:
        if t in ROLE_WORDS:
            roles = (roles or set()) | ROLE_WORDS[t]
    content = [t for t in toks if t not in STOP and t not in ORDINALS and t not in ROLE_WORDS]
    scored = [(score_candidate(content, roles, c), c) for c in candidates]
    scored = [(s, c) for s, c in scored if s > 0]
    if not scored:
        return None
    best = max(s for s, _ in scored)
    if best < threshold:
        return None
    if ordinal is None:
        s, c = max(scored, key=lambda sc: (sc[0], -sc[1].get("y", 0)))
        return c, s
    # Ordinals: among good matches, keep the most common role (rows of
    # results rather than the heading that also says "results"), then count
    # in reading order.
    group = [(s, c) for s, c in scored if s >= best - 0.15]
    counts: dict[str, int] = {}
    for _, c in group:
        counts[c.get("role", "")] = counts.get(c.get("role", ""), 0) + 1
    role = max(counts, key=lambda r: (counts[r], r in INTERACTIVE and r != "AXStaticText"))
    group = sorted((c for _, c in group if c.get("role", "") == role), key=lambda c: (round(c.get("y", 0) / 8), c.get("x", 0)))
    if not group:
        return None
    i = len(group) - 1 if ordinal == -1 else ordinal - 1
    if i >= len(group):
        return None
    return group[i], best


class ProviderGrounder:
    """Ask a vision model for one `click X Y` line on the newest frame.
    """

    def __init__(self, spec: str, config):
        from ..providers import get_provider

        self.spec = spec
        self.provider = get_provider(spec, config)
        self.name = spec
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0

    async def locate(self, target: str, frame: Frame) -> tuple[int, int] | None:
        from ..commands import GRID, NORM1000, coordinate_space

        grid = coordinate_space(self.provider) == NORM1000  # e.g. Gemini models point on a 0-1000 grid
        units = (f"on a 0-{GRID} grid (0 0 top-left, {GRID} {GRID} bottom-right)" if grid
                 else f"in screenshot pixels (the screenshot is {frame.width}x{frame.height})")
        prompt = (
            f'Where is "{target}" on this screenshot? Reply with one line `click X Y`: its center {units}. '
            "It may be a button, a list row, an icon or a link. Only if nothing like it is there, reply `none`."
        )
        msgs = [Message("system", "You are a GUI grounding model. Output one command line only."), Message("user", prompt)]
        text = ""
        self.calls += 1
        async for chunk in self.provider.stream(msgs, images=[frame], max_tokens=60):
            text += chunk
        t = getattr(self.provider, "timing", None)
        self.input_tokens += getattr(t, "input_tokens", 0) or 0
        self.output_tokens += getattr(t, "output_tokens", 0) or 0
        # Qwen writes "click 84 652" or "click [84, 652]", as it likes.
        m = re.search(r"(\d+(?:\.\d+)?)\D+?(\d+(?:\.\d+)?)", text)
        if m:
            x, y = float(m[1]), float(m[2])
            if grid:
                x, y = x * frame.width / GRID, y * frame.height / GRID
            if 0 <= x <= frame.width and 0 <= y <= frame.height:
                return min(int(x), frame.width - 1), min(int(y), frame.height - 1)
        return None


AxQuery = Callable[[], Awaitable[list[dict] | None]]


class Resolver:
    """The accessibility list first (free, milliseconds), then the picture."""

    def __init__(self, ax_query: AxQuery | None, grounder: ProviderGrounder | None, frame: Callable[[], Frame | None],
                 window: Callable[[], list[int] | None] = lambda: None):
        self.ax_query = ax_query
        self.grounder = grounder
        self.frame = frame
        self.window = window  # the front window in frame pixels: where to look on the picture
        self.stats = {"ax": 0, "grounder": 0, "miss": 0}

    async def _picture(self, target: str) -> tuple[int, int] | None:
        frame = self.frame()
        if self.grounder is None or frame is None:
            return None
        part, x0, y0, scale = crop(frame, self.window())
        try:
            pt = await asyncio.wait_for(self.grounder.locate(target, part), 8)
        except Exception:
            return None
        return (round(x0 + pt[0] / scale), round(y0 + pt[1] / scale)) if pt else None

    async def find(self, target: str, *, wait_s: float = 1.5) -> Found | None:
        """The picture is asked as soon as the list has no match; the list is asked
        again meanwhile, because the element may be about to appear."""
        t0 = time.perf_counter()
        picture: asyncio.Task | None = None
        try:
            while True:
                cands = await self.ax_query() if self.ax_query is not None else None
                if cands and (m := match_ax(target, cands)):
                    c, score = m
                    self.stats["ax"] += 1
                    return Found(int(c["x"] + c["w"] / 2), int(c["y"] + c["h"] / 2), describe(c), "ax",
                                 (time.perf_counter() - t0) * 1000, score, c.get("role", ""))
                if picture is None:
                    picture = asyncio.create_task(self._picture(target))
                await asyncio.wait({picture}, timeout=0.25)
                if picture.done():
                    if pt := picture.result():
                        self.stats["grounder"] += 1
                        return Found(pt[0], pt[1], target, "picture", (time.perf_counter() - t0) * 1000, 0.7)
                    if time.perf_counter() - t0 >= wait_s:
                        self.stats["miss"] += 1
                        return None
                    await asyncio.sleep(0.2)
        finally:
            if picture is not None and not picture.done():
                picture.cancel()


def crop(frame: Frame, box: list[int] | None) -> tuple[Frame, int, int, float]:
    """The part of the frame inside `box`, small windows enlarged: (frame, x0, y0, scale).
    Another app's window behind has its own "Search"; it must not be in the picture."""
    if not box or len(box) != 4:
        return frame, 0, 0, 1.0
    x0, y0 = max(0, box[0]), max(0, box[1])
    x1, y1 = min(frame.width, box[0] + box[2]), min(frame.height, box[1] + box[3])
    if x1 - x0 < 60 or y1 - y0 < 60 or (x1 - x0) * (y1 - y0) > 0.9 * frame.width * frame.height:
        return frame, 0, 0, 1.0
    scale = min(2.0, max(1.0, 1100 / max(x1 - x0, y1 - y0)))
    with Image.open(BytesIO(frame.jpeg)) as im:
        part = im.convert("RGB").crop((x0, y0, x1, y1))
    if scale > 1:
        part = part.resize((round(part.width * scale), round(part.height * scale)), Image.LANCZOS)
    buf = BytesIO()
    part.save(buf, "JPEG", quality=85)
    return Frame(buf.getvalue(), part.width, part.height, frame.t), x0, y0, scale
