"""Local Live backend: hears, watches and replies with text, on models you run yourself.

    mic PCM ─> energy VAD ─(streamed while speaking)─> speech server (speech_url)
                                                  │ transcript
    newest screen frame ──────────────────────────┤
                                                  v
                          chat model (chat_url, vision, thinking off) ─> text reply
                                                  └─> point(target) tool calls

There is no realtime model here: speech streams to the STT service while the
user talks, so its text is ready 30-90 ms after they stop; then one chat call
(about 1.3 s measured), begun at the first short pause (early.py). The backend is watch-only
(`watch_only = True`): replies are text shown in the overlay bubble, and the
tools are the watch ones (point, write, edit, apps, files, search, shell).
With `can_act` (the app's "Computer use" switch) LiveAgent adds act, find and
check, which click and type through the app's safety gate.

Spec: `studio` (the chat model from the settings) or `studio:<model id>`.
Servers, models and keys come from the settings, see config.py.
"""
from __future__ import annotations

import array
import ast
import asyncio
import base64
import io
import contextlib
import json
import math
import os
import re
import sys
import time
import wave
from collections import deque
from pathlib import Path
from typing import Any, AsyncIterator, Sequence

import httpx

from ..config import Config, current
from ..types import Frame, ToolSpec
from .base import LiveEvent, Usage
from .http_stt import HttpSTT
from .stream_stt import StreamSTT
from . import prefs, sketch, wake
from .early import Early, opening
from .agents import AgentLogs
from .resolve import crop
from .memory import MEMORY_FILE, Activity, format_text, load_memory, misheard, save_memory

DEFAULT_MODEL = Config.chat_model
NO_THINKING = Config().chat_extra
CLIENT = "lookout-live"
# After a failed write or edit the model may retry this many times in a turn.
ACTION_ROUNDS = 2
# calls after which the model gets a fresh screenshot (computer use only)
LOOKING_CALLS = frozenset({"act", "open_app", "focus"})
WRAP_UP = ("No more tool calls this turn. In one short sentence, in the language the user has been speaking, "
           "tell them what you did and whether it worked, judging by the latest screen.")
BOARD_S = 60.0  # a whiteboard asked for and not drawn yet is still wanted this long
# A pause this long starts the model on the words so far (see early.py).
EARLY_PAUSE_S = 0.2
ACT_ROUNDS = 6  # with computer use on: click, type, check... need more steps
ACTION_TIMEOUT_S = 20.0
ACT_TIMEOUT_S = 75.0  # many steps, or a step that waits for the user's approval
# A reply that says it did something on the Mac. Without a tool call nothing
# happened, so the model is asked once more to call the tool or say otherwise.
CLAIMED_ACTION = re.compile(
    r"\bI(?:'ve| have)? (?:just )?(?:opened|launched|started|quit|closed|wrote|written|typed|"
    r"changed|edited|replaced|added|inserted|updated|rewrote|fixed|undid|undone|reverted)\b", re.I)
FAKE_ACTION_NUDGE = (
    "You did not call any tool, so nothing was done on the Mac. If the user asked for that action, "
    "call the tool now (open_app, quit_app, write, edit or undo). If they did not, answer without saying you did it.")
# "I will type it now." and then nothing.
PROMISED = re.compile(
    r"\b(?:I(?:'ll| will|'m going to| am going to)|let me)(?: now| then| also| just| try to)* (?:type|click|press|change|set|scroll|save|open|select|choose|add|fill|enter|write|put|do|try|accept|dismiss|close)\b"
    r"|我(?:现在|現在|接着|接著|这就|這就)?(?:会|會|将|將|来|來|要|再)+(?:把|点|點|按|输入|輸入|打开|打開|选|選|填|改|保存|儲存|滚|滾)", re.I)
PROMISE_NUDGE = ("You said you would do something but called no tool, so it was not done. If their request still needs it, do all that is left of it now, in one call. "
                 "Otherwise say in one short sentence what is done, and promise nothing.")
# Thinking is off, but when it is unsure what the user wants Qwen may still think
# in the reply itself, always in these words. Never shown or kept (one such reply in
# the history and the next ones do it too): it is stopped and asked again.
_ABOUT_USER = (
    r"(?:(?:the )?user(?:'s \w+)? (?:just |now |again |only |also |probably |might |may |seems? |has |have |is |was )*"
    r"(?:said|says?|saying|asks?|asked|asking|wants?|wanted|needs?|means?|meant|typed|spoke|speaking|replied|responded|"
    r"repeat(?:s|ed|ing)|refer(?:s|red|ring)|confirm(?:s|ed|ing)|acknowledg(?:es|ed|ing)|greet(?:s|ed|ing)|request(?:s|ed|ing)|"
    r"tell(?:s|ing)|told|to be|be)\b"
    r"|用[户戶](?:刚才|剛才|刚刚|剛剛|只是|现在|現在|可能|似乎|好像|又|在)*(?:说|說|问|問|想|要|让|讓|希望|表示|回答|回复|回覆|指))")
_THINKING = re.compile(
    r"\s*(?:(?:okay|ok|so|now|hmm|wait|well|alright)[,.\s]+)*(?:" + _ABOUT_USER +
    r"|(?:they(?:'re| are)|he is|she is) (?:just |probably )?(?:asking|saying|referring|acknowledging)\b"
    r"|I (?:should|need to|have to) (?:just |simply |now )?(?:respond|reply|answer|acknowledge|ask|call|use)\b)", re.I)
_THINKING_LATER = re.compile(r"(?<=[.!?。！？\n])\s*" + _ABOUT_USER, re.I)
_MAYBE_THINKING = re.compile(r"(?:\b(?:the\s+)?user\b[^.!?\n]{0,40}|\bthe(?:\s+\w*)?|\bus?e?|用[户戶]?[^。！？\n]{0,8})$", re.I)


# A click can work and show nothing. "Do it another way" made the model double-click a button it had just pressed.
NOTHING_CHANGED = ("Nothing on the screen changed after those actions. A click that says ok was made, and some show nothing: never click the same thing again, "
                   "also not with double. If the user's request needs something else, do that; otherwise say you clicked it and that nothing visible changed.")


PLAIN_ACT = re.compile(r"^\W*(?:(?:please|can you|could you|now|ok|okay)\W+)*(?:click|press|tap|tick|untick|check|uncheck|select|choose|set|put|type|add|change|turn|switch|archive|open)\b|^\W*(?:請|请|幫我|帮我)?(?:點|点|按|選|选|輸入|输入)", re.I)



