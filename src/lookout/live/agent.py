"""The always-on live session: one realtime model hears the user and watches
the screen; its function calls become Tandem line commands.

    mic PCM ──────────────┐
    screen frames (≤fps) ─┼─> LiveBackend (Gemini Live / OpenAI Realtime / Qwen)
                          │         │ tool calls          │ transcripts, audio
                          │         v                     v
                          │   act / find / check / say / task   -> client bubble, speaker
                          │     │      │      │            └─ delegate -> planner loop
                          │     │      │      └─ Decider (Decisions API)
                          │     │      └─ Resolver: AX tree -> grounding model
                          │     └─ Session.live_act -> safety gate -> computer.commands
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from collections import Counter
import sys
import time
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any

from PIL import Image, ImageChops, ImageStat

from ..commands import POINTER, Command, Rejected, parse_line, quote
from ..decide.base import Question
from ..types import Frame
from .base import LiveBackend, LiveEvent, Usage
from .memory import clean_terminal, plain_title
from . import prefs, search, shell
from .guide import SAME, Guide, changed_outside
from .instant import instant, named, twice
from .sketch import Sketches, asked
from ..config import current
from .prompts import ACT_PROMPT, ACT_TOOLS, WATCH_PROMPT, WATCH_TOOLS, told  # noqa: F401
from .resolve import Found, Resolver, describe, match_name

# Replies are shown in full; this only guards against a runaway model.
REPLY_MAX = 12000
WATCH_ONLY_TOOLS = frozenset(t.name for t in WATCH_TOOLS)
ACT_TOOL_NAMES = frozenset(t.name for t in ACT_TOOLS)


def _trace(msg: str) -> None:
    if os.environ.get("LOOKOUT_STUDIO_TRACE"):
        print(f"live agent: {msg}", file=sys.stderr, flush=True)


def user_idle_s() -> float:
    """Seconds since the user last touched the keyboard or mouse (this Mac)."""
    try:
        import ctypes
        import ctypes.util
        cg = ctypes.CDLL(ctypes.util.find_library("ApplicationServices"))
        f = cg.CGEventSourceSecondsSinceLastEventType
        f.restype, f.argtypes = ctypes.c_double, [ctypes.c_int32, ctypes.c_uint32]
        return float(f(1, 0xFFFFFFFF))  # HID state, any input
    except Exception:
        return 1e9


def _title(where: str) -> str:
    """A window title without the spinner glyphs agents animate in it (✳ ⠂ ⠐ ...)."""
    return " ".join(re.sub(r"[^\w.]+", " ", where).split()).lower()


# watch_agent: Tandem prompts a coding agent for the user and waits for it.
AGENT_SCREEN = re.compile(r"esc to interrupt|\? for shortcuts|shift\+tab to cycle|Claude Code|OpenAI Codex|accept edits", re.I)
AGENT_APPS = re.compile(r"^(Claude|Codex|ChatGPT)$", re.I)
PRESS_ENTER = re.compile(r"\s*(press|key)\s+(enter|return)\b", re.I)
AGENT_BUSY = re.compile(r"esc to interrupt", re.I)  # Claude Code and Codex while working; "esc to cancel" is a question waiting for input
WATCH_ROUNDS = 8         # replies to the agent per goal before handing back to the user
WATCH_FIRST_S = 4.0      # after submitting, before the first look
WATCH_POLL_S = 1.5
WATCH_STILL_S = 4.0      # a terminal agent is done when its text has not changed this long
WATCH_STILL_APP_S = 8.0  # an app (Claude, Codex) when its screen has not moved this long
WATCH_MAX_S = 30 * 60
# While answering a watch note these act in the agent's window, not wherever the user is.
AGENT_WINDOW_TOOLS = frozenset({"write", "edit", "submit", "act", "place_cursor", "focus_field"})
USER_IDLE_S = 1.5        # switch windows only once the user has not typed or clicked this long
USER_IDLE_MAX_S = 20.0   # but do not wait longer than this
BROWSERS = {"com.google.chrome": "Google Chrome", "com.apple.safari": "Safari", "org.mozilla.firefox": "Firefox",
            "company.thebrowser.browser": "Arc", "com.microsoft.edgemac": "Microsoft Edge", "com.brave.browser": "Brave Browser"}
_BROWSER_WORDS = re.compile(r"^\s*(?:the\s+|my\s+)?(?:web\s*)?browser\s*$|^\s*(?:浏览器|網頁瀏覽器|瀏覽器)\s*$", re.I)


def default_browser() -> str | None:
    """The app macOS opens https links with, e.g. "Google Chrome"."""
    import plistlib
    from pathlib import Path
    path = Path.home() / "Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist"
    try:
        handlers = plistlib.loads(path.read_bytes()).get("LSHandlers", [])
    except Exception:
        return None
    for h in handlers:
        if h.get("LSHandlerURLScheme") == "https":
            return BROWSERS.get(str(h.get("LSHandlerRoleAll", "")).lower())
    return "Safari"


def machine_notes() -> str:
    b = default_browser()
    return f"\n\nThe user's web browser is {b}: when they say \"browser\" or \"web browser\", use {b}." if b else ""


# Words that count as the user asking for Return. The model cannot press it
# on its own: submit runs only when the user's own words this turn match.
_SUBMIT_ASK = re.compile(
    r"\b(?:(?:press|hit|tap|push)(?:\s+the)?\s+(?:enter|return)"
    r"|(?:enter|return)\s+(?:key|it|that)"
    r"|send\s+(?:it|that|this|them|the\s+\w+|my\s+\w+)\b(?!\s+to\b)|^\W*send(?=\W*$)|go\s+ahead\s+and\s+send"
    r"|submit(?:\s+(?:it|that|this|the\s+\w+))?"
    r"|run\s+(?:it|that|this|the\s+(?:command|script|prompt))"
    r"|execute\s+(?:it|that|this|the\s+command))\b",
    re.I,
)
_SUBMIT_NOT = re.compile(r"\b(?:don'?t|do\s+not|not\s+yet|never|without|no\s+need\s+to|before\s+you)\W+(?:\w+\W+){0,3}$", re.I)


# Buttons whose click cannot be taken back. Clicking one needs the user's own
# words this turn to ask for it: a vague or mis-heard line ("mm-hmm, ruech mal")
# once made the model click Send and then Confirm for a request from minutes before.
_CONSEQUENTIAL = {
    "send": r"send|发送|發送|发出",
    "submit": r"submit|提交",
    "confirm": r"confirm|确认|確認|确定|確定",
    "delete": r"delete|remove|erase|move to (?:the )?(?:trash|bin)|删除|刪除|移除",
    "buy": r"buy|purchase|order|checkout|check out|购买|購買|下单|下單",
    "pay": r"pay|付款|支付",
    "post": r"post(?!s\b)|publish|tweet|发布|發佈|發布|发帖",
    "empty": r"empty (?:the )?(?:trash|bin)|清空|清倒",
    "unsubscribe": r"unsubscribe|退订|取消訂閱",
    "reset": r"reset|uninstall|format disk|还原|重置|卸载|解除安裝",
    "sign out": r"sign out|log ?out|登出|退出登录",
}


def consequential(label: str) -> str | None:
    for word, pat in _CONSEQUENTIAL.items():
        if re.search(rf"(?<![a-z])(?:{pat})", label, re.I):
            return word
    return None


def asked_for(word: str, text: str) -> bool:
    return bool(re.search(rf"(?<![a-z])(?:{_CONSEQUENTIAL[word]})", text, re.I)) or (
        word in ("send", "submit") and asks_to_submit(text))


def asks_to_submit(text: str) -> bool:
    """True when the user's words explicitly ask to press Return / send / run."""
    t = " ".join(text.split())
    for m in _SUBMIT_ASK.finditer(t):
        if not _SUBMIT_NOT.search(t[: m.start()]):
            return True
    return False

