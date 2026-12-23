"""Explaining by drawing over the screen, one idea at a time.

The model writes a small script (boxes, links, steps); the app draws it. Steps
go out as soon as each is written, so the drawing starts long before the script
is done. While the drawing is up, what the user says comes here first: a question
is answered as an extra step next to the box it is about, and the drawing goes on."""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from typing import Any

from . import wake
from .guide import ENOUGH

HOLD_S = 0.25      # how often to look whether the user, and the answer, are done
TWICE_S = 1.0
POINTED_S = 4.0    # the pointer left a box this long ago: it may still be "this one"

_STEP = {"type": "object", "properties": {
    "say": {"type": "string"},
    "at": {"type": "string"},
    "draw": {"type": "array", "items": {"type": "string"}, "maxItems": 2},
    "arrows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 3}, "maxItems": 3},
    "moves": {"type": "array", "maxItems": 12, "items": {"type": "object", "properties": {
        "from": {"type": "string"}, "to": {"type": "string"}, "text": {"type": "string"}}, "required": ["from", "to"]}},
    "tag": {"type": "object", "properties": {"node": {"type": "string"}, "text": {"type": "string"}}, "required": ["node", "text"]},
    "whole": {"type": "boolean"}}, "required": ["say"]}
_NODE = {"type": "object", "properties": {"id": {"type": "string"}, "label": {"type": "string"}, "icon": {"type": "string"}},
         "required": ["id", "label", "icon"]}
_LINKS = {"type": "array", "items": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 2}}
SCRIPT = {"type": "object", "properties": {
    "title": {"type": "string"},
    "nodes": {"type": "array", "items": _NODE, "minItems": 2, "maxItems": 7},
    "links": _LINKS,
    "steps": {"type": "array", "items": _STEP, "minItems": 3, "maxItems": 9}}, "required": ["title", "nodes", "links", "steps"]}
KINDS = ["question", "new", "pause", "go_on", "back", "again", "stop", "other", "ignore"]
ANSWER = {"type": "object", "properties": {
    "kind": {"type": "string", "enum": KINDS},
    "topic": {"type": "string"},
    "nodes": {"type": "array", "items": _NODE, "maxItems": 1},
    "links": {**_LINKS, "maxItems": 2},
    "steps": {"type": "array", "items": _STEP, "maxItems": 2}}, "required": ["kind"]}

_EXAMPLE = {
    "title": "How DNS works",
    "nodes": [{"id": "browser", "label": "Your browser", "icon": "laptopcomputer"}, {"id": "resolver", "label": "Resolver", "icon": "magnifyingglass"},
              {"id": "root", "label": "Root server", "icon": "globe"}, {"id": "ns", "label": "example.com's DNS", "icon": "book.closed"},
              {"id": "site", "label": "The website", "icon": "server.rack"}],
    "links": [["browser", "resolver"], ["resolver", "root"], ["resolver", "ns"], ["browser", "site"]],
    "steps": [
        {"say": "You type a name, but computers find each other by number.", "draw": ["browser"]},
        {"say": "So your browser asks a resolver to look the number up.", "draw": ["resolver"], "arrows": [["browser", "resolver", "asks for the number"]],
         "moves": [{"from": "browser", "to": "resolver", "text": "example.com?"}]},
        {"say": "It starts at the top. The root server knows who to ask next.", "draw": ["root"], "arrows": [["resolver", "root", "who knows .com names?"]],
         "moves": [{"from": "resolver", "to": "root", "text": "example.com?"}, {"from": "root", "to": "resolver", "text": "ask its DNS"}]},
        {"say": "The site's own DNS has the number.", "draw": ["ns"], "arrows": [["resolver", "ns", "gets the number"]],
         "moves": [{"from": "resolver", "to": "ns", "text": "example.com?"}, {"from": "ns", "to": "resolver", "text": "192.0.2.10"}]},
        {"say": "The resolver passes it back, and remembers it for next time.", "at": "resolver",
         "moves": [{"from": "resolver", "to": "browser", "text": "192.0.2.10"}]},
        {"say": "Now your browser can go straight to the website.", "draw": ["site"], "arrows": [["browser", "site", "opens the page"]],
         "moves": [{"from": "browser", "to": "site", "text": "hello!"}]},
        {"say": "All of that happens in a fraction of a second.", "whole": True,
         "moves": [{"from": "browser", "to": "resolver"}, {"from": "resolver", "to": "root"}, {"from": "root", "to": "resolver"},
                   {"from": "resolver", "to": "ns"}, {"from": "ns", "to": "resolver"}, {"from": "resolver", "to": "browser"},
                   {"from": "browser", "to": "site"}]}]}