def needs_no_picture(text: str, extra: str) -> bool:
    """A plain action on something that is on the list by name. The picture takes the model
    a second to look at, and it looks at one after the action anyway."""
    if not PLAIN_ACT.search(text):
        return False
    said = " ".join(text.lower().split())
    for name in re.findall(r'^(?:field|item|button|menu|checkbox|row|tab|link) "([^"\n]+)"', extra, re.M):
        name = re.sub(r"(?: (?:field|item|button|menu|checkbox|row|tab|link))?(?: #\d+)?$", "", name.lower())
        if len(name) > 2 and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", said) or len(name) > 1 and not name.isascii() and name in said:
            return True
    return False


def in_their_language(text: str) -> str:
    """Named outright: left to itself the model answered every second English request here in Chinese."""
    if re.search(r"[\u4e00-\u9fff]", text):
        return " Reply in Chinese."
    return " Reply in English." if text.isascii() and text.strip() and current().speaks("English") else ""


def thinking_at(raw: str) -> int | None:
    """Where the reply stops being words for the user."""
    m = _THINKING.match(raw) or _THINKING_LATER.search(raw)
    return m.start() if m else None


SPEAK_UP = ("[Tandem: do not write about the user or what you are considering. Call the tool now, or say only the words "
            "meant for them, in the language they speak. If it is unclear what they want, ask in one short sentence.]")
# The screen is captioned in one line now and then while nobody talks, so the
# model knows what the user did between questions.
CAPTION_EVERY_S = 90.0
CAPTION_AFTER_TURN_S = 20.0
WATCH_EVERY_S = 5.0
AWAKE_EVERY_S = 0.5
CAPTION_PROMPT = ("In one short sentence, say what the user is doing on this screen: the app, the file, page or "
                  "conversation, and the task. No preamble.")