FIELDS = {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"}
ONLY_FOCUSED = "[the cursor is in it, nothing is typed yet: if they gave you text for it, call act again now to type it]"
PAGE_END = re.compile(r"(?:the )?(bottom|end|top|start)(?: of (?:the |this )?\w+)?", re.I)
OPENS_A_LIST = {"AXMenuItem", "AXPopUpButton", "AXMenuButton", "AXMenuBarItem", "AXComboBox"}
CLICK_WORDS = re.compile(r"\b(?:click|press|tap|hit|select)\b|[点點按]", re.I)
REF = re.compile(r'@(?:"([^"]+)"|\'([^\']+)\'|(t\d+)\b)')
RAW_TOLERANCE_PX = 16
ITEM_ROLES = {"AXTextField": "field", "AXTextArea": "field", "AXSearchField": "field", "AXComboBox": "field", "AXButton": "button",
              "AXMenuButton": "menu", "AXPopUpButton": "menu", "AXCheckBox": "checkbox", "AXLink": "link", "AXRow": "row",
              "AXRadioButton": "tab", "AXTab": "tab", "AXMenuItem": "item", "AXMenuBarItem": "menubar", "AXStaticText": "text"}
ITEM_ORDER = ["field", "item", "menubar", "button", "menu", "checkbox", "row", "tab", "link", "text"]  # what stays when there are too many
ITEMS_MAX = 90
SCROLL_NOTCHES = 30     # up to this the model means "a bit more", not pixels
SCROLL_PAGES = 15
KEEP_NOTES = 1000
SETTLE_LEAST_S = 0.4    # captures come every 0.25 s
SETTLE_STILL_S = 0.3
SETTLE_NOTHING_S = 0.9
SETTLE_MAX_S = 1.6


@dataclass
class LiveMetrics:
    started_t: float = 0.0
    frames_sent: int = 0
    frames_skipped: int = 0
    crops_sent: int = 0
    audio_s: float = 0.0
    tool_calls: list[dict] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    decisions: int = 0
    decision_tokens: int = 0
    interrupts: int = 0
    errors: list[str] = field(default_factory=list)
    speech_events: list[tuple[float, bool]] = field(default_factory=list)


def voiced(pcm: bytes, threshold: float = 0.01) -> bool:
    """Cheap energy check on PCM16LE (RMS over full scale)."""
    import array
    import math

    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2][:4800])  # first 100 ms is plenty
    if not a:
        return False
    return math.sqrt(sum(x * x for x in a[::4]) / len(a[::4])) / 32768 > threshold


def diff_box(prev: Image.Image | None, cur: Image.Image, threshold: int = 24) -> tuple[float, tuple[int, int, int, int] | None]:
    """(changed fraction 0..1, bounding box in `cur` pixels) between frames."""
    if prev is None or prev.size != cur.size:
        return 1.0, (0, 0, cur.width, cur.height)
    w = 160
    h = max(1, round(cur.height * w / cur.width))
    a = prev.convert("L").resize((w, h))
    b = cur.convert("L").resize((w, h))
    d = ImageChops.difference(a, b).point(lambda v: 255 if v > threshold else 0)
    box = d.getbbox()
    if box is None:
        return 0.0, None
    sx, sy = cur.width / w, cur.height / h
    full = (int(box[0] * sx), int(box[1] * sy), int(box[2] * sx) + 1, int(box[3] * sy) + 1)
    frac = (box[2] - box[0]) * (box[3] - box[1]) / (w * h)
    return frac, full