_STEP_RULES = """- "say": what a friend would say while drawing it: one short sentence, two at most, under 16 words, plain words, in the language the user speaks (labels too). Say what happens or why. Never "here is" or "this shows". No unexplained jargon or abbreviations.
- "moves": things that really go from one box to another in this step (a question, an answer, money, water, a signal), 1 to 3 words each. If an answer comes back, add the move back. Nothing travels: leave "moves" out.
- "arrows": [from, to, label]. The label stays beside the arrow when the sentence is gone, so that the finished drawing can be read without you: 1 to 4 words for what happens along it, read from the first box to the second ("asks for the number", "carries the heat out"). Leave it out only when the two boxes already say it.
- "at": the box the sentence is about, when the step draws nothing new."""

WRITE = """You explain things by drawing on the user's screen, one idea at a time. Think first what the ONE thing is that makes it click, and build up to that. Answer with JSON only.

- "nodes": 3 to 6 boxes: real things or people that do something or get something, never an abstract idea, a property or a piece of data. Each box is one thing: whatever something is sent to, or ends up at, has its own box. Labels of 1 to 3 words. "icon": an SF Symbol name.
- "links": every arrow of the finished drawing, [from, to], in the direction the thing goes or the effect works.
- "steps": 5 to 8. The first draws only the starting box and says what the problem or the start is. Each next one adds one idea: usually one box and its arrow. Every box is drawn exactly once, every link once, and an arrow only when both its boxes are there.
""" + _STEP_RULES + """
- Use one concrete everyday example with real names or numbers all the way through.
- "tag": a value that a box now has or shows (a number, a state). At most two in the whole drawing; most drawings need none.
- When the last thing leads back to the first, draw that arrow too: it is a cycle.
- The last step has "whole": true, draws nothing, says the point in one sentence, and its moves (without text) run the whole route in order.
- Be correct. Simplify, but never say something false.

Example, for "How does DNS work?":
""" + json.dumps(_EXAMPLE, ensure_ascii=False)

REPLY = """You are explaining something by drawing on the user's screen, step by step. The user just said something. Answer with JSON only.

"kind" is what they want:
- question: they ask or say something about the drawing or its subject ("why?", "what is that?", "I don't get it", "but what if ...").
- pause, go_on (also: next, skip, I know this), back (the previous step), again (from the start), stop (enough, close it, thanks).
- new: they want something else explained: they meant another thing ("no, I meant ...", "not that one, the other"), or they ask how some other thing works. Then also "topic": what to explain now, as a full question in their language that can only mean one thing.
- other: anything else they want: a fact, or something to do on the Mac.
- ignore: not meant for you, or no sense in it.

Only for a question, answer it in "steps": one step, two only if one cannot carry it.
""" + _STEP_RULES + """
- Answer exactly what they asked, first thing. Do not repeat what was already said; if they did not understand, say it another way with a small everyday comparison.
- Point at what is there: "at" is the box the answer is about, "moves" along arrows that exist. Only if the answer needs a thing that is not in the drawing, add that one box in "nodes", its arrow in "links", and "draw" and "arrows" in the step.
- "This", "that", "here" mean the box under the pointer if there is one, else what the current sentence is about."""


def _key(raw: str, key: str) -> int | None:
    m = re.search(rf'"{key}"\s*:\s*', raw)
    return m.end() if m else None