def wav_bytes(pcm: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def tool_schema(t: ToolSpec) -> dict:
    return {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}


class StudioLiveBackend:
    max_fps = 1.0  # only the newest frame is kept; it goes out with each turn
    audio_rate = 24_000
    prefers_crops = False
    can_act = False  # the app's "Computer use" switch adds act/find/check

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        api_key: str | None = None,
        chat_url: str,
        stt_url: str,
        stt: "StreamSTT | HttpSTT | None" = None,
        stt_key: str | None = None,
        stt_model: str = "",
        extra: dict | None = None,  # added to every chat request
        silence_ms: int = 300,
        min_speech_ms: int = 250,
        max_utterance_s: float = 30.0,
        history_turns: int = 12,
        timeout_s: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
        memory_path: Path | None = None,
        agent_logs: AgentLogs | None = None,
    ):
        self.model = model or DEFAULT_MODEL
        self.name = f"studio:{self.model}"
        self.chat_url = chat_url.rstrip("/")
        self.stt_url = stt_url.rstrip("/")
        self.extra = NO_THINKING if extra is None else extra
        self.stt = stt or (StreamSTT(self.stt_url, stt_key or api_key, client=CLIENT) if self.stt_url.startswith("ws")
                           else HttpSTT(self.stt_url, stt_key or api_key, stt_model))
        self.stt.on_partial = self._partial
        self.silence_s = max(0.15, silence_ms / 1000)
        self.min_speech_s = min_speech_ms / 1000
        self.max_utterance_s = max_utterance_s
        self.history_turns = history_turns
        self._http = httpx.AsyncClient(
            timeout=timeout_s,
            transport=transport,
            headers={"X-Client": CLIENT, **({"Authorization": f"Bearer {api_key}"} if api_key else {})},
        )
        self.q: asyncio.Queue[LiveEvent] = asyncio.Queue()
        self._heard: asyncio.Task | None = None  # transcribes open-mic speech to look for the wake word
        self.system = ""
        self.tools: list[dict] = []
        # Results of action tools (write, edit, open_app, ...) the turn waits on.
        self._results: dict[str, asyncio.Future] = {}
        self._turns: list[list[dict]] = []  # past turns: user words, tool calls and results, reply
        self._steps: list[dict] = []  # this turn's tool calls and results, for the history
        self.frame: Frame | None = None
        self.frames_sent = 0
        self.reconnects = 0
        self.idle_s = 0.0
        self.turn: asyncio.Task | None = None
        self.latency: list[dict[str, float]] = []
        self._first_t: float | None = None     # this turn's first words
        self._answered_t: float | None = None  # this turn's first words or action
        # VAD state
        self._speaking = False
        self._buf = bytearray()
        self._preroll: deque[bytes] = deque(maxlen=4)  # ~4 client chunks of pre-roll
        self._voiced_s = 0.0
        self.gate = NoiseGate()
        self._quiet_s = 0.0
        self._rate = self.audio_rate
        self._calls = 0
        self._closed = False
        # Context besides the screen (see memory.py). `context` is set by
        # LiveAgent: it reads the user's text from the Mac.
        self.context = None
        # Set by LiveAgent: the newest frame, a wait until the screen is still,
        # and (computer use) the numbered list of what can be clicked.
        self.newest = None
        self.settle = None
        self.items = None
        self.window = None  # the front window in frame pixels
        self._asked = ""  # the request being answered
        self.twice = None  # a note when more than one thing has the name they said
        self.instant = None  # does "scroll down" and the like at once; None back means it is for the model
        self.divert = None  # while a drawing is up: takes what the user says; None back means it is not about it
        self.drawing = None  # whether one is up
        self.view = None    # the part of the frame the model saw last
        self.activity = Activity()
        self.agent_logs = agent_logs
        self.memory_path = memory_path
        saved = load_memory(memory_path)
        if isinstance(saved.get("turns"), list):
            self._turns = [t for t in saved["turns"] if isinstance(t, list)][-history_turns:]
        self.activity.load(saved.get("activity"))
        self._watcher: asyncio.Task | None = None
        self._awake_task: asyncio.Task | None = None
        self._awake: bool | None = None  # what the app was last told
        self._called = False      # the wake word is in the words being said now
        self._was_open = False    # no wake word was needed when these words began
        self._caption: asyncio.Task | None = None
        self._stt_warm: asyncio.Task | None = None  # opens the STT socket when the mic starts
        self._early: Early | None = None  # the model has begun on the words so far
        self._opened: list[tuple[dict, asyncio.Future]] = []  # apps opened during this utterance
        self._screen_moved = False
        self._last_caption_t = time.monotonic()
        self._last_turn_t = time.monotonic()
        self._utt_t0 = 0.0  # when the current utterance began
        self._engaged_t: float | None = None  # last time you talked with Tandem; None: say the wake word first
        self._hint_t = -1e9

    # ---------------------------------------------------------------- protocol
    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        self.system = system
        self.tools = [tool_schema(t) for t in tools]
        if self.context is not None and self._watcher is None:
            self._watcher = asyncio.get_running_loop().create_task(self._watch())
        if self._awake_task is None:
            self._tell_awake()
            self._awake_task = asyncio.get_running_loop().create_task(self._awake_loop())

    async def send_audio(self, pcm: bytes, rate: int) -> None:
        if self._closed or not pcm:
            return
        self._rate = rate
        if self._stt_warm is None:
            self._stt_warm = asyncio.get_running_loop().create_task(self._open_stt())
        dur = len(pcm) / 2 / rate
        if self.gate(pcm, self._speaking):
            if not self._speaking:
                await self._begin_speech()
            self._buf += pcm
            if self._early is not None:
                self._go_on()
            else:
                self.stt.feed(pcm)
            self._voiced_s += dur
            self._quiet_s = 0.0
            if len(self._buf) / 2 / rate >= self.max_utterance_s:
                await self._end_utterance()
            return
        if not self._speaking:
            self._preroll.append(pcm)
            return
        self._buf += pcm
        self.stt.feed(pcm)
        self._quiet_s += dur
        if self._quiet_s >= self.silence_s:
            await self._end_utterance()
        elif self._quiet_s >= EARLY_PAUSE_S and self._early is None:
            self._start_early()

    # ------------------------------------------------------------- early start
    def _start_early(self) -> None:
        """A short pause: the model begins on the words so far. Not while a job runs:
        it may be that the user only says something to someone else."""
        if self._voiced_s < self.min_speech_s or (self.turn is not None and not self.turn.done()):
            return
        if self.drawing is not None and self.drawing():
            return  # what they say is probably about the drawing
        if self._caption is not None and not self._caption.done():
            self._caption.cancel()
        e = self._early = Early(self.stt.end(), self.q)
        e.task = asyncio.get_running_loop().create_task(self._early_chat(e, bytes(self._buf), self._opened))
        e.task.add_done_callback(lambda t: t.cancelled() or t.exception())  # a failure is seen by _run_turn, if it is used

    def _go_on(self) -> None:
        """They were not finished: drop the early answer and stream the whole utterance again."""
        self._early.cancel()
        self._early = None
        self.stt.begin(self._rate, bytes(self._buf))

    async def _early_chat(self, e: Early, pcm: bytes, opened: list) -> tuple:
        try:
            text = await self.stt.result(e.stt, pcm, self._rate)
            if self._wake_needed():
                text = wake.strip(text) or ""
            e.text = text if text.strip() else None
        finally:
            e.heard.set()
        if e.text is None:
            return None
        self._first_t = self._answered_t = None
        extra, pre = await self._look_around(opened)
        messages = self._messages(e.text, extra, pre)
        show = ReplyStream(e.out)
        content, calls = await self._chat(messages, tools=True, show=show)
        return messages, pre, show, content, calls

    async def _partial(self, text: str) -> None:
        """The words so far, twice a second while the user talks."""
        if self._speaking and not self._called and self._wake_needed() and wake.strip(text, sounds=False) is not None:
            self._called = True
            self._tell_awake()
        if not self._speaking or self._opened or (self.turn is not None and not self.turn.done()):
            return
        if self._wake_needed():
            text = wake.strip(text) or ""
        name = opening(text)
        if name is None:
            return
        self._calls += 1
        cid = f"early_{self._calls}"
        f = self._results[cid] = asyncio.get_running_loop().create_future()
        f.add_done_callback(lambda _: self._results.pop(cid, None))
        call = {"id": cid, "type": "function", "function": {"name": "open_app", "arguments": json.dumps({"name": name}, ensure_ascii=False)}}
        self._opened.append((call, f))
        if os.environ.get("LOOKOUT_STUDIO_TRACE"):
            print(f"studio live: opening {name!r} {time.monotonic() - self._utt_t0:.1f} s into the sentence", file=sys.stderr, flush=True)
        await self.q.put(LiveEvent("tool_call", call_id=cid, name="open_app", args={"name": name}))

    async def _look_around(self, opened: list) -> tuple[str, list[dict]]:
        """What the model gets besides the words: context, list, newest picture, and
        the steps for apps already opened while the user was talking."""
        pre: list[dict] = []
        for call, f in opened:
            try:
                result = await asyncio.wait_for(asyncio.shield(f), 5.0)
            except asyncio.TimeoutError:
                result = {"ok": False, "error": "no answer from the Mac in time"}
            pre += [{"role": "assistant", "content": None, "tool_calls": [call]},
                    {"role": "tool", "tool_call_id": call["id"], "content": json.dumps(result, ensure_ascii=False)}]
        if pre and self.settle is not None:
            await self.settle()
        # The text context is read on the Mac while the frame arrives.
        extra, items, _ = await asyncio.gather(self._context_block(), self._list_items(), self._await_frame())
        await self._look()
        return "\n\n".join(p for p in (extra, items) if p), pre

    def _messages(self, text: str, extra: str, pre: list[dict]) -> list[dict]:
        hint = ""
        if self.divert is not None:
            want = "" if sketch.asked(text) else self.board_wanted(text)
            hint = (sketch.PENDING.format(want[:200], sketch.language(want)) if want
                    else sketch.note(text) or sketch.note(sketch.whole(self._turns, text)))
        if not hint and self.twice is not None:
            hint = self.twice(text)
        if hint:
            extra = f"{extra}\n\n{hint}" if extra else hint
        return [{"role": "system", "content": self.system + prefs.block()}, *self.history, self._user_message(text, extra), *pre]

    def board_wanted(self, text: str) -> str:
        """The request for the whiteboard that these words may go on with."""
        return sketch.pending(self._turns, text) if time.monotonic() - self._last_turn_t < BOARD_S else ""

    async def _begin_speech(self) -> None:
        self._called = self._was_open = False
        self._was_open = not self._wake_needed()  # the app said "Listening": it still counts if the time runs out now
        self._opened = []
        self._speaking = True
        self._voiced_s = 0.0
        self._quiet_s = 0.0
        self._buf = bytearray(b"".join(self._preroll))
        self._utt_t0 = time.monotonic() - len(self._buf) / 2 / self._rate  # when the words began
        self.stt.begin(self._rate, bytes(self._buf))
        # On the open mic the turn in progress goes on until the words are known: a
        # cough or someone else talking must not stop a job half done. _run_turn stops it.
        await self.q.put(LiveEvent("activity", active=True))

    async def _end_utterance(self) -> None:
        self._speaking = False
        stopped = time.monotonic() - self._quiet_s  # when the words ended
        self._quiet_s = 0.0
        self._preroll.clear()
        early, self._early = self._early, None
        opened = self._opened
        pcm, self._buf = bytes(self._buf), bytearray()
        await self.q.put(LiveEvent("activity", active=False))
        if os.environ.get("LOOKOUT_STUDIO_TRACE"):
            print(f"studio live: utterance {len(pcm) / 2 / self._rate:.1f} s voiced {self._voiced_s:.1f} s "
                  f"floor {self.gate.floor:.4f}", file=sys.stderr, flush=True)
        needed = self._wake_needed()
        short = self._voiced_s < self.min_speech_s
        if self._voiced_s < (min(wake.MIN_SPEECH_S, self.min_speech_s) if needed else self.min_speech_s):
            self._called = self._was_open = False
            self.stt.cancel()
            return  # a click or a cough
        heard = early.stt if early is not None else self.stt.end()
        about = {"early": early, "opened": opened, "stopped": stopped}
        self._was_open = False
        if needed:
            if self._heard is not None and not self._heard.done():
                self._heard.cancel()
            self._heard = asyncio.get_running_loop().create_task(self._wake_turn(pcm, heard, about, hint=not short))
            return
        self._start_turn(audio=pcm, stt=heard, about=about)

    def _wake_needed(self) -> bool:
        """Open mic, wake word on, and not just after a reply: speech must be addressed."""
        if self._was_open or not wake.required():
            return False
        if self.turn is not None and not self.turn.done():
            return False  # mid-job ("stop", "no, the other one"): it is still your conversation
        if self.drawing is not None and self.drawing():
            return False  # it is explaining something to you: just ask
        return self._engaged_t is None or time.monotonic() > self._engaged_t + wake.engaged_s()

    def occupied(self) -> bool:
        """You are talking, or what you said is being answered."""
        return self._speaking or (self.turn is not None and not self.turn.done())

    def busy(self) -> bool:
        """A note from Tandem waits: also while a drawing covers the screen."""
        return self.occupied() or (self.drawing is not None and self.drawing())

    def stay_awake(self) -> None:
        self._engage()

    def _engage(self) -> None:
        self._engaged_t = time.monotonic()
        self._called = False
        self._tell_awake()

    def _tell_awake(self) -> None:
        """Tell the app when what you say starts, or stops, counting without the wake word."""
        now = self._called or not self._wake_needed()
        if now != self._awake and not self._closed:
            self._awake = now
            self.q.put_nowait(LiveEvent("awake", active=now))

    async def _awake_loop(self) -> None:
        """The time running out and the Settings switch have no event of their own."""
        while not self._closed:
            await asyncio.sleep(AWAKE_EVERY_S)
            self._tell_awake()

    async def _wake_turn(self, pcm: bytes, stt: asyncio.Future, about: dict, hint: bool = True) -> None:
        """Speech that has to start (or end) with the wake word to be a request."""
        try:
            text = await self.stt.result(stt, pcm, self._rate)
        except Exception:
            self._called = False
            return
        rest = wake.strip(text)
        if rest is None and current().speaks("Chinese") and self._rate == wake.EXAMPLES_RATE and len(pcm) / 2 / self._rate <= wake.AGAIN_MAX_S:
            again = None
            with contextlib.suppress(Exception):
                again = wake.after_examples(await self.transcribe(wake.with_examples(pcm), self._rate))
            if again is not None:
                if os.environ.get("LOOKOUT_STUDIO_TRACE"):
                    print(f"studio live: {text[:40]!r} is the wake word: {again[:60]!r}", file=sys.stderr, flush=True)
                text, rest = again, wake.strip(again)
        if os.environ.get("LOOKOUT_STUDIO_TRACE") and not rest and rest is not None:
            print(f"studio live: wake word alone: {text[:60]!r}", file=sys.stderr, flush=True)
        elif os.environ.get("LOOKOUT_STUDIO_TRACE") and not text.strip():
            print("studio live: no words in it", file=sys.stderr, flush=True)
        if rest is None:
            self._called = False
        if not text.strip():
            return
        if rest is None:
            if os.environ.get("LOOKOUT_STUDIO_TRACE"):
                print(f"studio live: not addressed: {text[:60]!r}", file=sys.stderr, flush=True)
            if hint and time.monotonic() - self._hint_t >= wake.HINT_EVERY_S:
                self._hint_t = time.monotonic()
                await self.q.put(LiveEvent("hint", text=wake.hint()))
            return
        if not rest:  # the wake word alone: answer and wait for the request
            await self.q.put(LiveEvent("transcript_in", text=text, final=True))
            await self.q.put(LiveEvent("transcript_out", text=wake.ack(text)))
            await self.q.put(LiveEvent("turn_complete"))
            self._last_turn_t = time.monotonic()
            self._engage()
            return
        self._start_turn(text=rest, heard=True, about=about)

    async def send_frame(self, frame: Frame, note: str = "") -> bool:
        self.frame = frame
        self.frames_sent += 1
        if frame.changed and frame.diff > 1.0:
            self._screen_moved = True
        return True

    async def send_text(self, text: str) -> None:
        # Typed text becomes a turn of its own.
        self._start_turn(text=text)

    async def send_note(self, text: str) -> None:
        """A note from Tandem itself (e.g. the agent it watches is done): a turn
        that is not the user talking, so it does not keep the conversation open."""
        self._start_turn(text=text, note=True)

    async def send_tool_result(self, call_id: str, name: str, result: dict) -> None:
        # Point results are not needed: the words never wait on the gesture.
        # Action tools are waited on: the model must know if writing failed.
        f = self._results.get(call_id)
        if f is not None and not f.done():
            f.set_result(result)

    async def events(self) -> AsyncIterator[LiveEvent]:
        while True:
            ev = await self.q.get()
            yield ev
            if ev.kind == "closed":
                return

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        tasks = [t for t in (self.turn, self._watcher, self._awake_task, self._caption, self._stt_warm, self._heard,
                             self._early and self._early.task) if t is not None]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        save_memory(self.memory_path, self._turns, self.activity.dump())
        await self._http.aclose()
        await self.stt.close()
        await self.q.put(LiveEvent("closed"))

    # ------------------------------------------------------------------- turns
    def _start_turn(self, *, audio: bytes = b"", text: str = "", stt: asyncio.Future | None = None,
                    heard: bool = False, note: bool = False, about: dict | None = None) -> None:
        prev = self.turn if self.turn is not None and not self.turn.done() else None
        if self._caption is not None and not self._caption.done():
            self._caption.cancel()  # the Studio serves one request at a time: the user goes first
        self.turn = asyncio.get_running_loop().create_task(self._run_turn(audio, text, stt, heard, prev, note, **(about or {})))

    async def _stop_prev(self, prev: asyncio.Task | None) -> None:
        """Stop the turn the user just talked over, once their words are known."""
        if prev is None or prev.done():
            return
        prev.cancel()
        await asyncio.gather(prev, return_exceptions=True)
        await self.q.put(LiveEvent("interrupted"))

    async def _run_turn(self, audio: bytes, text: str, stt: asyncio.Future | None = None,
                        heard: bool = False, prev: asyncio.Task | None = None,
                        note: bool = False, early: Early | None = None, opened: Sequence[tuple] = (),
                        stopped: float | None = None) -> None:
        t0 = time.monotonic()
        asked = text
        lat: dict[str, float] = {}
        if early is None:
            self._first_t = self._answered_t = None
        try:
            if audio:
                text = await (self.stt.result(stt, audio, self._rate) if stt else self.transcribe(audio, self._rate))
                lat["stt_ms"] = (time.monotonic() - t0) * 1000
                if not text.strip():
                    if prev is None:
                        await self.q.put(LiveEvent("turn_complete"))
                    elif self.turn is asyncio.current_task():
                        self.turn = prev  # noise: the turn in progress goes on
                    return
                asked = text
                await self._stop_prev(prev)
                await self.q.put(LiveEvent("transcript_in", text=text, final=True))
            else:
                await self._stop_prev(prev)  # typed or already transcribed: the new words win
            self._steps = []  # not those of the turn before, should this one be cut off early
            if not note:
                self._engage()  # you are talking with Tandem: no wake word for a while
            if heard:  # spoken with the wake word, already transcribed
                await self.q.put(LiveEvent("transcript_in", text=text, final=True))
                await self.q.put(LiveEvent("interrupted"))
            if not note and self.divert is not None and (said := await self.divert(text)) is not None:
                if early is not None:
                    early.cancel()
                if said:
                    self._turns.append([{"role": "user", "content": text}, {"role": "assistant", "content": said}])
                    self._turns = self._turns[-self.history_turns:]
                    await self.q.put(LiveEvent("transcript_out", text=said, drawn=True))
                self._last_turn_t = time.monotonic()
                self._engage()
                await self.q.put(LiveEvent("turn_complete"))
                return
            if not note and self.instant is not None and (did := await self.instant(text)) is not None:
                if early is not None:
                    early.cancel()
                args, result = did
                self._calls += 1
                call = {"id": f"call_{self._calls}", "type": "function", "function": {"name": "act", "arguments": json.dumps(args)}}
                # as if the model had called it: "again" and "a bit more" then have something to go by
                self._turns.append([{"role": "user", "content": text}, {"role": "assistant", "content": None, "tool_calls": [call]},
                                    {"role": "tool", "tool_call_id": call["id"], "content": json.dumps(result)}, {"role": "assistant", "content": "Done."}])
                self._turns = self._turns[-self.history_turns:]
                lat["instant"], lat["total_ms"] = 1, (time.monotonic() - t0) * 1000
                self._log_timing(lat, note)
                self._last_turn_t = time.monotonic()
                self._engage()
                save_memory(self.memory_path, self._turns, self.activity.dump())
                await self.q.put(LiveEvent("transcript_out", text="Done.", drawn=True))  # seen on the screen: only for the history
                await self.q.put(LiveEvent("turn_complete"))
                return
            first = await self._use_early(early, text)
            if first is not None:
                lat["early"] = 1
                reply = await self.respond(text, first=first)
            else:
                self._first_t = self._answered_t = None
                extra, pre = await self._look_around(opened)
                reply = await self.respond(text, extra, **({"pre": pre} if pre else {}))
            if self._first_t is not None:
                lat["first_words_ms"] = max(0.0, (self._first_t - t0) * 1000)
            if stopped is not None and self._answered_t is not None:
                # From your last word to the model's first word or action, the end-of-speech wait included.
                lat["after_speech_ms"] = (max(self._answered_t, t0) - stopped) * 1000
            lat["total_ms"] = (time.monotonic() - t0) * 1000
            self.latency.append(lat)
            del self.latency[:-200]
            self._log_timing(lat, note)
            if os.environ.get("LOOKOUT_STUDIO_TRACE"):
                print(f"studio live: heard={text[:60]!r} reply={reply[:80]!r}", file=sys.stderr, flush=True)
            # Tool calls stay in the history: with only the replies, the model
            # learns that "I opened X" is said without calling open_app.
            if self._steps or not misheard(text):
                self._turns.append([{"role": "user", "content": text}, *_shorter(self._steps),
                                    {"role": "assistant", "content": reply or "(pointed)"}])
                self._turns = self._turns[-self.history_turns:]
            self._last_turn_t = time.monotonic()
            if not note:
                self._engage()  # counted from the answer, so a long job does not use the window up
            save_memory(self.memory_path, self._turns, self.activity.dump())
            await self.q.put(LiveEvent("usage", usage=Usage()))  # local: free
            await self.q.put(LiveEvent("turn_complete"))
        except asyncio.CancelledError:
            if asked and (self._steps or not note and not misheard(asked)):
                # Stopped mid-job: keep what was done, or the next turn redoes it or
                # thinks nothing happened. With nothing done yet the words still count:
                # the next ones often only finish them.
                self._turns.append([{"role": "user", "content": asked}, *_shorter(self._steps),
                                    {"role": "assistant", "content": sketch.STOPPED if self._steps else sketch.CUT}])
                self._turns = self._turns[-self.history_turns:]
                self._steps = []
                self._last_turn_t = time.monotonic()
            raise
        except Exception as exc:
            await self.q.put(LiveEvent("error", text=f"studio live: {type(exc).__name__}: {exc}"[:200]))
            await self.q.put(LiveEvent("transcript_out", text="Sorry, the model did not answer."))
            await self.q.put(LiveEvent("turn_complete"))

    async def _use_early(self, early: Early | None, text: str) -> tuple | None:
        """The early answer, if it was to these very words; its held words go out now."""
        if early is None:
            return None
        try:
            await early.heard.wait()
            if early.text != text:
                early.cancel()
                return None
            early.out.release()
            return await early.task
        except asyncio.CancelledError:
            early.cancel()
            raise
        except Exception as exc:  # the early call failed: ask in the ordinary way
            if early.out.used:
                raise  # some of its words are already on screen
            if os.environ.get("LOOKOUT_STUDIO_TRACE"):
                print(f"studio live: early start failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            return None

    async def _await_frame(self, timeout: float = 3.0) -> None:
        """A turn right after the session opens (a typed question) can beat the
        first screen frame; wait briefly so the model is not answering blind."""
        end = time.monotonic() + timeout
        while self.frame is None and time.monotonic() < end:
            await asyncio.sleep(0.05)

    async def _open_stt(self) -> None:
        """The STT socket opens when the mic starts, not on the first word.
        The service keeps the model loaded and the GPU warm by itself."""
        try:
            await self.stt.connect()
        except Exception as exc:
            if os.environ.get("LOOKOUT_STUDIO_TRACE"):
                print(f"studio live: stt connect failed: {exc}", file=sys.stderr, flush=True)

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        return await self.stt.transcribe(pcm, rate)

    async def _context_block(self) -> str:
        """Everything but the screen, for the newest user message only."""
        parts = []
        snap = None
        if self.context is not None:
            try:
                snap = await self.context()
            except Exception:
                snap = None
            self.activity.see(snap)
        if (t := format_text(snap)):
            parts.append(t)
        if (a := self.activity.recent(10)):
            parts.append("Recent activity (oldest first):\n" + a)
        if self.agent_logs is not None:
            try:
                d = await asyncio.to_thread(self.agent_logs.digest, snap)
            except Exception:
                d = ""
            if d:
                parts.append("The user's coding agent:\n" + d)
        if not parts:
            return ""
        return "[context from Tandem, not the user's words]\n" + "\n\n".join(parts) + "\n[end of context]"

    async def _watch(self) -> None:
        """Notes app and window switches; captions the screen now and then."""
        while not self._closed:
            await asyncio.sleep(WATCH_EVERY_S)
            busy = self.turn is not None and not self.turn.done()
            if busy or self._speaking:
                continue
            try:
                self.activity.see(await self.context())
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            now = time.monotonic()
            if (self._screen_moved and self.frame is not None and now - self._last_caption_t >= CAPTION_EVERY_S
                    and now - self._last_turn_t >= CAPTION_AFTER_TURN_S
                    and (self._caption is None or self._caption.done())):
                self._screen_moved = False
                self._last_caption_t = now
                self._caption = asyncio.get_running_loop().create_task(self._caption_screen())

    async def _caption_screen(self) -> None:
        f = self.frame
        if f is None:
            return
        url = "data:image/jpeg;base64," + base64.b64encode(f.jpeg).decode()
        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": [{"type": "text", "text": CAPTION_PROMPT},
                                                      {"type": "image_url", "image_url": {"url": url}}]}],
            "max_tokens": 60,
            "temperature": 0.2,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        try:
            r = await self._http.post(f"{self.chat_url}/chat/completions", json=body)
            r.raise_for_status()
            msg = (r.json().get("choices") or [{}])[0].get("message") or {}
            line = clean_reply(msg.get("content") or "").replace("\n", " ")[:200]
        except asyncio.CancelledError:
            raise
        except Exception:
            return
        if line:
            self.activity.add("screen: " + line)
            if os.environ.get("LOOKOUT_STUDIO_TRACE"):
                print(f"studio live: caption {line!r}", file=sys.stderr, flush=True)

    def _user_message(self, text: str, extra: str = "") -> dict:
        self.view = None
        content: list[dict[str, Any]] = [{"type": "text", "text": text}]
        if extra:
            content.append({"type": "text", "text": extra})
        f = self.frame
        if needs_no_picture(text, extra):
            content.append({"type": "text", "text": "(No picture this time, only the list above. If what they mean is not on it, still act: describe it and it is looked for on the screen.)"})
        elif f is not None:
            content.append({"type": "text", "text": f"Current screen ({f.width}x{f.height}):"})
            url = "data:image/jpeg;base64," + base64.b64encode(f.jpeg).decode()
            content.append({"type": "image_url", "image_url": {"url": url}})
        else:
            # The context block may still hold the text the user means: a
            # write or a question about it does not need the picture.
            content.append({"type": "text", "text": "(No screen image is available yet. If the context block "
                                                    "above has what the request needs, go ahead with it. "
                                                    "Otherwise say you cannot see the screen right now and that "
                                                    "Tandem may need Screen Recording permission in System "
                                                    "Settings > Privacy & Security; do not guess what is on it "
                                                    "and do not ask for a screenshot.)"})
        return {"role": "user", "content": content}

    async def _look(self) -> None:
        """The newest picture, not the paced feed's last one (up to a second old)."""
        if self.newest is not None and (f := self.newest()) is not None:
            self.frame = f

    async def _list_items(self) -> str:
        if self.items is None:
            return ""
        try:
            return await self.items()
        except Exception:
            return ""

    async def _after_message(self) -> dict:
        """What the screen shows now that the actions are done."""
        changed = await self.settle() if self.settle is not None else True
        items = await self._list_items()
        await self._look()
        f = self.frame
        if f is None:
            return {"role": "user", "content": "(No new screen image.)"}
        # Only the window in use, enlarged: a calculator is 60 pixels wide on the whole screen.
        part, x0, y0, scale = crop(f, self.window() if self.window is not None else None)
        self.view = (x0, y0, part.width / scale, part.height / scale)
        url = "data:image/jpeg;base64," + base64.b64encode(part.jpeg).decode()
        what = "The window in use" if part is not f else "The screen"
        head = (f"{what} after those actions. If it shows what the user asked for, you are done: do not repeat a step. If a page is still loading, act with wait 1500 and look again:" if changed else
                NOTHING_CHANGED + in_their_language(self._asked))
        return {"role": "user", "content": [{"type": "text", "text": head}, {"type": "image_url", "image_url": {"url": url}},
                                            *([{"type": "text", "text": items}] if items else [])]}

    def _log_timing(self, lat: dict[str, float], note: bool) -> None:
        """One line per reply, always written: times only, never the words."""
        kind = "note" if note else "spoken" if "stt_ms" in lat else "typed"
        times = " ".join(f"{k}={v:.0f}" for k, v in lat.items())
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} reply {kind} {times} tools={sum(1 for s in self._steps if s.get('role') == 'tool')}",
              file=sys.stderr, flush=True)

    async def _chat(self, messages: list[dict], tools: bool, show: "ReplyStream | None" = None,
                    again: bool = False) -> tuple[str, list[dict]]:
        """One streamed chat call. With `show`, the reply's words go to the
        bubble as they arrive instead of after the whole reply (2-5 s)."""
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": 1500,
            "temperature": 0.3,
            "stream": True,
            **self.extra,
        }
        if tools and self.tools:
            body["tools"] = self.tools
        t0 = time.monotonic()
        first_ms = call_ms = None
        first_t, answered_t = self._first_t, self._answered_t
        thinking = False
        raw = ""
        parts: dict[int, dict] = {}
        async with self._http.stream("POST", f"{self.chat_url}/chat/completions", json=body) as r:
            r.raise_for_status()
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                delta = ((chunk.get("choices") or [{}])[0].get("delta")) or {}
                if delta.get("content") and not thinking:
                    raw += delta["content"]
                    if first_ms is None:
                        first_ms = (time.monotonic() - t0) * 1000
                        if self._first_t is None:
                            self._first_t = time.monotonic()
                        if self._answered_t is None:
                            self._answered_t = self._first_t
                    if not thinking and (at := thinking_at(raw)) is not None:
                        thinking, thought, raw = True, raw[at:], raw[:at]
                        if not raw.strip():
                            self._first_t, self._answered_t = first_t, answered_t  # no words for the user yet
                        if not again:
                            break
                    if show is not None and not thinking:
                        maybe = _MAYBE_THINKING.search(raw)
                        await show.feed(raw[:maybe.start()] if maybe else raw)
                if delta.get("tool_calls") and call_ms is None:
                    call_ms = (time.monotonic() - t0) * 1000
                    if self._answered_t is None:
                        self._answered_t = time.monotonic()
                for tc in delta.get("tool_calls") or []:
                    slot = parts.setdefault(int(tc.get("index", len(parts))),
                                            {"id": None, "type": "function", "function": {"name": "", "arguments": ""}})
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    slot["function"]["name"] += fn.get("name") or ""
                    slot["function"]["arguments"] += fn.get("arguments") or ""
        if thinking and not again:
            if show is not None:
                await show.finish(raw)
            if os.environ.get("LOOKOUT_STUDIO_TRACE"):
                print(f"studio live: thinking aloud, asked again: {thought[:60]!r}", file=sys.stderr, flush=True)
            return await self._chat([*messages, {"role": "user", "content": SPEAK_UP}], tools, show, again=True)
        calls = [parts[i] for i in sorted(parts)]
        if tools and not calls and (written := written_call(raw, {t["function"]["name"] for t in self.tools})):
            calls, raw = [written], ""
        content = clean_reply(raw)
        if show is not None:
            await show.finish(raw)
        if os.environ.get("LOOKOUT_STUDIO_TRACE"):
            args = [(c.get("function") or {}).get("arguments") for c in calls]
            first = f"{first_ms:.0f}" if first_ms is not None else "-"
            print(f"studio live: chat {(time.monotonic() - t0) * 1000:.0f} ms first words {first} ms first call {call_ms or 0:.0f} ms prompt={sum(len(str(m)) for m in messages if m) // 1000}k tools={tools} "
                  f"content={content[:60]!r} calls={args}", file=sys.stderr, flush=True)
        return content, calls

    async def write_json(self, messages: list[dict], schema: dict) -> AsyncIterator[str]:
        """JSON of this shape as it is being written: each time, all of it so far."""
        body = {"model": self.model, "messages": messages, "max_tokens": 2500, "temperature": 0.3, "stream": True,
                **self.extra,
                "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}}
        raw = ""
        async with self._http.stream("POST", f"{self.chat_url}/chat/completions", json=body) as r:
            r.raise_for_status()
            async for line in r.aiter_lines():
                if line.startswith("data: {"):
                    delta = ((json.loads(line[6:]).get("choices") or [{}])[0].get("delta") or {}).get("content")
                    if delta:
                        raw += delta
                        yield raw

    def lately(self) -> str:
        """The last few things said, for a call that does not get the history."""
        lines = [f"{'User' if m['role'] == 'user' else 'You'}: {' '.join(m['content'].split())[:200]}"
                 for turn in self._turns[-3:] for m in (turn[0], turn[-1]) if m.get("content")]
        return "\n".join(lines)

    @property
    def history(self) -> list[dict]:
        return [m for turn in self._turns for m in turn]

    async def respond(self, text: str, extra: str = "", *, pre: Sequence[dict] = (), first: tuple | None = None) -> str:
        """One chat call: screen + words in, text out. A point call is a
        gesture: it is fired to LiveAgent (which finds the element and draws
        the circle in the background) and never waited on. Only when the
        model pointed without words is there a second call, tools off, for
        the sentence. Action calls (write, edit, open_app, quit_app) are
        waited on and their results go back to the model, which then says
        what happened (or tries again, up to ACTION_ROUNDS times)."""
        self._asked = text
        if first is not None:  # begun at the first pause
            messages, pre, show, content, calls = first
            self._steps = list(pre)
        else:
            messages = self._messages(text, extra, list(pre))
            self._steps = list(pre)
            show = ReplyStream(self.q)
            content, calls = await self._chat(messages, tools=True, show=show)
        if not calls and CLAIMED_ACTION.search(content or ""):
            content, calls = await self._chat(
                [*messages, {"role": "assistant", "content": content}, {"role": "user", "content": FAKE_ACTION_NUDGE}],
                tools=True, show=show)
        limit, promised = ACT_ROUNDS if self.can_act else ACTION_ROUNDS, False
        shots: list[dict] = []
        for rounds in range(limit + 1):
            waits = {}
            for c in calls:
                name = (c.get("function") or {}).get("name")
                if name != "point":
                    c["id"] = c.get("id") or f"call_{self._calls + 1}"
                    waits[c["id"]] = self._results[c["id"]] = asyncio.get_running_loop().create_future()
                await self._fire(c)
            if not calls or (content and not waits):
                break
            results = {}
            for cid, f in waits.items():
                try:
                    results[cid] = await asyncio.wait_for(f, ACT_TIMEOUT_S if self.can_act else ACTION_TIMEOUT_S)
                except asyncio.TimeoutError:
                    results[cid] = {"ok": False, "error": "no answer from the Mac in time"}
                finally:
                    self._results.pop(cid, None)
            if os.environ.get("LOOKOUT_STUDIO_TRACE"):
                print(f"studio live: action results {json.dumps(results)[:300]}", file=sys.stderr, flush=True)
            step = [{"role": "assistant", "content": content or None, "tool_calls": calls}]
            for c in calls:
                step.append({"role": "tool", "tool_call_id": c["id"],
                             "content": json.dumps(results.get(c["id"], {"ok": True, "shown": True}), ensure_ascii=False)})
            messages += step
            self._steps += step
            said = [r["said"] for r in results.values() if r.get("said")]
            if any(r.get("drawn") for r in results.values()):  # said in the drawing: only for the history
                content = said[-1]
                await self.q.put(LiveEvent("transcript_out", text=content, drawn=True))
                return content
            if said and len(said) == len(calls):  # guide has already said it: no second call for words
                content = content or said[-1]
                break
            more = bool(waits) and rounds < limit
            if any(r.get("look") for r in results.values()) or self.can_act and any(
                    (c.get("function") or {}).get("name") in LOOKING_CALLS for c in calls):
                # The model acted blind before: it could only ask the yes/no
                # verifier, so it never saw that the page had loaded.
                for m in shots:
                    m["content"] = "(older screen omitted)"
                shots.append(await self._after_message())
                messages.append(shots[-1])
            if not more and waits:
                messages.append({"role": "user", "content": WRAP_UP})
            content, calls = await self._chat(messages, tools=more, show=show)
            if more and not calls and not promised and PROMISED.search(content or ""):
                promised = True
                messages += [{"role": "assistant", "content": content}, {"role": "user", "content": PROMISE_NUDGE}]
                content, calls = await self._chat(messages, tools=True, show=show)
            if not more:
                break
        content = strip_tool_markup(content)
        if not content and not show.shown:
            # nothing to show (only tool-call markup, or an empty reply): ask once for words
            nudge = WRAP_UP if self._steps else "Reply to the user now in one short sentence, in the language they spoke."
            content, _ = await self._chat([*messages, {"role": "user", "content": nudge}], tools=False, show=show)
            content = strip_tool_markup(content)
        if not content and not show.shown:
            content = "I couldn't finish that." if self._steps else "Sorry, I didn't catch that. Could you say it again?"
        if content and not show.shown:
            await self.q.put(LiveEvent("transcript_out", text=content))
        return content

    async def _fire(self, call: dict) -> None:
        fn = call.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}
        self._calls += 1
        call["id"] = call.get("id") or f"call_{self._calls}"
        await self.q.put(LiveEvent("tool_call", call_id=call["id"], name=str(fn.get("name") or ""), args=args if isinstance(args, dict) else {}))