class LiveAgent:
    def __init__(
        self,
        session,
        backend: LiveBackend,
        resolver: Resolver,
        decider,
        *,
        crop_below: float = 0.3,
        keepalive_s: float = 60.0,
        idle_gap_s: float = 3.0,
        busy_hold_s: float = 4.0,
    ):
        self.s = session
        self.backend = backend
        self.resolver = resolver
        self.decider = decider
        self.crop_below = crop_below
        self.keepalive_s = keepalive_s
        # Frame pacing (LiveKit-style): the backend's max fps while the user
        # speaks or the agent acts, one frame per `idle_gap_s` otherwise.
        self.idle_gap_s = idle_gap_s
        self.busy_hold_s = busy_hold_s
        self.last_voice_t = -1e9
        self.last_tool_t = -1e9
        self.trace: list[dict[str, Any]] = []
        self.metrics = LiveMetrics()
        self.refs: dict[str, Found] = {}
        self.named: dict[str, Found] = {}  # what the model was last told it can use
        self.tasks: set[asyncio.Task] = set()
        self.loops: list[asyncio.Task] = []
        self.audio_q: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=500)
        self.act_lock = asyncio.Lock()
        self.last_act_t: float | None = None
        self.step_t = 0.0    # when the last command went out
        self.listed_t = 0.0  # when the numbered list was made
        self.agent_text = ""
        self.user_text = ""
        self.new_words = True  # the next words start a new request
        self.turn = 0  # counts user requests; one submit per request
        self.submitted_turn = -1
        self.closed = False
        self.guide = Guide(self)
        self.sketch = Sketches(self)
        self.said_drawing = False
        self.guided_note = False         # this turn answers "step done", not the user
        self.watcher: asyncio.Task | None = None  # watch_agent: waits for a coding agent to finish
        self.watch_goal = ""
        self.watch_round = 0
        self.watch_name = ""             # "Claude" while the app shows the watching pill
        self.watch_in: tuple[str, str] = ("", "")  # app and window title of the agent
        self.watch_log = None            # its session log (agents.Session), once known
        self.sent = ""                   # the last text written, to find that log
        self.note_turn = -1              # the turn that answers a watch note
        self.came_from: tuple[str, str] | None = None  # where the user was before Tandem went to the agent
        # act, find and check only exist while the menu's "Computer use" is on.
        self.can_act = bool(getattr(backend, "can_act", False))

    # ---------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        if hasattr(self.backend, "context") and hasattr(self.s, "text_context"):
            self.backend.context = self.s.text_context  # the user's text, read each turn
        if hasattr(self.backend, "items"):
            self.backend.newest, self.backend.settle, self.backend.window = self.s.ring.newest, self.settle, self.s.front_window
            if "ax.query" in getattr(self.s, "capabilities", ()):
                self.backend.items = self.items
        if hasattr(self.backend, "divert"):
            self.backend.divert, self.backend.drawing = self.sketch.divert, lambda: self.sketch.on
        if hasattr(self.backend, "instant"):
            self.backend.instant, self.backend.twice = self.instant, self.twice
        prompt, tools = told(current(), self.can_act)
        await self.backend.connect(prompt + machine_notes(), tools)
        self.metrics.started_t = self.s.clock.now()
        self.loops = [
            asyncio.create_task(self._events()),
            asyncio.create_task(self._frames()),
            asyncio.create_task(self._audio()),
        ]

    async def close(self) -> None:
        self.closed = True
        self.cancel_tools()
        if self.watcher is not None:
            self.watcher.cancel()
        self.guide._cancel()
        await self.sketch.close()
        for t in self.loops:
            t.cancel()
        await asyncio.gather(*self.loops, return_exceptions=True)
        await self.backend.close()

    def cancel_tools(self) -> None:
        for t in list(self.tasks):
            t.cancel()

    def feed_audio(self, pcm: bytes) -> None:
        """Client mic PCM16 24 kHz. Never blocks the receive loop."""
        try:
            self.audio_q.put_nowait(pcm)
        except asyncio.QueueFull:
            pass

    # ------------------------------------------------------------------- pumps
    async def _audio(self) -> None:
        while True:
            pcm = await self.audio_q.get()
            if pcm is None:
                return
            self.metrics.audio_s += len(pcm) / 2 / 24000
            if voiced(pcm):
                self.last_voice_t = self.s.clock.now()
            await self.backend.send_audio(pcm, 24000)

    def frame_gap(self) -> float:
        """Seconds between frames right now (see __init__)."""
        now = self.s.clock.now()
        busy = now - self.last_voice_t < 1.0 or now - self.last_tool_t < self.busy_hold_s or bool(self.tasks)
        fast = 1.0 / max(0.05, self.backend.max_fps)
        return fast if busy else max(fast, self.idle_gap_s)

    async def _frames(self) -> None:
        """Change-gated frames at <= the backend's fps (paced by activity);
        crops of small changes for backends that bill each image separately."""
        ring = self.s.ring
        last_seq, last_sent, prev = 0, -1e9, None
        while True:
            f = await ring.wait_for(lambda f: f.seq > last_seq, timeout=5)
            if f is None:
                f = ring.newest()
                idle = getattr(self.backend, "idle_s", 0.0)
                if f is not None and prev is not None and idle > self.keepalive_s:
                    await self.backend.send_frame(f)  # keeps the 120 s idle timer away
                continue
            # Wait out the gap, but wake early when the user starts talking.
            while (wait := self.frame_gap() - (time.monotonic() - last_sent)) > 0:
                await asyncio.sleep(min(wait, 0.1))
            f = ring.newest()
            last_seq = f.seq
            try:
                with Image.open(BytesIO(f.jpeg)) as im:
                    img = im.convert("RGB")
            except Exception:
                continue
            frac, box = diff_box(prev, img)
            if box is None:
                self.metrics.frames_skipped += 1
                continue
            send, note = f, ""
            if self.backend.prefers_crops and prev is not None and frac < self.crop_below:
                send, note = self._crop(f, img, box)
                self.metrics.crops_sent += 1
            if await self.backend.send_frame(send, note):
                self.metrics.frames_sent += 1
                last_sent = time.monotonic()
                prev = img

    def _crop(self, f: Frame, img: Image.Image, box) -> tuple[Frame, str]:
        x0, y0, x1, y1 = box
        pad = 24
        x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
        x1, y1 = min(img.width, x1 + pad), min(img.height, y1 + pad)
        buf = BytesIO()
        img.crop((x0, y0, x1, y1)).save(buf, "JPEG", quality=75)
        note = f"Screen update: only the region x={x0} y={y0} w={x1 - x0} h={y1 - y0} of the {img.width}x{img.height} screen changed; this image is that region."
        return Frame(buf.getvalue(), x1 - x0, y1 - y0, f.t, seq=f.seq, meta=dict(f.meta, crop=[x0, y0, x1 - x0, y1 - y0])), note

    async def _events(self) -> None:
        async for ev in self.backend.events():
            try:
                await self._on_event(ev)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.metrics.errors.append(f"{type(exc).__name__}: {exc}"[:200])
            if ev.kind == "closed":
                await self.s.emit("live.state", on=False, provider=self.backend.name, error="live session closed")
                return

    async def _on_event(self, ev: LiveEvent) -> None:
        s = self.s
        if ev.kind == "tool_call":
            t = asyncio.create_task(self._tool(ev))
            self.tasks.add(t)
            t.add_done_callback(self.tasks.discard)
        elif ev.kind == "transcript_in":
            self.user_text = ev.text if ev.final or self.new_words else self.user_text + ev.text
            self.new_words = ev.final
            if ev.final:
                self.turn += 1
                self.guided_note = False
                self.guide.heard(ev.text)
            self.trace.append({"t": round(s.clock.now(), 3), "user": self.user_text[-200:]})
            await s.emit("live.transcript", role="user", text=self.user_text[-400:], final=ev.final)
        elif ev.kind == "transcript_out":
            self.agent_text += ev.text
            await s.emit("live.transcript", role="agent", text=self.agent_text[-REPLY_MAX:], final=False, **self._drawn(ev.drawn))
        elif ev.kind == "activity":
            self.metrics.speech_events.append((s.clock.now(), ev.active))
            self.trace.append({"t": round(s.clock.now(), 3), "vad": "start" if ev.active else "end"})
            if ev.active:
                self.new_words = True  # until they are known, the job in hand still goes by the last ones
                self.sketch.listen()
            for kept in (self.trace, self.metrics.speech_events, self.metrics.tool_calls, self.metrics.errors):
                del kept[:-KEEP_NOTES]  # it may stay open for weeks
            await s.emit("live.activity", who="user", active=ev.active)
        elif ev.kind == "interrupted":
            self.metrics.interrupts += 1
            self.agent_text = ""  # what was cut off is not the start of the next reply
            await s.emit("live.activity", who="agent", active=False, interrupted=True)
        elif ev.kind == "awake":  # "Listening", or the wake word is needed first
            await s.emit("live.awake", on=ev.active)
        elif ev.kind == "hint":  # a short tip the app shows and hides by itself
            await s.emit("live.hint", text=ev.text)
        elif ev.kind == "turn_complete":
            if self.agent_text.strip():
                self.trace.append({"t": round(s.clock.now(), 3), "agent": self.agent_text[-200:]})
                await s.emit("live.transcript", role="agent", text=self.agent_text[-REPLY_MAX:], final=True, **self._drawn())
                # The app shows `say` in the reply card; text is the reply, shown in full.
                if not self.said_drawing:
                    await s.emit("say", text=self.agent_text.strip()[:REPLY_MAX])
            self.agent_text = ""
            self.said_drawing = False
            if self.watch_name and (self.watcher is None or self.watcher.done()):
                await self._pill("")  # answered the note without watching on
        elif ev.kind == "usage" and ev.usage:
            self.metrics.usage.add(ev.usage)
        elif ev.kind == "error":
            self.metrics.errors.append(ev.text[:200])

    def _drawn(self, now: bool = False) -> dict[str, bool]:
        """Words said in a drawing go to the history, not to the bubble as well."""
        self.said_drawing = self.said_drawing or now
        return {"drawn": True} if self.said_drawing else {}

    # ------------------------------------------------------------------- tools
    async def _tool(self, ev: LiveEvent) -> None:
        t0 = self.s.clock.now()
        self.last_tool_t = t0
        handlers = {"act": self.tool_act, "find": self.tool_find, "check": self.tool_check, "point": self.tool_point,
                    "write": self.tool_write, "edit": self.tool_edit, "open_app": self.tool_open_app, "quit_app": self.tool_quit_app, "undo": self.tool_undo,
                    "place_cursor": self.tool_place_cursor, "focus": self.tool_focus, "focus_field": self.tool_focus_field, "submit": self.tool_submit,
                    "search_files": self.tool_search_files, "show_file": self.tool_show_file, "web_search": self.tool_web_search, "search_notes": self.tool_search_notes, "shell": self.tool_shell,
                    "watch_agent": self.tool_watch_agent, "guide": self.tool_guide, "explain": self.tool_explain, "remember": self.tool_remember}
        allowed = WATCH_ONLY_TOOLS | ACT_TOOL_NAMES if self.can_act else WATCH_ONLY_TOOLS
        handlers = {k: v for k, v in handlers.items() if k in allowed}
        handler = handlers.get(ev.name)
        if ev.name == "act" and self.guide.on:
            await self.guide.stop()  # "just do it for me"
        try:
            lost = await self._to_agent() if ev.name in AGENT_WINDOW_TOOLS and self.turn == self.note_turn else ""
            if lost:
                result = {"ok": False, "error": lost, "next": "Do not try again; tell the user what the agent said and that you could not reach its window."}
            else:
                result = await handler(**ev.args) if handler else {"ok": False, "error": f"unknown tool {ev.name}"}
        except asyncio.CancelledError:
            result = {"ok": False, "error": "stopped by the user"}
            await self._reply(ev, result)
            raise
        except TypeError as exc:
            result = {"ok": False, "error": f"bad arguments: {exc}"[:200]}
        except Exception as exc:
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
        done = self.s.clock.now()
        self.last_tool_t = done
        self.metrics.tool_calls.append({"t": t0, "done_t": done, "name": ev.name, "args": ev.args, "ok": bool(result.get("ok", True))})
        self.trace.append({"t": round(t0, 3), "ms": round((done - t0) * 1000), "tool": ev.name, "args": ev.args, "result": result})
        _trace(f"tool {ev.name} {json.dumps(ev.args, ensure_ascii=False)[:200]} -> {json.dumps(result, ensure_ascii=False, default=str)[:200]}")
        if ev.name in ("submit", "act") and result.get("ok"):
            await self._auto_watch(ev, result)
            await self._back_to_user()
        await self._reply(ev, result)

    async def _auto_watch(self, ev: LiveEvent, result: dict) -> None:
        """Tandem just pressed Enter: if that went to a coding agent, watch it
        without waiting for the model to remember watch_agent."""
        if ev.name == "act" and not any(PRESS_ENTER.match(str(ln)) for ln in ev.args.get("lines") or []):
            return
        if getattr(self, "watcher", None) is not None and not self.watcher.done():
            return
        try:
            where, _busy, state = await self.agent_state()
        except Exception:
            return
        app = where.split(" - ")[0]
        if not (AGENT_APPS.match(app) or (isinstance(state, str) and AGENT_SCREEN.search(state[-1500:]))):
            return
        goal = self.watch_goal or (self.user_text or "").strip()[:500] or "finish what was asked"
        out = await self.tool_watch_agent(goal)
        result.pop("next", None)
        result["watching"] = bool(out.get("ok"))
        if out.get("ok"):
            result["next"] = "Tandem now watches the agent and sends you a note when it stops. Tell the user in a few words."

    async def _reply(self, ev: LiveEvent, result: dict) -> None:
        try:
            await self.backend.send_tool_result(ev.call_id, ev.name, result)
        except Exception as exc:
            self.metrics.errors.append(f"tool reply: {exc}"[:200])

    def _ref(self, found: Found) -> str:
        key = f"t{len(self.refs) + 1}"
        self.refs[key] = found
        return key

    async def items(self) -> str:
        """The front window's buttons, fields, links and rows by name. Names, not
        numbers: Qwen4 pressed the right calculator keys in 16 of 16 sums by name and
        in 3 of 16 by number."""
        els = self.listed = await self.s.ax_query() or []
        wins = [*self.s.front_windows, *self.s.front_menus]
        self.refs, self.named = {}, {}
        self.listed_t = self.s.clock.now()
        rows, texts, in_row, seen, tabs = [], [], [], set(), 0
        for e in els:
            kind = ITEM_ROLES.get(e.get("role", ""))
            x, y = e["x"] + e["w"] / 2, e["y"] + e["h"] / 2
            if e.get("front") is False:  # a window of the app behind the one in use
                continue
            if kind is None or e["w"] < 5 or e["h"] < 5 or e["role"] != "AXMenuBarItem" and not any(w[0] <= x <= w[0] + w[2] and w[1] <= y <= w[1] + w[3] for w in wins):
                continue
            name = " ".join(next((str(e[k]) for k in ("title", "label", "placeholder", "value") if e.get(k)), "").split())[:48]
            tabs += kind == "tab"
            if not name or (kind, name, e["y"] // 6) in seen or (kind == "tab" and tabs > 25):
                continue
            seen.add((kind, name, e["y"] // 6))
            if kind == "row":
                in_row.append((name, e["y"], e["y"] + e["h"]))
            elif kind in ("field", "text") and any(name == n and top <= y <= end for n, top, end in in_row):
                continue  # the row's own name
            if kind == "text":
                texts.append((name, x, y))
                continue
            value = str(e.get("value") or "")[:30] if kind in ("field", "checkbox", "menu") else ""
            if kind == "checkbox":
                value = {"0": "off", "1": "on"}.get(value, value)
            f = Found(int(x), int(y), describe(e), "ax", 0.0, 1.0, e["role"], box=(e["x"], e["y"], e["w"], e["h"]))
            rows.append((ITEM_ORDER.index(kind), f, kind, name, (f" = {value}" if value and value != name else "") + (" (greyed out)" if e.get("off") and kind in ("button", "menu") else "")))
        rows = sorted(rows, key=lambda r: r[0])[:ITEMS_MAX]
        rows.sort(key=lambda r: (r[1].y // 12, r[1].x))
        if len(rows) < 60:  # a small window: what it reads out too ("336"), which is tiny on the picture
            named = {r[3].lower() for r in rows}
            rows += [(0, Found(int(x), int(y), name, "text", 0.0), "text", name, "")
                     for name, x, y in [t for t in texts if not any(t[0].lower() in n for n in named)][:25]]
        if not rows:
            return ""
        names = Counter(r[3].lower() for r in rows)
        lines = []
        for _, f, kind, name, value in rows:
            if names[name.lower()] > 1:  # "Search" the field and "Search" the button
                name = f"{name} {kind}"
            shown, n = name, 2
            while shown.lower() in self.named:
                shown, n = f"{name} #{n}", n + 1
            self.named[shown.lower()] = f
            lines.append(f'{kind} "{shown}"{value}')
        return f"In {self.s.front_app or 'the front app'} you can use, by exact name:\n" + "\n".join(lines)

    async def _still_there(self, f: Found | None) -> Found | None:
        """Where a listed element is now: an earlier step may have moved it."""
        if f is None or f.via != "ax" or self.step_t <= self.listed_t:
            return f
        same = [e for e in await self.s.ax_query() or [] if describe(e) == f.label and e["w"] > 1 and e["h"] > 1]
        if not same:
            return None
        e = min(same, key=lambda e: abs(e["x"] + e["w"] / 2 - f.x) + abs(e["y"] + e["h"] / 2 - f.y))
        return Found(int(e["x"] + e["w"] / 2), int(e["y"] + e["h"] / 2), f.label, "ax", 0.0, 1.0, f.role, box=(e["x"], e["y"], e["w"], e["h"]))

    def _middle(self, label: str) -> Found | None:
        """Where to scroll when no element is named: the middle of the window in use."""
        box, frame = self.s.front_window(), self.s.ring.newest()
        if box is None:
            box = (0, 0, frame.width, frame.height) if frame else None
        if not box:
            return None
        f = Found(box[0] + box[2] // 2, box[1] + box[3] // 2, label, "window", 0.0)
        f.h = box[3]
        return f

    async def _scroll_to(self, name: str) -> str | None:
        """Scroll the window in use until the element called this shows: down to the
        end, then up. Returns an error, or None."""
        shown, end = None, PAGE_END.fullmatch(name.strip())
        for way in (("up" if end[1].lower() in ("top", "start") else "down",) if end else ("down", "up")):
            for _ in range(SCROLL_PAGES):
                els = [e for e in await self.s.ax_query() or [] if e.get("front") is not False]
                if not end and match_name(name, els):
                    return None
                was, shown = shown, sorted((e["y"], describe(e)) for e in els)
                if shown == was:
                    break  # the end
                line, err = await self._resolve_line(f"scroll {way}")
                if err:
                    return err
                self.step_t = self.s.clock.now()
                out = await self.s.live_act([line])
                if not out or "(ok" not in out[-1]:
                    return out[-1] if out else "no result"
                await asyncio.sleep(0.15)
        return None if end else f"scrolled through all of it: there is no {name!r}"

    def _last_ref(self, line: str) -> Found | None:
        """What a resolved click was for."""
        m = re.match(r"click (\d+) (\d+)$", line)
        return next((f for f in reversed([*self.refs.values(), *getattr(self, "named", {}).values()]) if f and m and (f.x, f.y) == (int(m[1]), int(m[2]))), None)

    async def settle(self) -> bool:
        """Wait until the screen has shown the last command and is still. False: nothing changed."""
        ring, now = self.s.ring, self.s.clock.now
        end = now() + SETTLE_MAX_S
        while now() < end:
            changed = max((f.t for f in ring.latest(8) if f.changed and f.t > self.step_t), default=None)
            since = now() - self.step_t
            if changed is not None and now() - changed >= SETTLE_STILL_S and since >= SETTLE_LEAST_S:
                return True
            if changed is None and since >= SETTLE_NOTHING_S:
                return False
            await asyncio.sleep(0.05)
        return True

    async def tool_find(self, target: str = "") -> dict:
        f = await self.resolver.find(target, wait_s=0.6)
        if f is None:
            return {"ok": True, "found": False, "target": target}
        await self.s.emit("ink.draw", shape="circle", params={"x": f.x - 14, "y": f.y - 14, "w": 28, "h": 28}, color="#4285ff", ttl_ms=900)
        return {"ok": True, "found": True, "ref": self._ref(f), "label": f.label, "via": f.via}

    async def tool_point(self, target: str = "", x: float | None = None, y: float | None = None) -> dict:
        """Circle an element for a few seconds. Looks only; never acts.

        x, y are the model's own estimate in thousandths of the screenshot it
        saw (0-1000, as Gemini and Qwen ground). When given they are drawn at
        once: no AX wait, no extra model call. Otherwise the resolver finds it."""
        t0 = time.perf_counter()
        frame = self.s.ring.newest()
        f = None
        known = getattr(self, "named", {}).get(" ".join(target.lower().split()))
        box = known.box if known is not None and known.box and (known := await self._still_there(known)) is not None else None
        if not box and hasattr(self.s, "ax_query"):  # "Transitions checkbox in the toolbar" for "Transitions"
            e = match_name(target, [e for e in await self.s.ax_query() or [] if e.get("front") is not False and e["w"] > 1 and e["h"] > 1])
            box = e and (e["x"], e["y"], e["w"], e["h"])
        if box:  # its real place, not a guess from the picture
            bx, by, bw, bh = box
            await self.s.emit("ink.draw", shape="mark", params={"x": bx, "y": by, "w": bw, "h": bh}, color="#ff3b30", ttl_ms=5000)
            return {"ok": True, "found": True, "label": target}
        if frame is not None and isinstance(x, (int, float)) and isinstance(y, (int, float)) and 0 <= x <= 1000 and 0 <= y <= 1000:
            # thousandths of the picture it saw, which may be one window
            x0, y0, w, h = getattr(getattr(self, "backend", None), "view", None) or (0, 0, frame.width, frame.height)
            px, py, via = round(x0 + x * w / 1000), round(y0 + y * h / 1000), "model"
        else:
            f = await self.resolver.find(target, wait_s=0.6)
            px, py, via = (f.x, f.y, f.via) if f else (None, None, None)
        if os.environ.get("LOOKOUT_STUDIO_TRACE"):
            print(f"point {target!r} -> {(px, py, via) if via else None} {round((time.perf_counter() - t0) * 1000)} ms", file=sys.stderr, flush=True)
        if via is None:
            return {"ok": True, "found": False, "target": target}
        await self.s.emit("ink.draw", shape="circle", params={"x": px - 22, "y": py - 22, "w": 44, "h": 44}, color="#ff3b30", ttl_ms=4000)
        return {"ok": True, "found": True, "label": f.label if f else target}

    async def _resolve_line(self, line: str) -> tuple[str | None, str | None]:
        """Replace @"target" / @tN with coordinates. Returns (line, error)."""
        line = re.sub(r'@(?:%s) (?=["\'])' % "|".join(ITEM_ORDER), "@", line)  # click @menubar "View"
        line = re.sub(r'@"(?:%s) \\?"([^"\\]+)\\?"(?: = [^"]*)?"?' % "|".join(ITEM_ORDER), r'@"\1"', line)  # the whole line of the list: click @"checkbox "Wi-Fi" = on"
        line = re.sub(r"^right[ -]?(?:click)?\b", "rightclick", re.sub(r"^double[ -]click\b", "double", line))
        if line.startswith("scroll") and (f := self._middle("the window")):
            # The model thinks in screenfuls ("down", or "0 10"); a scroll command in pixels.
            page = round(f.h * 0.8)
            up = re.search(r"\bup\b|\s-\d+\s*$", line) is not None
            amounts = re.search(r"\s(-?\d+)\s+(-?\d+)\s*$", line)
            if amounts is None or max(abs(int(a)) for a in amounts.groups()) <= SCROLL_NOTCHES:
                across = amounts is not None and amounts[2] == "0" and amounts[1] != "0"
                head = re.sub(r"\s+(?:up|down)\b", "", line[: amounts.start()] if amounts else line)
                line = f"{head} " + (f"{'-' if amounts[1][0] == '-' else ''}{page} 0" if across else f"0 {'-' if up else ''}{page}")
            if not REF.search(line):
                line = f"scroll {f.x} {f.y} " + " ".join(line.split()[-2:])
                self.refs["scroll"] = f
        m = REF.search(line)
        if m:
            desc = m.group(1) or m.group(2)
            if desc and (f := await self._still_there(self.named.get(desc.lower()))):
                pass
            elif desc:
                scroll = line.startswith("scroll") and "sidebar" not in desc.lower()
                f = self._middle(desc) if scroll else await self.resolver.find(desc)  # "Applications list" is not the sidebar row
                _trace(f"find {desc!r}: " + (f"{f.via} {f.label!r} {f.x},{f.y} {f.ms:.0f} ms" if f else "nothing"))
                if f is None:
                    return None, f"could not find {desc!r} on screen"
                self._ref(f)
            else:
                f = await self._still_there(self.refs.get(m.group(3)))
                if f is None:
                    return None, f"{m.group(3)} is not on the screen any more: look at the new picture and list"
            self.s.act_about = desc or f.label
            word = consequential(f"{desc or ''} {f.label}")
            if word and not asked_for(word, getattr(self, "user_text", "") or ""):
                return None, (f"refused: {f.label or desc!r} looks like a {word} button and the user's words this turn "
                              f"did not ask to {word}. Do not click it; ask the user first.")
            out = line[: m.start()] + f"{f.x} {f.y}" + line[m.end():]
            frame = self.s.ring.newest()
            dims = dict(width=frame.width if frame else None, height=frame.height if frame else None)
            if not isinstance(parse_line(out, **dims), Command):
                # the model often adds a word after the target (click @"x" field):
                # keep the verb and the point, and any button / scroll amounts that parse
                head = line[: m.start()] + f"{f.x} {f.y}"
                tail = line[m.end():].split()
                while tail and not isinstance(parse_line(" ".join([head, *tail]), **dims), Command):
                    tail.pop()
                out = " ".join([head, *tail])
                if not isinstance(parse_line(out, **dims), Command):
                    return None, f"bad line {line!r}: write it as e.g. click @\"Send button\""
            return out, None
        frame = self.s.ring.newest()
        p = parse_line(line, width=frame.width if frame else None, height=frame.height if frame else None)
        if isinstance(p, Rejected):
            return None, f"bad line {line!r}: {p.reason}"
        if p is None:
            return None, f"not a command: {line!r}"
        if p.verb in POINTER:
            x, y = p.args.get("x", p.args.get("x1")), p.args.get("y", p.args.get("y1"))
            near = any(abs(f.x - x) <= RAW_TOLERANCE_PX and abs(f.y - y) <= RAW_TOLERANCE_PX for f in self.refs.values())
            if not near:
                return None, f"{line!r}: use @\"description\" or a find ref, not raw coordinates"
        return line, None

    async def tool_act(self, lines: list[str] | str = ()) -> dict:
        if not self.can_act:
            return {"ok": False, "error": "computer use is off: the user can turn it on in the Tandem menu"}
        if isinstance(lines, str):
            lines = [l for l in lines.splitlines() if l.strip()]
        if not lines:
            return {"ok": False, "error": "no lines"}
        done: list[str] = []
        async with self.act_lock:
            for line in lines[:20]:
                self.s.act_about = ""
                if m := re.match(r"scroll\s+(?:(?:up|down)\s+)?(?:un)?to\s+@?[\"'](.+?)[\"']", line.strip()):
                    if err := await self._scroll_to(m[1]):
                        return {"ok": False, "done": done, "error": err}
                    done.append(f"{line.strip()} (ok)")
                    continue
                resolved, err = await self._resolve_line(line.strip())
                if err:
                    return {"ok": False, "done": done, "error": err}
                self.step_t = self.s.clock.now()
                before = self.s.ring.newest() if resolved.startswith("scroll") else None
                out = await self.s.live_act([resolved])
                if out and "stale_target" in out[-1]:  # the picture changed around it: find it again, once
                    self.listed_t = 0.0
                    resolved, err = await self._resolve_line(line.strip())
                    if err:
                        return {"ok": False, "done": done, "error": err}
                    out = await self.s.live_act([resolved])
                status = out[-1] if out else "no result"
                # by name, so the model can see that it pressed Divide and not Add
                done.append(status.replace(resolved, line.strip()))
                self.last_act_t = self.s.clock.now()
                if "denied" in status or "error" in status or "skipped" in status or "busy" in status:
                    return {"ok": False, "done": done, "error": status}
                f = self._last_ref(resolved)
                if f is not None and f.role in FIELDS and len(done) == len(lines):
                    done[-1] += " " + ONLY_FOCUSED
                if f is not None and f.role in OPENS_A_LIST and len(done) < len(lines):
                    await self.settle()  # a menu that is still opening or closing swallows the next click
                if before is not None and not await self._moved(before):
                    return {"ok": False, "done": done[:-1], "error": "the scroll was sent but nothing on the screen moved: it is already at the end, or "
                            "the place to scroll is somewhere else (name it: scroll @\"the list\" 0 10). Do not say you scrolled."}
        return {"ok": True, "done": done}

    async def instant(self, text: str) -> tuple[dict, dict] | None:
        """Do a request that needs no model. The act arguments and result, or None: ask the model."""
        if not self.can_act or self.guide.on:
            return None
        found = instant(text)
        if found is None:
            return await self._click_named(text)
        step, apps = found
        await self.s.ax_query()  # which app and window are in front now
        if apps is not None and self.s.front_app not in apps:
            return None
        args = {"lines": [step]}
        result = await self.tool_act([step])
        self.last_tool_t = self.s.clock.now()
        self.trace.append({"t": round(self.last_tool_t, 3), "instant": step, "result": result})
        return (args, result) if result.get("ok") else None

    def twice(self, text: str) -> str:
        n, name = twice(text, getattr(self, "listed", [])) if self.can_act else (0, "")
        return (f'[Tandem: {n} things here are called "{name}". Unless their words, now or just before, say which one, do not click: ask which, '
                "naming what stands beside each.]") if n > 1 else ""

    async def _click_named(self, text: str) -> tuple[dict, dict] | None:
        """ "Click Refresh", when one thing on the screen is called that. What sends,
        deletes or buys always goes to the model, with the checks that belong to it."""
        if not CLICK_WORDS.search(text[:40]):
            return None
        e = named(text, await self.s.ax_query() or [])
        if e is None or consequential(describe(e)) or consequential(text):
            return None
        name = str(e.get("title") or e.get("label"))
        f = Found(int(e["x"] + e["w"] / 2), int(e["y"] + e["h"] / 2), describe(e), "ax", 0.0, 1.0, e["role"], box=(e["x"], e["y"], e["w"], e["h"]))
        self.listed_t = self.s.clock.now()
        result = await self.tool_act([f"click @{self._ref(f)}"])
        self.last_tool_t = self.s.clock.now()
        self.trace.append({"t": round(self.last_tool_t, 3), "instant": f"click {name}", "result": result})
        if not result.get("ok"):
            return None
        line = f'click @"{name}"'
        return {"lines": [line]}, {"ok": True, "done": [line + " (ok)"]}

    async def _moved(self, before: Frame) -> bool:
        """Whether a scroll moved anything: more than a small animation somewhere."""
        if not await self.settle():
            return False
        box = self.s.front_window() or [0, 0, before.width, before.height]
        n = changed_outside(before, self.s.ring.newest(), box, [-99, -99, 0, 0])
        return n is None or n >= max(SAME, box[2] * box[3] // 16 // 200)

    # Text and app tools: one fixed command line each, no pointer, so they are
    # allowed in a watch-only session. Same path as act (safety gate, modes).
    async def _one(self, line: str) -> tuple[bool, str]:
        async with self.act_lock:
            self.s.act_about = ""
            self.step_t = self.s.clock.now()
            out = await self.s.live_act([line])
        self.last_act_t = self.s.clock.now()
        status = out[-1] if out else "no result"
        if os.environ.get("LOOKOUT_STUDIO_TRACE"):
            print(f"live act {line[:60]!r} -> {out!r}"[:400], file=sys.stderr, flush=True)
        bad = any(w in status for w in ("denied", "error", "skipped", "busy"))
        return not bad, status

    @staticmethod
    def _why(status: str) -> str:
        m = re.search(r"\((?:error: )?(.*)\)\s*$", status, re.S)
        return (m.group(1) if m else status)[:1800]

    async def _own_line(self, text: str, after: str, before: str) -> str:
        """Writing after (before) an anchor that is a whole line adds a line:
        start (end) with a line break unless the text already has one."""
        anchor = (after or before).strip()
        get = getattr(self.s, "text_context", None)
        if not anchor or get is None:
            return text
        try:
            snap = await get() or {}
        except Exception:
            return text
        if snap.get("terminal"):
            return text
        whole = str(snap.get("before", "")) + str(snap.get("selection", "")) + str(snap.get("after", ""))
        if not any(line.strip() == anchor for line in whole.splitlines()):
            return text
        if after and not text[:1].isspace():
            return "\n" + text
        if before and not after and not text[-1:].isspace():
            return text + "\n"
        return text

    def heard(self, text: str) -> None:
        """A typed request from the user (voice arrives as transcript_in)."""
        self.user_text = text
        self.turn += 1
        self.guided_note = False
        self.guide.heard(text)

    async def tool_write(self, text: str = "", keys: bool = False, after: str = "", before: str = "") -> dict:
        if not text:
            return {"ok": False, "error": "no text"}
        if after or before:
            text = await self._own_line(text, after, before)
            placed = await self.tool_place_cursor(after or before, before=not after)
            # A terminal's cursor is already at its prompt: write there.
            if not placed.get("ok") and not str(placed.get("error", "")).startswith("terminal"):
                return {"ok": False, "error": "nothing written: " + str(placed.get("error", "")), "next": "Tell the user, or ask them to click where it should go."}
        ok, status = await self._one("insert " + quote(text))
        if ok:
            self.sent = text
            return {"ok": True, "written": True}
        why = self._why(status)
        if keys and why.startswith("no_text_field"):
            ok, status = await self._one("type " + quote(text))
            return {"ok": True, "typed_as_keys": True} if ok else {"ok": False, "error": self._why(status)}
        if why.startswith("no_text_field"):
            return {"ok": False, "error": why, "next": "Ask the user to click where the text should go, then write again."}
        return {"ok": False, "error": why}

    async def tool_edit(self, find: str = "", replace: str = "") -> dict:
        ok, status = await self._one("replace " + quote(find) + " " + quote(replace))
        if ok:
            return {"ok": True, "edited": True}
        why = self._why(status)
        if why.startswith("no_text_field"):
            return {"ok": False, "error": why, "next": "Ask the user to click into the text they want changed."}
        return {"ok": False, "error": why}

    async def tool_open_app(self, name: str = "") -> dict:
        if _BROWSER_WORDS.match(name or ""):
            name = default_browser() or name
        ok, status = await self._one("open " + quote(name.strip()))
        return {"ok": True, "opened": name} if ok else {"ok": False, "error": self._why(status)}

    async def tool_search_files(self, query: str = "", kind: str = "", folder: str = "") -> dict:
        return await search.search_files(query, kind, folder)

    async def tool_show_file(self, path: str = "", open: bool = False) -> dict:  # noqa: A002 - tool argument name
        return await search.show_file(path, open_it=open)

    async def tool_shell(self, command: str = "", machine: str = "") -> dict:
        return await shell.run(command, machine)

    async def tool_web_search(self, query: str = "", quiet: bool = False) -> dict:
        quiet = quiet or self.guide.reading  # a browser in front would hide the app being shown
        self.guide.reading = False
        self.guide.searches.append(query.lower())  # also when it finds nothing: not asked for twice
        looking = asyncio.ensure_future(search.web_search(query, show=not quiet))
        try:
            while quiet and not looking.done():  # nothing opens on the screen: say what the wait is for
                await self.s.emit("live.hint", text="Taking a look online…", by_cursor=True)
                await asyncio.wait({looking}, timeout=2.5)
            return await looking
        finally:
            looking.cancel()

    async def tool_search_notes(self, query: str = "") -> dict:
        return await search.search_notes(query)

    async def tool_quit_app(self, name: str = "") -> dict:
        ok, status = await self._one("quit " + quote(name.strip()))
        return {"ok": True, "asked_to_quit": name} if ok else {"ok": False, "error": self._why(status)}

    async def tool_place_cursor(self, text: str = "", before: bool = False) -> dict:
        if not text.strip():
            return {"ok": False, "error": "no text to put the cursor next to"}
        ok, status = await self._one("place " + quote(text) + (" before" if before else " after"))
        if ok:
            return {"ok": True, "cursor": ("before " if before else "after ") + repr(text[:80])}
        why = self._why(status)
        if why.startswith("not_found"):
            return {"ok": False, "error": why, "next": "Check the exact words on screen; if they are right, ask the user to click there."}
        return {"ok": False, "error": why}

    async def tool_guide(self, target: str = "", say: str = "", goal: str = "", plan: str = "", drag_to: str = "", stop: bool = False) -> dict:
        if stop:
            await self.guide.stop()
            return {"ok": True, "guiding": False}
        if not self.guided_note and not self.guide.on and (app := self.guide.unread()):
            self.guide.reading = True
            return {"ok": False, "error": f"you have not looked up how {app} does this",
                    "next": f"Call web_search with quiet=true for {app} and the task, then guide with what you found in plan."}
        return await self.guide.show(goal, target, say, plan, drag_to)

    async def tool_explain(self, topic: str = "", facts: str = "", again: bool = False) -> dict:
        if not hasattr(self.backend, "write_json"):
            return {"ok": False, "error": "cannot draw with this model", "next": "Explain it in words."}
        words = self.user_text or ""
        if not asked(words) and (want := getattr(self.backend, "board_wanted", lambda _: "")(words)):
            words = f"{want} {words}"
        if not again and not asked(words):
            return {"ok": False, "error": "they did not ask for the whiteboard",
                    "next": "Answer in the bubble in a sentence or two. Do not mention the whiteboard."}
        if self.guide.on:
            await self.guide.stop()
        return await self.sketch.explain(topic, facts, again, words=words)

    async def tool_remember(self, text: str = "", forget: str = "") -> dict:
        if self.turn == self.note_turn or self.guided_note:
            return {"ok": False, "error": "only when the user asks for it themselves"}
        if forget.strip():
            gone = await asyncio.to_thread(prefs.forget, forget)
            return {"ok": True, "forgot": gone[0]} if gone else {"ok": False, "error": "not clear which one", "remembered": prefs.load()}
        why = await asyncio.to_thread(prefs.add, text)
        return {"ok": False, "error": why} if why else {"ok": True, "remembered": text, "next": "Tell the user in a few words what you will remember."}

    async def tool_watch_agent(self, goal: str = "", stop: bool = False) -> dict:
        if self.watcher is not None and not self.watcher.done() and self.watcher is not asyncio.current_task():
            self.watcher.cancel()
        if stop:
            self.watch_goal, self.watch_round = "", 0
            await self._pill("")
            return {"ok": True, "watching": False}
        goal = goal.strip()
        if not goal:
            return {"ok": False, "error": "no goal"}
        if goal != self.watch_goal:
            self.watch_goal, self.watch_round = goal, 0
            self.watch_in, self.watch_log = ("", ""), None
        self.watch_round += 1
        if self.watch_round > WATCH_ROUNDS:
            self.watch_goal, self.watch_round = "", 0
            await self._pill("")
            return {"ok": False, "error": f"{WATCH_ROUNDS} rounds done", "next": "Stop and tell the user where it stands."}
        _trace(f"watch: round {self.watch_round} for {goal!r}")
        self.watcher = asyncio.get_running_loop().create_task(self._watch_agent(goal, self.watch_round))
        return {"ok": True, "watching": True, "round": self.watch_round, "next": "Tell the user in a few words that you will wait for it."}

    def _screen_thumb(self) -> Image.Image | None:
        f = self.s.ring.newest() if getattr(self.s, "ring", None) is not None else None
        if f is None:
            return None
        try:
            with Image.open(BytesIO(f.jpeg)) as im:
                return im.convert("L").resize((128, 80))
        except Exception:
            return None

    async def agent_state(self) -> tuple[str, bool, Any]:
        """(where, busy, state) of the agent in front: a terminal's text (Claude Code
        and Codex show "esc to interrupt" while they work) or, in an app, the screen."""
        snap = None
        if hasattr(self.s, "text_context"):
            try:
                snap = await self.s.text_context()
            except Exception:
                snap = None
        where = " - ".join(x for x in ((snap or {}).get("app"), (snap or {}).get("window")) if x)
        if snap and snap.get("terminal"):
            tail = clean_terminal(str(snap.get("before") or ""))[-4000:]
            return where, bool(AGENT_BUSY.search(tail[-1500:])), tail
        return where, False, self._screen_thumb()

    @staticmethod
    def _same(a: Any, b: Any) -> bool:
        if a is None or b is None:
            return a is b
        if isinstance(a, str) or isinstance(b, str):
            return a == b
        diff = ImageChops.difference(a, b)
        return ImageStat.Stat(diff).mean[0] < 1.0  # a blinking caret is not a change

    async def _watch_agent(self, goal: str, rnd: int) -> None:
        """Wait until the agent has stopped (no busy marker, nothing moving), then
        hand Tandem a note so it reads the answer and replies."""
        t0, started = time.monotonic(), time.time()
        logs = getattr(self.backend, "agent_logs", None)
        log = self.watch_log
        await asyncio.sleep(WATCH_FIRST_S)  # the prompt lands and the agent starts
        seen_busy, prev, still_since, where = False, None, None, ""
        app, lines, away = None, set(), False
        timed_out = True
        while time.monotonic() - t0 < WATCH_MAX_S:
            here, busy, state = await self.agent_state()
            now = time.monotonic()
            # Its session log tells for sure, whatever window is in front.
            if logs is not None and log is None:
                log = await self._find_log(logs, here if app is None else "", state if app is None else "")
                if log is not None:
                    self.watch_log = log
                    _trace(f"watch: following {log.name} session {log.id[:8]} ({log.title!r})")
                    await self._pill(log.name)
            if log is not None:
                await asyncio.to_thread(logs.refresh, log, started)
                fresh = not self.sent or now - t0 > 20 or log.got(self.sent)  # the prompt reached the log
                if log.state in ("done", "asking") and fresh:
                    timed_out = False
                    break
            # Stay on the agent we started with: if the user switched to another app
            # or terminal tab, wait (judge nothing) until it is back in front.
            cur = {ln.strip() for ln in state.splitlines() if len(ln.strip()) >= 20} if isinstance(state, str) else set()
            if app is None:
                app, where = here.split(" - ")[0], here
                self.watch_in = (app, here[len(app) + 3:])
                if not self.watch_name:
                    codex = isinstance(state, str) and "OpenAI Codex" in state
                    await self._pill(app if AGENT_APPS.match(app) else "Codex" if codex else "Claude")
            # another app, or another tab/window: a new title and none of the agent's lines
            if here.split(" - ")[0] != app or (_title(here) != _title(where) and not lines & cur):
                if not away:
                    _trace(f"watch: agent out of view ({here or '?'}), waiting")
                away, still_since, prev = True, None, None
                await asyncio.sleep(WATCH_POLL_S)
                continue
            if away:
                _trace("watch: agent back in view")
            away, where = False, here or where
            if cur:
                lines = cur
            if busy:
                seen_busy, still_since = True, None
            elif still_since is None or not self._same(state, prev):
                still_since = now
            prev = state
            # A terminal agent without a busy line (or one that finished before we
            # looked) is done once its text stops; an app once the screen stops.
            # With the log saying it works, a still screen means a question on it
            # (a terminal shows no busy line then); an app's screen proves nothing.
            if log is not None and not isinstance(state, str):
                still_since = None
            need = WATCH_STILL_S if seen_busy or isinstance(state, str) else WATCH_STILL_APP_S
            if still_since is not None and now - still_since >= need:
                timed_out = False
                break
            await asyncio.sleep(WATCH_POLL_S)
        while self.closed is False and getattr(self.backend, "busy", lambda: False)():
            await asyncio.sleep(0.5)  # the user is talking or Tandem is answering: wait
        if self.closed:
            return
        mins = (time.monotonic() - t0) / 60
        asking = log is not None and log.state == "asking"
        head = "still running after {:.0f} minutes".format(mins) if timed_out else "asks something" if asking else "looks done"
        if asking and (lost := await self._to_agent()):  # its question is only on the screen
            _trace(f"watch: {lost}")
        said = ""
        if log is not None and not timed_out:
            if asking:
                said = f"It asks: {log.question}\nIts window is in front of you now: read the choices on the screen.\n"
            elif log.answer():
                said = f"Its answer:\n{log.answer()[-2500:]}\n(The screen may show another window: go by this answer.)\n"
        note = (f"[Tandem: the agent you watch {head}] Round {rnd} of {WATCH_ROUNDS}, {mins:.0f} min. "
                f"It is in {where or 'the app in front'}. The user's goal: {goal}\n{said}"
                + ("Follow" if said else "Read its answer on the screen and in the context below, then follow")
                + " your watch_agent rules: reply to it (write, submit; Tandem brings its window forward) "
                "or stop and tell the user.")
        self.trace.append({"t": round(self.s.clock.now(), 3), "watch": head, "round": rnd})
        _trace(f"watch: {head}, round {rnd}, sending note")
        self.turn += 1  # the note is a request: one submit is allowed
        self.note_turn = self.turn
        send = getattr(self.backend, "send_note", None) or self.backend.send_text
        await send(note)

    async def _find_log(self, logs, here: str, state: Any) -> Any:
        """The session log of the agent being watched: by the prompt just sent,
        else (first look only, while it is in front) by its title and screen."""
        window = here.split(" - ", 1)[1] if " - " in here else ""
        screen = state if isinstance(state, str) else ""
        try:
            return await asyncio.to_thread(logs.match, window, screen, self.sent)
        except Exception as exc:
            _trace(f"watch: no session log ({type(exc).__name__}: {exc})")
            return None

    async def _pill(self, name: str) -> None:
        """Tell the app which agent is watched ("" = none), for its pill."""
        if name == self.watch_name:
            return
        self.watch_name = name
        await self.s.emit("live.watch", on=bool(name), name=name or None)

    async def stop_watching(self) -> None:
        """The user pressed Stop on the pill."""
        await self.tool_watch_agent(stop=True)
        await self._pill("")

    async def _in_front(self) -> bool:
        """The watched agent's window is the one in front."""
        app, window = self.watch_in
        here, _busy, state = await self.agent_state()
        if here.split(" - ")[0] != app:
            return False
        logs = getattr(self.backend, "agent_logs", None)
        if self.watch_log is not None and logs is not None and isinstance(state, str):
            found = await asyncio.to_thread(logs.match, here[len(app) + 3:], state)
            if found is not None:
                return found is self.watch_log
        return _title(here[len(app) + 3:]) == _title(window) or AGENT_APPS.match(app) is not None

    async def _to_agent(self) -> str:
        """Bring the watched agent's window forward before acting in it; "" when
        it is there, else why not. Nothing is typed into any other window."""
        app, window = self.watch_in
        if not app or await self._in_front():
            return ""
        t0 = time.monotonic()
        while user_idle_s() < USER_IDLE_S and time.monotonic() - t0 < USER_IDLE_MAX_S:
            await asyncio.sleep(0.2)  # the user is typing: let them finish
        here, _, _ = await self.agent_state()
        self.came_from = (here.split(" - ")[0], here.split(" - ", 1)[1] if " - " in here else "")
        titles = [t for t in (self.watch_log.title if self.watch_log is not None else "", window) if t]
        if AGENT_APPS.match(app):
            titles = [""]
        for t in titles:
            # A title changes as the agent works (spinners, sizes): its longest part is what stays.
            part = max(re.split(r" [—–-] ", plain_title(t)), key=len).strip()
            out = await self.tool_focus(app, part)
            await asyncio.sleep(0.3)
            if out.get("ok") and await self._in_front():
                return ""
        await self._back_to_user()
        return f"the agent's window in {app} could not be brought to the front; nothing was typed"

    async def _back_to_user(self) -> None:
        """After replying to the agent, return the user to the window they were in."""
        if self.came_from is None:
            return
        (app, window), self.came_from = self.came_from, None
        if app:
            part = max(re.split(r" [—–-] ", plain_title(window)), key=len).strip() if window else ""
            out = await self.tool_focus(app, part)
            if not out.get("ok") and part:
                await self.tool_focus(app)

    async def tool_focus(self, app: str = "", window: str = "") -> dict:
        if not app.strip():
            return {"ok": False, "error": "no app name"}
        ok, status = await self._one("focus " + quote(app.strip()) + (" " + quote(window.strip()) if window.strip() else ""))
        if ok:
            return {"ok": True, "front": app + (" - " + window if window else "")}
        why = self._why(status)
        if why.startswith(("ambiguous_window", "no_window")):
            return {"ok": False, "error": why, "next": "Ask the user which window they mean, naming the titles."}
        if why.startswith("app_not_running"):
            return {"ok": False, "error": why, "next": "Use open_app if the user wants it opened."}
        return {"ok": False, "error": why}

    async def tool_focus_field(self, name: str = "") -> dict:
        if not name.strip():
            return {"ok": False, "error": "no field name"}
        ok, status = await self._one("field " + quote(name.strip()))
        return {"ok": True, "field": name} if ok else {"ok": False, "error": self._why(status)}

    async def tool_submit(self) -> dict:
        if self.submitted_turn == self.turn:
            return {"ok": False, "error": "refused: Return was already pressed for this request"}
        ok, status = await self._one("submit")
        if not ok:
            return {"ok": False, "error": self._why(status)}
        self.submitted_turn = self.turn
        out = {"ok": True, "pressed": "Return", "note": "This cannot be undone with undo."}
        w = getattr(self, "watcher", None)
        if w is None or w.done():
            out["next"] = ("If this went to a coding agent and the user wants it seen through (steps, wait, reply, "
                           "watch it), call watch_agent with their goal now, before you answer.")
        return out

    async def tool_undo(self) -> dict:
        ok, status = await self._one("undo")
        return {"ok": True, "undone": True} if ok else {"ok": False, "error": self._why(status)}

    async def tool_check(self, question: str = "") -> dict:
        if self.last_act_t is not None:
            # look at a frame taken after the last action
            await self.s.ring.wait_for(lambda f: f.t > self.last_act_t + 0.15, timeout=1.2)
        frame = self.s.ring.newest()
        if frame is None:
            return {"ok": False, "error": "no screen frame"}
        q = Question(name="check", kind="predicate", instructions=question or "Is the task done?")
        answers = await asyncio.wait_for(self.decider.decide([q], images=[frame]), 8)
        self.metrics.decisions += 1
        p = answers[0].probability if answers else None
        if p is None:
            return {"ok": False, "error": "no answer"}
        return {"ok": True, "answer": "yes" if p >= 0.5 else "no", "probability": round(p, 2)}

    # ----------------------------------------------------------------- report
    def summary(self) -> dict[str, Any]:
        m = self.metrics
        mins = max(1e-6, (self.s.clock.now() - m.started_t) / 60)
        return {
            "provider": self.backend.name,
            "frames_sent": m.frames_sent,
            "frames_per_min": round(m.frames_sent / mins, 1),
            "crops_sent": m.crops_sent,
            "audio_s": round(m.audio_s, 1),
            "tool_calls": len(m.tool_calls),
            "usage": json.loads(json.dumps(m.usage.__dict__)),
            "resolver": dict(self.resolver.stats),
            "decisions": m.decisions,
            "interrupts": m.interrupts,
            "errors": m.errors[-5:],
        }