def partial(raw: str) -> dict[str, Any]:
    """What is complete so far in JSON that is still being written; of "steps", each finished one."""
    out: dict[str, Any] = {}
    dec = json.JSONDecoder()
    for key in ("kind", "topic", "title", "nodes", "links"):
        if (i := _key(raw, key)) is not None:
            try:
                out[key] = dec.raw_decode(raw, i)[0]
            except ValueError:
                pass
    i = _key(raw, "steps")
    if i is not None and raw[i:i + 1] == "[":
        out["steps"], i = [], i + 1
        while True:
            while i < len(raw) and raw[i] in " \n\r\t,":
                i += 1
            try:
                step, i = dec.raw_decode(raw, i)
            except ValueError:
                break
            if not isinstance(step, dict):
                break
            if str(step.get("say") or "").strip():
                out["steps"].append(step)
    return out


def finished(steps: list[dict]) -> list[dict]:
    """Up to the closing step (the model sometimes goes on after it), which runs the whole route."""
    for i, s in enumerate(steps):
        if s.get("whole") and i:
            route = s.get("moves") or [m for t in steps[:i] for m in t.get("moves") or []]
            return [*steps[:i], {**s, "moves": [{"from": m["from"], "to": m["to"]} for m in route], "draw": [], "arrows": []}]
    return steps


# Said while the drawing is up and clear without the model.
_PLEASE = r"\s*(?:(?:ok(?:ay)?|please|no|yes|computer|tandem|lookout|系統|系统|請|请|好)[\s,.，。]*)*"
_END = r"(?: (?:please|now|a (?:second|moment|minute)))?\s*[.!。！]*\s*$"
QUICK = [(kind, re.compile(_PLEASE + "(?:" + words + ")" + _END, re.I)) for kind, words in {
    "stop": r"stop(?: it| that| this)?|close(?: it| that| this)?|enough|that'?s enough|got it|thanks|thank you|never ?mind|關掉|关掉|夠了|够了|謝謝|谢谢|懂了|明白了",
    "pause": r"wait|pause|hold on|hang on|等一下|等等|暫停|暂停",
    "go_on": r"go on|continue|carry on|keep going|next|next one|skip(?: this| it)?|resume|繼續|继续|下一個|下一个|下一步",
    "back": r"(?:go )?back|previous|go back one|上一個|上一个|上一步|回去",
    "again": r"again|start over|from the (?:start|beginning|top)|replay|play it again|重來|重来|再來一次|再来一次|從頭|从头",
}.items()]


def quick(text: str) -> str | None:
    if m := next((k for k, r in QUICK if r.match(text)), None):
        return m
    return "stop" if ENOUGH.fullmatch(text.strip()) else None


# The whiteboard covers the screen, so it comes only when it is asked for: by name,
# as a drawing, or as an explanation in detail. Anything else is told in the bubble.
# "用白板" is often heard as 用白瓶 or 用白冰, "in whiteboard" as "in white butt".
_BOARD = r"\b(?:in|on|with|use|using) (?:the |a )?white ?(?:butt?|bored|boat|bird|bought|port)\b|白板|用[白百拜][瓶冰版班斑般搬办辦半](?=\W|$|[讲講解画畫说說来來给給])"
_DRAWN = r"\b(?:white ?board|draw(?:s|ing|n)?|diagrams?|(?:flow ?)?charts?|sketch(?:es)?|visually|visuali[sz]e)\b|" + _BOARD + r"|[画畫]|[图圖]表|示意[图圖]|流程[图圖]|[图圖]解"
_DETAIL = r"\bexplain\b.*\b(?:detail(?:s|ed)?|in[- ]depth|step by step|thoroughly)\b|\bdetailed explanation\b|[详詳][细細].{0,6}(?:解[释釋]|[讲講]|[说說]|介[绍紹])|(?:解[释釋]|[讲講]解?|[说說]明?).{0,6}[详詳][细細]"
_WHY = r"\b(?:explain|how|why|show me)\b|解[释釋]|[讲講]|[说說]明|怎[么麼]|怎樣|怎样|[为為]什[么麼]|原理"
_NOT = r"\b(?:don'?t|do not|not|no|without|stop|close|hide|instead of|why (?:do|did|are|is) (?:you|it|the whiteboard))\b[^.?!]*\b(?:white ?board|draw\w*|diagrams?|charts?|sketch\w*)\b|(?:不要|不用|[别別]|[关關]).{0,6}(?:白板|[画畫]|[图圖])"
ASKED = re.compile(f"{_DRAWN}|{_DETAIL}", re.I)
CLEARLY = re.compile(rf"\bwhite ?board\b|{_BOARD}|{_DETAIL}|(?:{_WHY}).*(?:{_DRAWN})|(?:{_DRAWN}).*(?:{_WHY})", re.I)
NOT = re.compile(_NOT, re.I)
NOTE = ("[Tandem: they asked for this on the whiteboard. Call explain once now, with only a topic and no words. If they do not name the subject, "
        "it is what you were just talking about, spelled out in full. Write the topic in {}.]")