def _shorter(steps: list[dict], limit: int = 600) -> list[dict]:
    """A finished turn's steps for the history: long tool results (pages, notes,
    command output) were for that turn's answer, so only their start is kept."""
    return [{**m, "content": m["content"][:limit] + "… (shortened)"}
            if m.get("role") == "tool" and len(m.get("content") or "") > limit else m for m in steps]


def rms(pcm: bytes) -> float:
    """RMS of PCM16LE over full scale (0..1)."""
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    if not a:
        return 0.0
    return math.sqrt(sum(x * x for x in a[::2]) / len(a[::2])) / 32768


class NoiseGate:
    """Speech vs room noise. A fixed level fails in a noisy room (a fan or
    music keeps the gate open, so an utterance never ends). The floor is the
    quietest level of the last few seconds: speech always has gaps between
    words, steady noise does not, so the floor settles on the noise."""

    def __init__(self, min_level: float = 0.01, ratio: float = 3.0, window: int = 75):
        self.min_level, self.ratio = min_level, ratio
        self.levels: deque[float] = deque(maxlen=window)  # 75 x 40 ms chunks = 3 s

    @property
    def floor(self) -> float:
        return min(self.levels) if len(self.levels) == self.levels.maxlen else self.min_level / self.ratio

    def __call__(self, pcm: bytes, speaking: bool) -> bool:
        level = rms(pcm)
        self.levels.append(level)
        start = max(self.min_level, self.floor * self.ratio)
        # Hysteresis: once speech has started, quieter syllables keep it going.
        return level > (start * 0.6 if speaking else start)