# Without this, one in two of these gets a numbered list: too long for a bubble that shows a sentence at a time.
HOW = re.compile(r"\b(?:how|why) (?:do|does|did|is|are|can|come)\b(?! (?:i|we|you)\b)|\bhow .+ works?\b|\bexplain\b|解[释釋]|原理|怎[么麼]樣?样?(?:工作|运作|運作|起作用|作用|做到|形成)|[为為]什[么麼]", re.I)
BRIEF = "[Tandem: answer in one or two short sentences, under 35 words, with the one idea that makes it click. No list, no steps, no heading. Answer in {}.]"


# What it may say about itself: without this it makes things up.
ME = re.compile(r"\b(?:what(?:'s| is| does)|who|how does|explain|describe|tell me about|draw)\b.*\btandem\b|\b(?:what can you do|who are you|what are you|how do you work)\b"
                r"|tandem.*(?:是什[么麼]|是啥|怎[么麼]|原理|[讲講解介])|(?:介[绍紹]|解[释釋]|[讲講]).*tandem|你是[谁誰]|你(?:能|会|會|可以)(?:做|干|幹)(?:什[么麼]|啥)", re.I)
ABOUT = ("Tandem (also called tandem-ai) is a free, open-source voice and screen assistant for the Mac. It runs on AI models the user picks and can run on their own computers, so no cloud service is needed. "
         "They say \"{}\" and ask; a speech model turns the voice into text; Tandem sends the words and a picture of the screen to a chat model that can see. "
         "The answer comes in a small bubble, or as a drawing on a whiteboard over the screen when they ask for one; it does not speak. When asked, it also opens apps, finds files, searches, writes and edits text, "
         "and, if computer use is switched on, clicks and types. It asks before anything risky.")


def language(text: str) -> str:
    """The one they spoke: left to itself, Qwen turns some English requests into Chinese drawings."""
    han = sum("\u3400" <= c <= "\u9fff" for c in text)
    return "the same Chinese script as their words" if han > 1.5 * len(re.findall(r"[A-Za-z]+", text)) else "English"


def asked(text: str) -> bool:
    """Their own words ask for a drawing (or for the details)."""
    return bool(ASKED.search(text)) and not NOT.search(text)


# People ask in pieces: "explain it on the whiteboard" ... "tiny habits". The second piece stops the
# answer to the first, so what was asked for has to outlive it.
CUT = "(no answer yet: the user went on speaking)"
STOPPED = "(stopped here: the user spoke)"
PENDING = ("[Tandem: just before, they said \"{}\", and nothing has been drawn yet. If their words now go on with that (they name the subject or "
           "correct it), call explain once now, with the full subject as topic, in {}, and no words. If they are about something else, answer that.]")


def pending(turns: list[list[dict]], text: str) -> str:
    """The whiteboard they asked for and did not get: cut off by their own next words, or answered with a question."""
    if NOT.search(text):
        return ""
    for turn in reversed(turns[-4:]):
        said, reply = str(turn[0].get("content") or ""), str(turn[-1].get("content") or "").strip()
        if any(m.get("role") == "tool" and '"drawn": true' in str(m.get("content")) for m in turn) or NOT.search(said):
            return ""
        if reply not in (CUT, STOPPED) and not reply.endswith(("?", "？")):
            return ""  # it was answered
        if CLEARLY.search(said) and asked(said):
            return said
    return ""


# "Explain that", without asking for a drawing: it was otherwise told again in the same words.
THAT = re.compile(r"\W*(?:(?:ok(?:ay)?|yes|yeah|sure|please|just|so|then|can you|could you|好|那|请|請|你|再|能不能|可以)[\s,.，。]*)*"
                  r"(?:explain(?: (?:it|that|more|further))*(?: (?:to|for) me)?|(?:解释|解釋|讲解|講解)(?:一下)?(?:它|那个|那個)?)(?: please| then)?[\s.?!。？！吧吗嗎]*", re.I)
THAT_NOTE = ("[Tandem: this asks for more about what was just being talked about. If that is clear from your last messages, answer in "
             "two or three short sentences, no list, and go a step further, or say it with an everyday example; do not repeat them. If not, ask what they want explained.]")


def note(text: str) -> str:
    """What the model is told beside these words."""
    said = _note(text)
    if not ME.search(text):
        return said
    return f"{said or BRIEF.format(language(text))}\n[About you, true; use only what answers them: {ABOUT.format(wake.word())}]"


def _note(text: str) -> str:
    if THAT.fullmatch(text):
        return THAT_NOTE
    if CLEARLY.search(text) and asked(text):
        return NOTE.format(language(text))
    return BRIEF.format(language(text)) if HOW.search(text) and not asked(text) else ""


def whole(turns: list[list[dict]], text: str) -> str:
    """These words with the ones just before them that got no answer: "Explain." ... "how to get rich"."""
    said = [text]
    for turn in reversed(turns[-3:]):
        if turn[-1].get("content") != CUT:
            break
        said.insert(0, str(turn[0].get("content") or ""))
    return " ".join(said)


def _log(msg: str) -> None:
    print(f"sketch: {msg}", file=sys.stderr, flush=True)