class ReplyStream:
    """Sends a streamed reply to the bubble as cleaned text, a word at a time.

    The text is cleaned (clean_reply) up to its last whitespace, so a "**" or
    "- " is never shown half-done, and only what extends the text already
    shown is sent. A reply's first sentence is held back: if it claims an
    action with no tool call (CLAIMED_ACTION), the call is not shown and the
    model is asked again. Several calls in one turn are separated by a blank
    line."""

    HOLD_CHARS = 60

    def __init__(self, q: asyncio.Queue):
        self.q = q
        self.shown = ""        # everything sent this turn
        self._call = ""        # cleaned text sent for the current call
        self._muted = False

    async def feed(self, raw: str) -> None:
        if self._muted:
            return
        if not self._call:
            head = raw.strip()
            if WRITTEN_CALL.match(head):  # a tool call written out as text: read at the end, never shown
                return
            if len(head) < self.HOLD_CHARS and not re.search(r"[.!?:\n]", head):
                return
            if CLAIMED_ACTION.search(head):
                self._muted = True
                return
        cut = max(raw.rfind(" "), raw.rfind("\n"))
        # A line that has only begun ("- ", "1.", "##") is held back, so its
        # marker is cleaned the same way once the line has words.
        start = raw.rfind("\n", 0, cut) + 1
        if len(raw[start:cut].strip()) < 4:
            cut = start - 1
        if cut <= 0:
            return
        await self._show(clean_reply(raw[:cut]))

    async def finish(self, raw: str) -> None:
        text = clean_reply(raw)
        if not self._muted and not (not self._call and CLAIMED_ACTION.search(text)):
            await self._show(text)
        self._call = ""
        self._muted = False

    async def _show(self, text: str) -> None:
        if not text or not text.startswith(self._call) or text == self._call:
            return
        piece = text[len(self._call):]
        if not self._call and self.shown:
            piece = "\n\n" + piece
        self._call = text
        self.shown += piece
        await self.q.put(LiveEvent("transcript_out", text=piece))


TOOL_MARKUP = re.compile(r"<tool_call>|<function=|</?parameter|</function>")

WRITTEN_CALL = re.compile(r"(?:```\w*\s*)?([a-z_]+)\(\s*(?:[a-z_]+\s*=|\))")


def written_call(text: str, names: set[str]) -> dict | None:
    """The reply is nothing but `guide(goal="...", say="...")`: Qwen meant to call the tool."""
    body = re.sub(r"^```\w*\s*|\s*```$", "", text.strip())
    m = WRITTEN_CALL.match(body)
    if m is None or m[1] not in names:
        return None
    try:
        node = ast.parse(body, mode="eval").body
        if not isinstance(node, ast.Call) or node.args or any(k.arg is None for k in node.keywords):
            return None
        args = {k.arg: ast.literal_eval(k.value) for k in node.keywords}
    except (SyntaxError, ValueError):
        return None
    return {"id": None, "type": "function", "function": {"name": m[1], "arguments": json.dumps(args, ensure_ascii=False)}}


def strip_tool_markup(text: str) -> str:
    """Qwen sometimes writes a tool call as text (<tool_call><function=...>)
    when tools are off: never show or speak it."""
    if WRITTEN_CALL.match((text or "").strip()):
        return ""
    m = TOOL_MARKUP.search(text or "")
    return (text[: m.start()] if m else text or "").rstrip()