class Sketches:
    def __init__(self, agent):
        self.a = agent
        self.on = False
        self.id = 0
        self.opened = 0.0
        self.topic = ""
        self.asked = ""
        self.script: dict[str, Any] = {}
        self.more = False           # the script is still being written
        self.step = 0               # what the app shows now
        self.at = ""                # the box under the pointer
        self.at_t = -1e9
        self.writer: asyncio.Task | None = None
        self.holder: asyncio.Task | None = None
        self.t0 = 0.0
        self.last: dict[str, Any] | None = None

    # ------------------------------------------------------------- to the app
    async def _send(self, **kw) -> None:
        if path := os.environ.get("LOOKOUT_SKETCH_LOG"):  # what `LookoutApp --sketch FILE.jsonl --film` plays back
            self.t0 = time.monotonic() if not self.script.get("steps") and self.more else self.t0
            with open(path, "a") as f:
                f.write(json.dumps({"at": round(time.monotonic() - self.t0, 3), "event": {"on": True, "id": self.id, **kw}}, ensure_ascii=False) + "\n")
        await self.a.s.emit("live.sketch", on=True, id=self.id, **kw)

    async def _send_script(self, **kw) -> None:
        await self._send(sketch=self.script, more=self.more, **kw)

    async def close(self, tell: bool = True) -> None:
        was, self.on = self.on, False
        for t in (self.writer, self.holder):
            if t is not None and t is not asyncio.current_task():
                t.cancel()
        self.writer = self.holder = None
        if was and tell:
            await self.a.s.emit("live.sketch", on=False, id=self.id)
        if was and hasattr(self.a.backend, "stay_awake"):
            self.a.backend.stay_awake()  # "and what about ...?" right after it needs no wake word

    # ----------------------------------------------------------- from the app
    async def seen(self, d: dict) -> None:
        """Which step the app shows, the box under the pointer, or that it was closed."""
        if d.get("id") != self.id or not self.on:
            return
        if d.get("on") is False:
            await self.close(tell=False)
            return
        if isinstance(d.get("step"), (int, float)):
            self.step = int(d["step"])
        at = str(d.get("at") or "")
        if at:
            self.at, self.at_t = at, 1e18
        elif self.at_t > time.monotonic():  # it just left the box
            self.at_t = time.monotonic()

    def pointed(self) -> str:
        return self.at if time.monotonic() - self.at_t < POINTED_S else ""

    # ---------------------------------------------------------------- drawing
    async def explain(self, topic: str, facts: str = "", again: bool = False, asked: str = "", words: str = "") -> dict:
        if again and self.last is not None:
            await self._open()
            self.script = self.last
            await self._send_script()
            return {"ok": True, "drawn": True, "said": self.words()}
        if self.on and self.more and time.monotonic() - self.opened < TWICE_S and not asked:
            return {"ok": True, "drawn": True}  # it asked for two drawings at once: the first stays
        topic = topic.strip()
        if not topic:
            return {"ok": False, "error": "no topic"}
        await self._open()
        self.topic, self.asked = topic, (asked or words or self.a.user_text or topic).strip()
        self.script, self.more = {"nodes": [], "links": [], "steps": []}, True
        await self._send_script()  # the pen comes out at once
        self.writer = asyncio.get_running_loop().create_task(self._write(facts.strip()))
        me = self.id
        try:
            await asyncio.shield(self.writer)
        except asyncio.CancelledError:
            if self.writer is None or self.id != me or self.writer.cancelled():
                return {"ok": True, "drawn": True, "said": self.words() or topic}  # closed while it was being written
            raise  # the user spoke: the writing goes on
        except Exception as exc:
            _log(f"failed: {type(exc).__name__}: {exc}"[:200])
        if self.id == me and len(self.script["steps"]) < 2:
            await self.close()
            return {"ok": False, "error": "could not make a drawing of it", "next": "Explain it in words instead."}
        return {"ok": True, "drawn": True, "said": self.words()}

    async def _open(self) -> None:
        await self.close(tell=False)
        self.id += 1
        self.opened = time.monotonic()
        self.on, self.more, self.step, self.at, self.at_t = True, False, 0, "", -1e9

    def words(self) -> str:
        return " ".join(str(s["say"]).strip() for s in self.script.get("steps", []))

    async def _write(self, facts: str) -> None:
        t0, sent = time.monotonic(), 0
        ask = f"The user said: {self.asked}\nExplain: {self.topic}"
        ask += f"\nWrite every sentence and label in {language(self.asked)}."
        if lately := getattr(self.a.backend, "lately", lambda: "")():
            ask += f"\nSaid just before (it tells which meaning of a word they mean):\n{lately}"
        if re.search(r"\btandem\b", self.topic, re.I) or ME.search(self.asked):
            facts = f"{facts}\nIf they mean Tandem, the assistant you are, only this is true: {ABOUT.format(wake.word())}".strip()
        if facts:
            ask += f"\nUse this from their screen or the conversation:\n{facts}"
        added: list[dict] = []  # what this writer has put in; answers may stand in between
        try:
            async for raw in self.a.backend.write_json([{"role": "system", "content": WRITE}, {"role": "user", "content": ask}], SCRIPT):
                p = partial(raw)
                steps = finished(p.get("steps", []))
                if len(steps) <= sent or not p.get("nodes"):
                    continue
                if not added:
                    _log(f"first step after {time.monotonic() - t0:.1f} s")
                    self.script.update(title=p.get("title", ""), nodes=[*p["nodes"], *self.script["nodes"]], links=[*p.get("links", []), *self.script["links"]])
                added += steps[sent:]
                self.script["steps"] += steps[sent:]
                sent = len(steps)
                done = bool(steps[-1].get("whole"))
                self.more = not done
                await self._send_script()
                if done:
                    break
        finally:
            if self.more:
                self.more = False
                if added and added[-1] is self.script["steps"][-1] and not added[-1].get("draw") and len(added) > 2:
                    self.script["steps"][-1] = finished([*added[:-1], {**added[-1], "whole": True}])[-1]  # it forgot to say so
                if self.on and self.script["steps"]:
                    await self._send_script()
        _log(f"{sent} steps in {time.monotonic() - t0:.1f} s: {self.topic!r}")
        self.last = self.script

    # ---------------------------------------------------- while it is up
    def listen(self) -> None:
        """The user began to talk: finish the sentence, then wait for them."""
        if self.on and (self.holder is None or self.holder.done()):
            self.holder = asyncio.get_running_loop().create_task(self._hold())

    async def _hold(self) -> None:
        await self._send(hold=True)
        await asyncio.sleep(HOLD_S)
        while self.a.backend.occupied():
            await asyncio.sleep(HOLD_S)
        await self._send(hold=False)

    async def divert(self, text: str) -> str | None:
        """What the user said while the drawing is up. None: it is not about the drawing."""
        if not self.on:
            return None
        if kind := quick(text):
            return await self._do(kind)
        await self._send(heard=text[:200])
        me, sent, kind, topic, said = self.id, 0, "", "", []
        t0 = time.monotonic()
        # Where the answer goes, and which box is meant, as it was when they spoke.
        async for raw in self.a.backend.write_json([{"role": "system", "content": REPLY}, {"role": "user", "content": self._state(text)}], ANSWER):
            p = partial(raw)
            kind = p.get("kind") or kind
            topic = p.get("topic") or topic
            if kind and kind != "question" and (topic or kind != "new"):
                break
            steps = [{**s, "whole": False} for s in p.get("steps", [])]
            if len(steps) <= sent:
                continue
            if self.id != me or not self.on:
                return " ".join(said)
            if not sent:
                _log(f"answer after {time.monotonic() - t0:.1f} s to {text[:60]!r}")
                have = {n["id"] for n in self.script["nodes"]}
                self.script["nodes"] += [{**n, "extra": True} for n in p.get("nodes", []) if n["id"] not in have]
                self.script["links"] += p.get("links", [])
                spot = min(self.step + 1, len(self.script["steps"]))
            for s in self._placed(steps[sent:], spot):
                self.script["steps"].insert(spot, s)
                spot += 1
                said.append(str(s["say"]).strip())
            await self._send_script(now=not sent)
            sent = len(steps)
        if kind == "question":
            return " ".join(said) if said else None
        _log(f"{kind or 'nothing'}: {text[:60]!r}")
        if kind == "ignore":
            return ""
        if kind == "new":
            out = await self.explain(topic or text, f"The drawing before this one was about: {self.topic}. They want something else now.", asked=text)
            return out.get("said")
        if kind in ("other", ""):
            await self.close()
            return None
        return await self._do(kind)

    def _placed(self, steps: list[dict], spot: int) -> list[dict]:
        """An answer about a box that is not drawn yet, or about none, goes where the talk is now."""
        before = self.script["steps"][:spot]
        there = {i for s in [*before, *steps] for i in s.get("draw") or []}
        focus = next((i for s in reversed(before) for i in [s.get("at"), *reversed(s.get("draw") or [])] if i in there), "")
        return [s if s.get("draw") or s.get("at") in there else {**s, "at": focus} for s in steps]

    async def _do(self, kind: str) -> str:
        if kind == "stop":
            await self.close()
        else:
            await self._send(do=kind)
        return ""

    def _state(self, text: str) -> str:
        names = {n["id"]: n["label"] for n in self.script["nodes"]}
        steps = self.script["steps"]
        i = min(self.step, max(0, len(steps) - 1))
        drawn = [id_ for s in steps[:i + 1] for id_ in s.get("draw") or []]
        at = self.pointed()
        return "\n".join([
            f"You are explaining: {self.topic}",
            "The boxes: " + json.dumps(names, ensure_ascii=False),
            "Drawn so far: " + (", ".join(dict.fromkeys(drawn)) or "nothing"),
            "Said so far: " + " ".join(str(s["say"]) for s in steps[:i]),
            f"The sentence on the screen now: {steps[i]['say'] if steps else ''}",
            "Still to come: " + " ".join(str(s["say"]) for s in steps[i + 1:]),
            f"The pointer is on: {names.get(at, at)} ({at})" if at else "The pointer is on no box.",
            f"The user says: {text}"])