def clean_reply(text: str) -> str:
    """Plain text for the reply card: no markdown emphasis or headings; bullets
    become "•"; paragraphs and numbered steps keep their line breaks."""
    out: list[str] = []
    for raw in strip_tool_markup(text).strip().splitlines():
        line = raw.strip()
        if not line:
            if out and out[-1]:
                out.append("")
            continue
        line = re.sub(r"^#{1,6}\s*", "", line)
        line = re.sub(r"^[-*•]\s+", "• ", line)
        line = re.sub(r"^(\d+[.)])\s+", r"\1 ", line)
        out.append(line.replace("**", "").replace("__", "").replace("`", ""))
    return "\n".join(out).strip()


def create(model: str, config: Config | None, silence_ms: int = 300, **kw) -> StudioLiveBackend:
    cfg = config or Config()
    return StudioLiveBackend(
        model or cfg.chat_model,
        api_key=kw.pop("api_key", None) or cfg.api_key("openai-compatible"),
        chat_url=cfg.chat_url,
        stt_url=cfg.speech_url,
        stt_key=cfg.speech_key(),
        stt_model=cfg.speech_model,
        extra=cfg.chat_extra,
        # A whole utterance is transcribed at once, so a 300 ms pause would cut
        # people off mid-sentence; wait at least 500 ms unless told otherwise.
        silence_ms=int(os.environ.get("LOOKOUT_STUDIO_SILENCE_MS", 0) or max(silence_ms, 500)),
        memory_path=None if os.environ.get("LOOKOUT_LIVE_MEMORY") == "0" else MEMORY_FILE,
        agent_logs=None if os.environ.get("LOOKOUT_AGENT_LOGS") == "0" else AgentLogs(),
        **kw,
    )
