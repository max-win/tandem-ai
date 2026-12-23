"""Studio Live backend: local STT + Qwen4, watch-only (offline, mocked HTTP)."""
import asyncio
import time
import json

import httpx
import pytest

import lookout.live as live
from lookout.live.agent import WATCH_ONLY_TOOLS
from lookout.live.base import LiveEvent
from lookout.live.studio import StudioLiveBackend, create
from test_live import FIXTURE, jpeg, local_session, silence, tone

from lookout.types import Frame, ToolSpec


class Studio:
    """Mock Studio: Qwen4 on /chat/completions; speech goes to FakeStream."""

    def __init__(self, heard="Where is the search button?", replies=None):
        self.heard = heard
        self.replies = list(replies or [])
        self.chats: list[dict] = []
        self.headers: list[httpx.Headers] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.headers.append(req.headers)
        body = json.loads(req.content)
        self.chats.append(body)
        msg = self.replies.pop(0) if self.replies else {"role": "assistant", "content": "Done."}
        if body.get("stream"):
            return httpx.Response(200, content=sse(msg), headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={"choices": [{"message": msg}]})


def sse(msg: dict, size: int = 7) -> bytes:
    """The message as llama.cpp streams it: content in small pieces, then each
    tool call split into name and arguments deltas."""
    deltas = []
    text = msg.get("content") or ""
    deltas += [{"content": text[i:i + size]} for i in range(0, len(text), size)]
    for i, c in enumerate(msg.get("tool_calls") or []):
        fn = c["function"]
        deltas.append({"tool_calls": [{"index": i, "id": c.get("id"), "type": "function",
                                       "function": {"name": fn["name"], "arguments": ""}}]})
        args = fn.get("arguments") or ""
        deltas += [{"tool_calls": [{"index": i, "function": {"arguments": args[j:j + size]}}]}
                   for j in range(0, len(args), size)]
    lines = [f"data: {json.dumps({'choices': [{'delta': d}]})}\n\n" for d in deltas]
    return ("".join(lines) + "data: [DONE]\n\n").encode()


class FakeStream:
    """The streaming STT service: records each utterance's audio, answers studio.heard."""

    def __init__(self, studio):
        self.studio = studio
        studio.streams = [*getattr(studio, "streams", []), self]
        self.utterances: list[bytes] = []
        self.cur: bytearray | None = None
        self.rates: list[int] = []

    async def connect(self):
        pass

    def begin(self, rate, preroll=b""):
        self.rates.append(rate)
        self.cur = bytearray(preroll)

    def feed(self, pcm):
        if self.cur is not None:
            self.cur += pcm

    def cancel(self):
        self.cur = None

    def end(self):
        f = asyncio.get_running_loop().create_future()
        self.utterances.append(bytes(self.cur or b""))
        self.cur = None
        f.set_result(self.studio.heard)
        return f

    async def result(self, f, pcm, rate):
        sent = self.utterances[-1]  # everything heard was streamed, but for the silence after an early start
        assert pcm.startswith(sent) and not any(pcm[len(sent):])
        return await f

    async def transcribe(self, pcm, rate):
        return self.studio.heard

    async def close(self):
        pass


def backend(studio, **kw):
    return StudioLiveBackend(
        api_key="k", chat_url="http://studio:8083/v1", stt_url="ws://studio:8093",
        stt=FakeStream(studio), silence_ms=300, transport=httpx.MockTransport(studio), **kw,
    )


def point_then_text():
    return [
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "point", "arguments": json.dumps({"target": "Search button"})}}]},
        {"role": "assistant", "content": "Click the Search button to the right of the field."},
    ]


def speak(feed, *chunks):
    for chunk in chunks:
        for i in range(0, len(chunk), 1920):
            feed(chunk[i : i + 1920])


def test_make_backend_studio_spec(monkeypatch):
    b = live.make_backend("studio:qwen4-35b-a3b", None)
    assert isinstance(b, StudioLiveBackend) and b.name == "studio:qwen4-35b-a3b"
    assert b.silence_s == 0.5
    asyncio.run(b.close())


def test_backend_turn_sends_screen_and_returns_text():
    studio = Studio(replies=[{"role": "assistant", "content": "It is at the top right."}])

    async def run():
        b = backend(studio)
        await b.connect("sys", [])
        await b.send_frame(Frame(jpeg(), 1280, 831, 0.0))
        for chunk in (tone(0.6), silence(0.5)):
            for i in range(0, len(chunk), 1920):
                await b.send_audio(chunk[i : i + 1920], 24000)
        await asyncio.wait_for(b.turn, 5)
        await b.close()
        return [(e.kind, e.text) async for e in b.events()], b

    events, b = asyncio.run(run())
    kinds = [k for k, _ in events if k != "awake"]
    assert kinds[:2] == ["activity", "activity"]
    assert ("transcript_in", "Where is the search button?") in events
    assert "".join(e[1] for e in events if e[0] == "transcript_out") == "It is at the top right."
    assert "turn_complete" in kinds and kinds[-1] == "closed"
    chat = studio.chats[0]
    assert chat["chat_template_kwargs"] == {"enable_thinking": False}
    parts = chat["messages"][-1]["content"]
    assert parts[0]["text"] == "Where is the search button?"
    assert parts[-1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert all(h["x-client"] == "lookout-live" and h["authorization"] == "Bearer k" for h in studio.headers)
    assert b.history[-1] == {"role": "assistant", "content": "It is at the top right."}


def test_short_noise_is_ignored_and_speech_interrupts_a_reply():
    studio = Studio()

    async def run():
        b = backend(studio)
        await b.connect("sys", [])
        await b.send_audio(tone(0.04), 24000)  # a click
        for _ in range(10):
            await b.send_audio(silence(0.04), 24000)
        assert b.turn is None
        job = b.turn = asyncio.get_running_loop().create_task(asyncio.sleep(10))  # a job in progress
        await b.send_audio(tone(0.04), 24000)  # a cough: the job goes on
        for _ in range(10):
            await b.send_audio(silence(0.04), 24000)
        await asyncio.sleep(0.05)
        kept = not job.done() and b.turn is job
        await b.close()
        return [e.kind async for e in b.events()], kept

    kinds, kept = asyncio.run(run())
    assert kept and "interrupted" not in kinds
    assert not studio.chats


def test_watch_only_agent_points_and_shows_the_reply(monkeypatch):
    studio = Studio(replies=point_then_text())
    sent = []

    class WS:
        async def send(self, m):
            sent.append(json.loads(m) if isinstance(m, str) else m)

    async def run():
        s, _ = local_session()
        s.ws, s.local = WS(), False
        monkeypatch.setattr(live, "make_backend", lambda *a, **k: backend(studio))
        await s.live_start("studio:qwen4-35b-a3b")
        a = s.live
        speak(lambda pcm: s.media(bytes([2]) + b"\0" * 12 + pcm), tone(0.6), silence(0.7))
        for _ in range(100):
            if any(m.get("type") == "say" for m in sent if isinstance(m, dict)):
                break
            await asyncio.sleep(0.05)
        acted = await a.tool_act(['click @"Search button"'])
        await a._tool(LiveEvent("tool_call", call_id="x", name="act", args={"lines": ['click @"Search button"']}))
        refused = a.trace[-1]["result"]
        trace, tools = a.trace, set(t["function"]["name"] for t in a.backend.tools)
        await s.live_stop()
        return acted, refused, trace, tools

    acted, refused, trace, tools = asyncio.run(run())
    msgs = [m for m in sent if isinstance(m, dict)]
    says = [m["data"]["text"] for m in msgs if m["type"] == "say"]
    inks = [m["data"] for m in msgs if m["type"] == "ink.draw"]
    assert says == ["Click the Search button to the right of the field."]
    assert inks and inks[0]["shape"] == "mark" and inks[0]["ttl_ms"] >= 3000
    assert tools == WATCH_ONLY_TOOLS == {"point", "write", "edit", "open_app", "quit_app", "undo", "place_cursor", "focus", "focus_field", "submit", "search_files", "show_file", "web_search", "search_notes", "shell", "watch_agent", "guide", "explain", "remember"}
    assert not acted["ok"] and "computer use is off" in acted["error"]
    assert "unknown tool" in refused["error"]
    # pointing never blocks the words: the follow-up asks for the sentence with tools off
    tool_msg = studio.chats[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and json.loads(tool_msg["content"])["shown"] is True
    assert "tools" not in studio.chats[1] and len(studio.chats) == 2
    assert not any(m["type"].startswith("computer.") for m in msgs)


def test_words_and_point_in_one_reply_cost_one_call():
    studio = Studio(replies=[{"role": "assistant", "content": "It is the **red** button.", "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "point", "arguments": json.dumps({"target": "close button"})}}]}])

    async def run():
        b = backend(studio)
        await b.connect("sys", [])
        b._start_turn(text="where is close?")
        await asyncio.wait_for(b.turn, 5)
        await b.close()
        return [(e.kind, e.text, e.name) async for e in b.events()]

    events = asyncio.run(run())
    assert len(studio.chats) == 1
    assert ("tool_call", "", "point") in events
    assert "".join(e[1] for e in events if e[0] == "transcript_out") == "It is the red button."


def _call(cid, name, **args):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def test_write_waits_for_its_result_and_the_model_can_retry():
    """A failed write goes back to the model (it asks the user to click); a
    retry in the same turn is allowed, and the final words come after it."""
    studio = Studio(replies=[
        {"role": "assistant", "content": "Writing it now.", "tool_calls": [_call("w1", "write", text="Hello")]},
        {"role": "assistant", "content": None, "tool_calls": [_call("w2", "write", text="Hello")]},
        {"role": "assistant", "content": "Done: I wrote Hello."},
    ])
    results = iter([{"ok": False, "error": "no_text_field: TextEdit has no focused text field"}, {"ok": True, "written": True}])

    async def run():
        b = backend(studio)
        await b.connect("sys", [ToolSpec("write", "w", {"type": "object"})])
        b._start_turn(text="write hello")
        events = []
        async for e in b.events():
            events.append((e.kind, e.text, e.name, e.call_id))
            if e.kind == "tool_call":
                await b.send_tool_result(e.call_id, e.name, next(results))
            if e.kind == "turn_complete":
                break
        await b.close()
        return events

    events = asyncio.run(run())
    assert [e[3] for e in events if e[0] == "tool_call"] == ["w1", "w2"]
    assert "".join(e[1] for e in events if e[0] == "transcript_out") == "Writing it now.\n\nDone: I wrote Hello."
    assert len(studio.chats) == 3 and "tools" in studio.chats[1] and "tools" in studio.chats[2]
    first = studio.chats[1]["messages"][-1]
    assert first["role"] == "tool" and "no_text_field" in first["content"]


def test_claimed_action_without_a_tool_call_is_retried_and_kept_in_history():
    """"I opened Calculator" with no open_app call did nothing: the model is
    told so once and calls the tool. The call and its result stay in the
    history, so later turns do not learn to claim actions without them."""
    studio = Studio(replies=[
        {"role": "assistant", "content": "I opened the Calculator app for you."},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "o1", "type": "function", "function": {"name": "open_app", "arguments": json.dumps({"name": "Calculator"})}}]},
        {"role": "assistant", "content": "Calculator is open."},
    ])

    async def run():
        b = backend(studio)
        await b.connect("sys", [ToolSpec("open_app", "o", {"type": "object"})])
        b._start_turn(text="open calculator")
        events = []
        async for e in b.events():
            events.append((e.kind, e.text, e.name))
            if e.kind == "tool_call":
                await b.send_tool_result(e.call_id, e.name, {"ok": True})
            if e.kind == "turn_complete":
                break
        await b.close()
        return events, b

    events, b = asyncio.run(run())
    assert [e[2] for e in events if e[0] == "tool_call"] == ["open_app"]
    assert "".join(e[1] for e in events if e[0] == "transcript_out") == "Calculator is open."  # the false claim never shows
    assert "did not call any tool" in studio.chats[1]["messages"][-1]["content"]
    roles = [m["role"] for m in b.history]
    assert roles == ["user", "assistant", "tool", "assistant"]
    assert b.history[1]["tool_calls"][0]["function"]["name"] == "open_app"
    assert "did not call" not in json.dumps(b.history)


def test_edit_rounds_are_limited():
    studio = Studio(replies=[
        {"role": "assistant", "content": None, "tool_calls": [_call(f"e{i}", "edit", find="x", replace="y")]} for i in range(3)
    ] + [{"role": "assistant", "content": "I could not find that text."}])

    async def run():
        b = backend(studio)
        await b.connect("sys", [ToolSpec("edit", "e", {"type": "object"})])
        b._start_turn(text="change x to y")
        async for e in b.events():
            if e.kind == "tool_call":
                await b.send_tool_result(e.call_id, e.name, {"ok": False, "error": "not_found"})
            if e.kind == "turn_complete":
                break
        await b.close()

    asyncio.run(run())
    assert len(studio.chats) == 4 and "tools" not in studio.chats[-1]


def test_clean_reply_strips_markdown():
    from lookout.live.studio import clean_reply
    assert clean_reply("**Settings** is open.\n- Click *General*") == "Settings is open.\n• Click *General*"
    assert clean_reply("## Steps\n\n\n1. Open it.\n2. Click `Save`.") == "Steps\n\n1. Open it.\n2. Click Save."


def test_long_replies_are_not_cut():
    from lookout.live.agent import REPLY_MAX

    assert REPLY_MAX >= 8000


def test_noise_gate_follows_a_noisy_room():
    from lookout.live.studio import NoiseGate

    g = NoiseGate()
    fan = tone(0.04, amp=0.03)  # rms ~0.02, above the quiet-room level
    assert g(fan, False)  # a fan louder than the quiet-room level reads as speech at first
    for _ in range(100):  # 4 s of fan
        g(fan, False)
    assert not g(fan, False)  # the floor has caught up: the fan is now noise
    assert g(tone(0.04), False)  # real speech still opens the gate


def _pointer(find_result=None):
    from types import SimpleNamespace

    from lookout.live.agent import LiveAgent
    from lookout.types import Frame, ToolSpec

    drawn, asked = [], []

    async def emit(kind, **kw):
        drawn.append((kind, kw))

    async def find(target, wait_s=0):
        asked.append(target)
        return find_result

    agent = object.__new__(LiveAgent)
    frame = Frame(b"", 1280, 800, 0.0)
    agent.s = SimpleNamespace(emit=emit, ring=SimpleNamespace(newest=lambda: frame))
    agent.resolver = SimpleNamespace(find=find)
    return agent, drawn, asked


def test_point_with_model_coordinates_draws_at_once():
    agent, drawn, asked = _pointer()
    r = asyncio.run(agent.tool_point("Wi-Fi icon", x=850, y=15))
    assert r["found"] and asked == []  # no resolver round trip
    (kind, kw), = drawn
    assert kind == "ink.draw" and kw["params"] == {"x": 1088 - 22, "y": 12 - 22, "w": 44, "h": 44}


def test_point_without_coordinates_uses_the_resolver():
    agent, drawn, asked = _pointer(find_result=None)
    r = asyncio.run(agent.tool_point("close button", x=5000, y=None))  # junk coords ignored
    assert asked == ["close button"] and r == {"ok": True, "found": False, "target": "close button"} and drawn == []


def test_without_a_frame_the_model_is_told_it_cannot_see():
    b = StudioLiveBackend(api_key="k", chat_url="http://s/v1", stt_url="http://s/v1")
    texts = [c["text"] for c in b._user_message("what is open?")["content"] if c["type"] == "text"]
    assert any("No screen image" in t for t in texts)


def test_typed_turn_waits_briefly_for_the_first_frame():
    async def run():
        b = StudioLiveBackend(api_key="k", chat_url="http://s/v1", stt_url="http://s/v1")
        f = Frame(jpeg=jpeg(64, 48), width=64, height=48, t=0.0)

        async def later():
            await asyncio.sleep(0.2)
            await b.send_frame(f)

        t = asyncio.create_task(later())
        await b._await_frame(timeout=2)
        await t
        assert b.frame is f
        await b._http.aclose()
    asyncio.run(run())


def test_reply_streams_cleaned_words_and_holds_a_false_claim():
    from lookout.live.studio import ReplyStream

    async def run(chunks, finish):
        q = asyncio.Queue()
        s = ReplyStream(q)
        raw = ""
        for c in chunks:
            raw += c
            await s.feed(raw)
        await s.finish(raw)
        out = []
        while not q.empty():
            out.append(q.get_nowait().text)
        return out

    out = asyncio.run(run(["Open the **Fi", "le** menu, then:\n- ", "choose Export", " as PDF."], None))
    assert len(out) > 1 and "".join(out) == "Open the File menu, then:\n• choose Export as PDF."
    assert asyncio.run(run(["I opened", " Calculator for you."], None)) == []


def test_wake_word_is_found_at_either_end_only():
    from lookout.live import wake
    assert wake.strip("Computer, what time is it?") == "what time is it?"
    assert wake.strip("hey computer open finder") == "open finder"
    assert wake.strip("系統，現在幾點？") == "現在幾點？"
    assert wake.strip("What's this error, computer?") == "What's this error"
    assert wake.strip("Computer.") == "" and wake.strip("嗯 系統") == ""
    for other in ("computers are great", "my computer is slow", "restart the computer"):
        assert wake.strip(other) is None
    assert wake.ack("系統") == "嗯？" and wake.ack("computer") == "Yes?"


def _open_mic_turn(heard, *, after_reply=False, engaged_ago=None, voiced=0.5):
    """One open-mic utterance with the wake word on; returns the events and the chats sent."""
    from lookout.live import wake
    wake.WAKE_OFF.unlink(missing_ok=True)
    studio = Studio(heard=heard, replies=[{"role": "assistant", "content": "Sure."}])

    async def run():
        b = backend(studio)
        await b.connect("sys", [])
        if after_reply:
            b._engaged_t = time.monotonic()
        if engaged_ago is not None:
            b._engaged_t = time.monotonic() - engaged_ago
        for chunk in (tone(voiced), silence(0.6)):
            for i in range(0, len(chunk), 1920):
                await b.send_audio(chunk[i : i + 1920], 24000)
        for _ in range(50):
            await asyncio.sleep(0.02)
        if b.turn is not None:
            await asyncio.wait_for(b.turn, 5)
        await b.close()
        return [(e.kind, e.text) async for e in b.events()]

    return asyncio.run(run()), studio


def test_open_mic_ignores_speech_without_the_wake_word():
    events, studio = _open_mic_turn("I was just talking to my friend")
    assert not studio.chats and "transcript_in" not in [k for k, _ in events]
    assert [t for k, t in events if k == "hint"] == ["Say “Computer” first"]  # shown, then hidden by the app


def test_the_conversation_stays_open_until_it_has_been_quiet():
    from lookout.live import wake
    _, studio = _open_mic_turn("and the other one?", engaged_ago=wake.ENGAGED_S / 2)
    assert studio.chats
    events, studio = _open_mic_turn("and the other one?", engaged_ago=wake.ENGAGED_S + 1)
    assert not studio.chats


def test_a_note_from_lookout_does_not_keep_the_conversation_open():
    studio = Studio(replies=[{"role": "assistant", "content": "Waiting."}])

    async def run():
        b = backend(studio)
        await b.connect("sys", [])
        await b.send_note("[Tandem: the agent you watch looks done]")
        await asyncio.wait_for(b.turn, 5)
        engaged = b._engaged_t
        await b.send_text("hi")
        await asyncio.wait_for(b.turn, 5)
        await b.close()
        return engaged, b._engaged_t

    before, after = asyncio.run(run())
    assert before is None and after is not None


def test_wake_word_starts_a_turn_with_the_rest_of_the_sentence():
    events, studio = _open_mic_turn("Computer, where is the search button?")
    assert studio.chats[0]["messages"][-1]["content"][0]["text"] == "where is the search button?"


def test_wake_word_alone_is_answered_and_opens_the_follow_up_window():
    events, studio = _open_mic_turn("系統")
    assert not studio.chats and ("transcript_in", "系統") in events


def test_a_follow_up_needs_no_wake_word():
    _, studio = _open_mic_turn("and the other one?", after_reply=True)
    assert studio.chats


def test_speech_during_a_long_job_needs_no_wake_word_and_keeps_what_was_done():
    """Mid-job, long after the last reply: "stop" is heard without the wake word,
    stops the job, and the steps it already took stay in the history."""
    from lookout.live import wake
    wake.WAKE_OFF.unlink(missing_ok=True)
    studio = Studio(heard="stop, not that one")
    step = [{"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function",
             "function": {"name": "act", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "ok"}]

    async def run():
        b = backend(studio)
        await b.connect("sys", [])
        asked = []

        async def respond(text, extra=""):
            asked.append(text)
            b._steps = list(step) if len(asked) == 1 else []
            if len(asked) == 1:
                await asyncio.sleep(10)  # a long job
            return "OK."

        async def nothing(*a, **k):
            return ""

        b.respond = respond
        b._await_frame = b._context_block = nothing
        await b.send_text("open the first link")
        await asyncio.sleep(0.05)
        b._engaged_t = None  # as if the conversation had gone quiet long ago
        for chunk in (tone(0.5), silence(0.6)):
            for i in range(0, len(chunk), 1920):
                await b.send_audio(chunk[i : i + 1920], 24000)
        for _ in range(50):
            await asyncio.sleep(0.02)
        await asyncio.wait_for(b.turn, 5)
        await b.close()
        return [(e.kind, e.text) async for e in b.events()], b._turns, asked

    events, turns, asked = asyncio.run(run())
    assert asked == ["open the first link", "stop, not that one"]
    assert "interrupted" in [k for k, _ in events]
    assert turns[0][0]["content"] == "open the first link" and turns[0][1]["tool_calls"]
    assert turns[0][-1]["content"].startswith("(stopped")
    assert turns[1][0]["content"] == "stop, not that one"


def test_computer_use_switch_adds_act_find_check(monkeypatch):
    from lookout.live.agent import ACT_PROMPT, ACT_TOOL_NAMES

    studio = Studio(replies=point_then_text())
    ran = []

    async def run():
        s, _ = local_session()
        monkeypatch.setattr(live, "make_backend", lambda *a, **k: backend(studio))

        async def live_act(lines):
            ran.extend(lines)
            return ["ok"]

        s.live_act = live_act
        await s.live_start("studio:qwen4-35b-a3b", act=True)
        a = s.live
        tools = set(t["function"]["name"] for t in a.backend.tools)
        system = a.backend.system
        await a._tool(LiveEvent("tool_call", call_id="x", name="act", args={"lines": ["press cmd+a"]}))
        result = a.trace[-1]["result"]
        await s.live_stop()
        return a.can_act, tools, system, result

    can_act, tools, system, result = asyncio.run(run())
    assert can_act and ACT_TOOL_NAMES == {"act", "find", "check"}
    assert tools == WATCH_ONLY_TOOLS | ACT_TOOL_NAMES
    assert system.startswith(ACT_PROMPT[:200]) and "ONE act call" in system and "never click" not in system
    assert ran == ["press cmd+a"] and result.get("ok") is not False


def test_computer_use_off_keeps_watch_tools(monkeypatch):
    studio = Studio(replies=point_then_text())

    async def run():
        s, _ = local_session()
        monkeypatch.setattr(live, "make_backend", lambda *a, **k: backend(studio))
        await s.live_start("studio:qwen4-35b-a3b", act=False)
        a = s.live
        tools = set(t["function"]["name"] for t in a.backend.tools)
        await s.live_stop()
        return a.can_act, tools

    can_act, tools = asyncio.run(run())
    assert not can_act and tools == WATCH_ONLY_TOOLS


def test_tool_call_markup_is_never_shown():
    from lookout.live.studio import clean_reply, strip_tool_markup

    leaked = 'Opening it.\n<tool_call>\n<function=focus>\n<parameter=app>\nFixtureApp"\n</parameter>\n</function>'
    assert strip_tool_markup(leaked) == "Opening it."
    assert clean_reply(leaked) == "Opening it."
    assert clean_reply("<tool_call>\n<function=focus>") == ""


def test_act_target_with_a_trailing_word_still_runs():
    # Real session: click @"Search or enter website name" field -> "invalid command batch"
    import asyncio
    from types import SimpleNamespace
    from lookout.live.agent import LiveAgent
    from lookout.live.resolve import Found

    a = LiveAgent.__new__(LiveAgent)
    a.refs = {}
    a._ref = lambda f: None
    a.named = {}
    a.resolver = SimpleNamespace(find=lambda d: asyncio.sleep(0, Found(x=678, y=48, label=d, via="ax", ms=1)))
    a.s = SimpleNamespace(ring=SimpleNamespace(newest=lambda: SimpleNamespace(width=1280, height=800)), front_window=lambda: [100, 0, 1000, 600])
    line, err = asyncio.run(a._resolve_line('click @"Search or enter website name" field'))
    assert err is None and line == "click 678 48"
    line, err = asyncio.run(a._resolve_line('scroll @"results" 0 5'))
    assert err is None and line == "scroll 600 300 0 480"  # the middle of the window in use
    line, err = asyncio.run(a._resolve_line("scroll 0 10"))
    assert err is None and line == "scroll 600 300 0 480"
    assert asyncio.run(a._resolve_line("scroll up"))[0] == "scroll 600 300 0 -480"
    assert asyncio.run(a._resolve_line("scroll 0 300"))[0] == "scroll 600 300 0 300"
    line, err = asyncio.run(a._resolve_line('double click @menubar "View"'))
    assert err is None and line == "double 678 48"


def test_send_and_confirm_need_the_users_words():
    from lookout.live.agent import asked_for, consequential

    assert consequential("AXButton 'Send'") == "send"
    assert consequential("Confirm button") == "confirm"
    for name in ("Empty Trash", "Unsubscribe", "Uninstall", "Log Out", "Sign out"):
        assert consequential(name), name
    for name in ("Search", "Multiply", "Downloads", "Formatting"):
        assert not consequential(name), name
    assert consequential("AXLink 'Pixel result 1'") is None
    assert consequential("Search button") is None
    assert not asked_for("send", "Mm-hmm, ruech mal.")
    assert asked_for("send", "click the Send button")
    assert asked_for("send", "发送吧")
    assert asked_for("confirm", "ok confirm it")


# ------------------------------------------------------------- early start
def test_opening_needs_an_installed_app_and_more_words():
    from lookout.live.early import opening
    apps = {"safari": "Safari", "notes": "Notes", "google chrome": "Google Chrome", "google chrome canary": "Google Chrome Canary"}
    yes = {"Open Safari and search for shoes": "Safari", "please open up the Notes app, and write": "Notes",
           "can you open Google Chrome Canary then go": "Google Chrome Canary", "open the browser and find": "browser",
           "打開Safari然後搜尋": "Safari", "Switch to Notes and then": "Notes"}
    for text, name in yes.items():
        assert opening(text, apps) == name, text
    for text in ("Open Safari", "Open Safari.", "Open Safari and", "don't open Safari and leave it", "How do I open Safari and search",
                 "Open Safaris and look", "Open Safari and no wait Notes", "Open the file and read it", "quit Safari and open Notes", ""):
        assert opening(text, apps) is None, text


def _early_run(script, replies, heard="open the menu", opened=None, partial=None):
    """Feeds `script` (audio chunks, or a function called between them) on an open conversation."""
    studio = Studio(heard=heard, replies=replies)

    async def run():
        b = backend(studio)
        b.silence_s = 0.5
        await b.connect("sys", [])
        b.frame = Frame(t=0.0, jpeg=b"x", width=10, height=10)
        b._engage()
        log = []

        async def answer():
            async for e in b.events():
                log.append((e.kind, e.text or e.name))
                if e.kind == "tool_call":
                    await b.send_tool_result(e.call_id, e.name, {"ok": True})
        reader = asyncio.create_task(answer())
        for step in script:
            if callable(step):
                await step(b, studio, log)
                continue
            for i in range(0, len(step), 1920):
                await b.send_audio(step[i : i + 1920], 24000)
        for _ in range(100):
            await asyncio.sleep(0.01)
            if b.turn is not None and b.turn.done():
                break
        lat = list(b.latency)
        turns = b._turns
        await b.close()
        await reader
        return log, lat, turns

    return (*asyncio.run(run()), studio)


def test_the_model_starts_at_the_first_pause_but_its_answer_waits():
    async def paused(b, studio, log):
        await asyncio.sleep(0.1)
        assert len(studio.chats) == 1  # already asked
        assert not [k for k, _ in log if k in ("transcript_out", "transcript_in", "tool_call")]  # nothing shown or done

    log, lat, turns, studio = _early_run([tone(0.5), silence(0.24), paused, silence(0.4)],
                                         [{"role": "assistant", "content": "It is the third one."}])
    kinds = [k for k, _ in log]
    assert len(studio.chats) == 1 and lat[0]["early"] == 1
    assert kinds.index("transcript_in") < kinds.index("transcript_out")
    assert "".join(t for k, t in log if k == "transcript_out") == "It is the third one."
    assert turns[-1][-1]["content"] == "It is the third one."


def test_going_on_after_the_pause_throws_the_early_answer_away():
    async def paused(b, studio, log):
        await asyncio.sleep(0.1)
        studio.heard = "open the menu and pick Save"

    call = {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "open_app", "arguments": "{\"name\": \"Wrong\"}"}}]}
    log, lat, _, studio = _early_run([tone(0.5), silence(0.24), paused, tone(0.4), silence(0.6)],
                                     [call, {"role": "assistant", "content": "Done with it."}])
    assert "tool_call" not in [k for k, _ in log]  # the first answer's action never ran
    assert [t for k, t in log if k == "transcript_in"] == ["open the menu and pick Save"]
    assert "".join(t for k, t in log if k == "transcript_out") == "Done with it."
    whole = studio_utterances(studio)
    assert len(whole[-1]) > len(whole[0])  # the whole sentence was sent again


def studio_utterances(studio):
    return studio.streams[-1].utterances


def test_an_app_named_mid_sentence_opens_while_you_talk(monkeypatch):
    from lookout.live import early
    monkeypatch.setattr(early, "installed", lambda: {"safari": "Safari"})

    async def talking(b, studio, log):
        await b._partial("Open Safari")
        await b._partial("Open Safari and look")
        await b._partial("Open Safari and look for")
        await asyncio.sleep(0.05)
        assert [t for k, t in log if k == "tool_call"] == ["open_app"]  # once, and before the sentence ends
        assert b._speaking

    log, _, turns, studio = _early_run([tone(0.5), talking, tone(0.3), silence(0.6)],
                                       [{"role": "assistant", "content": "Safari is ready."}],
                                       heard="Open Safari and look for shoes")
    sent = studio.chats[-1]["messages"]
    assert [m["role"] for m in sent[-3:]] == ["user", "assistant", "tool"]  # the model knows it is open
    assert [m["role"] for m in turns[-1]] == ["user", "assistant", "tool", "assistant"]


def test_nothing_opens_early_without_the_wake_word():
    async def talking(b, studio, log):
        b._engaged_t = None
        from lookout.live import wake
        wake.WAKE_OFF.unlink(missing_ok=True)
        b._was_open = False  # these words began with the wake word on
        await b._partial("Open Finder and look for")
        assert not b._opened
        await b._partial("Computer, open Finder and look for")
        assert len(b._opened) == 1

    _early_run([tone(0.5), talking], [])


def test_a_full_screen_browsers_toolbar_and_page_are_one_window():
    from lookout.server.session import Session
    s = object.__new__(Session)
    s.front_menus = []
    for wins in ([[0, 24, 1280, 117], [0, 115, 1280, 713]], [[0, 115, 1280, 713], [0, 24, 1280, 117]]):
        s.front_windows = wins
        assert s.front_window() == [0, 24, 1280, 804]
    s.front_windows = [[100, 100, 400, 100], [0, 300, 1280, 500]]  # two separate windows
    assert s.front_window() == [100, 100, 400, 100]


def test_a_scroll_that_moves_nothing_is_not_called_done():
    from types import SimpleNamespace
    import io
    from PIL import Image, ImageDraw
    from lookout.live.agent import LiveAgent

    def frame(y):
        im = Image.new("RGB", (800, 600), "white")
        for i in range(12):
            ImageDraw.Draw(im).rectangle((100, i * 50 + y, 600, i * 50 + y + 15), fill="black")
        b = io.BytesIO()
        im.save(b, "JPEG")
        return Frame(b.getvalue(), 800, 600, 0.0)

    for after, moved in ((frame(0), False), (frame(25), True)):
        now = [frame(0)]

        async def act(lines):
            now[0] = after
            return [lines[0] + " (ok)"]

        async def settled():
            return True
        a = object.__new__(LiveAgent)
        a.can_act, a.act_lock, a.settle, a.refs, a.named, a.listed_t = True, asyncio.Lock(), settled, {}, {}, 0.0
        a.s = SimpleNamespace(ring=SimpleNamespace(newest=lambda: now[0]), live_act=act, clock=SimpleNamespace(now=lambda: 0.0),
                              front_window=lambda: [0, 0, 800, 600])
        r = asyncio.run(a.tool_act(["scroll down"]))
        assert r["ok"] is moved and ("Do not say you scrolled" in r.get("error", "")) is not moved


def test_showing_more_posts_is_not_posting():
    from lookout.live.agent import consequential
    assert consequential("AXButton 'Show 35 posts'") is None and consequential("AXButton 'Post'") == "post"


def _awake_log(steps):
    """The awake events while `steps(b)` runs with the wake word on."""
    from lookout.live import wake
    wake.WAKE_OFF.unlink(missing_ok=True)
    studio = Studio(heard="and the other one?", replies=[{"role": "assistant", "content": "Sure."}])

    async def run():
        b = backend(studio)
        await b.connect("sys", [])
        await steps(b)
        await b.close()
        return [e.active async for e in b.events() if e.kind == "awake"], studio
    return asyncio.run(run())


def test_the_app_is_told_when_the_wake_word_is_needed(monkeypatch):
    from lookout.live import studio as S
    from lookout.live import wake
    monkeypatch.setattr(S, "AWAKE_EVERY_S", 0.01)

    async def steps(b):
        await b.send_text("hi")
        await asyncio.wait_for(b.turn, 5)
        b._engaged_t = time.monotonic() - wake.ENGAGED_S - 1  # quiet for long enough
        await asyncio.sleep(0.05)
        wake.WAKE_OFF.touch()  # switched off in Settings
        await asyncio.sleep(0.05)
    assert _awake_log(steps)[0] == [False, True, False, True]


def test_the_wake_word_shows_while_the_sentence_is_still_going_on():
    async def steps(b):
        await b._begin_speech()
        await b._partial("so I told him")
        assert b._awake is False
        await b._partial("Computer, what")
        assert b._awake is True
    assert _awake_log(steps)[0] == [False, True]


def test_words_begun_while_it_listened_count_when_the_time_runs_out():
    from lookout.live import wake

    async def steps(b):
        b._engage()
        for i, chunk in enumerate((tone(0.5), silence(0.6))):
            for k in range(0, len(chunk), 1920):
                await b.send_audio(chunk[k : k + 1920], 24000)
            if i == 0:
                b._engaged_t = time.monotonic() - wake.ENGAGED_S - 1
        await asyncio.wait_for(b.turn, 5)
    assert _awake_log(steps)[1].chats


def test_notes_do_not_grow_while_it_stays_open_for_days(monkeypatch):
    from types import SimpleNamespace
    from lookout.live import agent as A
    monkeypatch.setattr(A, "KEEP_NOTES", 5)

    async def emit(*a, **k):
        pass
    a = object.__new__(A.LiveAgent)
    a.s, a.trace, a.metrics = SimpleNamespace(clock=SimpleNamespace(now=lambda: 0.0), emit=emit), [], A.LiveMetrics()
    a.sketch = SimpleNamespace(listen=lambda: None)

    async def run():
        for i in range(40):
            await a._on_event(LiveEvent("activity", active=i % 2 == 0))
    asyncio.run(run())
    assert len(a.trace) == len(a.metrics.speech_events) == 5


def test_words_that_sound_like_the_chinese_wake_word_count():
    from lookout.live import wake
    for heard in ("期待。", "西田。", "Cito.", "She don't.", "黑系统", "嘿,系统。", "系统"):  # all heard for a spoken 系統
        assert wake.strip(heard) == "", heard
    assert wake.strip("期待，現在幾點？") == "現在幾點？" and wake.strip("嘿系統，打開 Chrome") == "打開 Chrome"
    assert wake.ack("期待。") == "嗯？"
    for other in ("是的。", "知道。", "几点？", "其他的。", "四天。", "启动。", "好的。", "时代。", "食堂。", "昨天。", "今天，我很忙。", "期待你的表现。",
                  "City.", "Sit down.", "See you.", "She did it.", "She told me.", "So.", "Okay.", "Hello.", "What's a joke?", "Citizen, what?",
                  "她很期待，我也是。", "第二名。", "怎么?"):
        assert wake.strip(other) is None, other
    assert wake.strip("期待", sounds=False) is None and wake.strip("系统", sounds=False) == ""


def test_a_word_heard_in_another_language_is_heard_again_as_chinese(monkeypatch):
    from lookout.live.stream_stt import StreamSTT
    asked = []

    async def again(self, pcm, rate, language=""):
        asked.append(language)
        return "系统。"
    monkeypatch.setattr(StreamSTT, "transcribe", again)

    async def run(text):
        f = asyncio.get_running_loop().create_future()
        f.set_result(text)
        return await StreamSTT("ws://x", "k").result(f, b"", 24000)
    assert asyncio.run(run("시당.")) == "系统。" and asyncio.run(run("好的 OK")) == "好的 OK" and asked == ["zh"]


def test_the_wake_word_idle_time_follows_the_setting():
    from lookout.live import wake
    assert wake.engaged_s() == wake.ENGAGED_S == 30.0
    _, studio = _open_mic_turn("and the other one?", engaged_ago=40)
    assert not studio.chats
    wake.WAKE_IDLE.write_text("60\n")
    _, studio = _open_mic_turn("and the other one?", engaged_ago=40)
    assert studio.chats
    wake.WAKE_IDLE.write_text("junk")
    assert wake.engaged_s() == 30.0


def test_a_missed_chinese_wake_word_is_found_on_the_second_listen(monkeypatch):
    from lookout.live import wake
    assert wake.after_examples("系统。系统。系统,现在几点?") == "系统,现在几点?"
    assert wake.after_examples("系统系统") is None and wake.after_examples("系统。系统。你好") is None
    said = {}

    async def second(self, pcm, rate):
        assert pcm.startswith(wake.with_examples(b""))
        return said["again"]
    monkeypatch.setattr(StudioLiveBackend, "transcribe", second)
    said["again"] = "系统,系统,系统。"
    events, _ = _open_mic_turn("")
    assert ("transcript_out", "嗯？") in events
    said["again"] = "系统,系统,系统,现在几点?"
    _, studio = _open_mic_turn("希望现在起源。")
    assert studio.chats
    said["again"] = "系统,系统,希望。"
    events, studio = _open_mic_turn("希望。")
    assert not studio.chats and "transcript_out" not in [k for k, _ in events]


def test_a_quick_wake_word_is_not_taken_for_a_click():
    events, _ = _open_mic_turn("系统", voiced=0.2)
    assert ("transcript_out", "嗯？") in events
    events, studio = _open_mic_turn("Ah.", voiced=0.2)
    assert not studio.chats and "hint" not in [k for k, _ in events]
    _, studio = _open_mic_turn("Ah.", voiced=0.2, engaged_ago=1)  # in a conversation a click is still a click
    assert not studio.chats


THOUGHTS = ["The user is asking \"Can you explain?\" which is a request", "The user said \"嗯\" which is just", "The user wants me to open",
            "Okay, the user just asked", "用户说的是", "User might be asking about", "I should just acknowledge this", "They're asking about DNS"]


@pytest.mark.parametrize("text", THOUGHTS)
def test_thinking_aloud_is_never_shown_and_asked_again(text):
    from lookout.live.studio import SPEAK_UP
    studio = Studio(replies=[{"role": "assistant", "content": text + ". Let me think."}, {"role": "assistant", "content": "Explain what?"}])

    async def run():
        b = backend(studio)
        await b.connect("sys", [])
        await b.send_text("Can you explain?")
        await asyncio.wait_for(b.turn, 5)
        await b.close()
        return "".join([e.text async for e in b.events() if e.kind == "transcript_out"]), b._turns

    said, turns = asyncio.run(run())
    assert said == "Explain what?" and turns[-1][-1]["content"] == "Explain what?"
    assert studio.chats[1]["messages"][-1]["content"] == SPEAK_UP and SPEAK_UP not in str(turns)


def test_thinking_twice_still_gives_a_reply_and_ordinary_words_pass():
    from lookout.live.studio import thinking_at
    studio = Studio(replies=[{"role": "assistant", "content": THOUGHTS[0]}] * 2 + [{"role": "assistant", "content": "Explain what?"}])

    async def run():
        b = backend(studio)
        await b.connect("sys", [])
        out = await b.respond("Can you explain?")
        await b.close()
        return out

    assert asyncio.run(run()) == "Explain what?"
    for fine in ("The user guide is in Help.", "Let me check that.", "You should ask Claude.", "用户名在左上角。", "I should mention it is slow.", "They are both fine.", "It failed. The user table is empty."):
        assert thinking_at(fine) is None, fine


def test_a_cut_off_reply_is_not_the_start_of_the_next():
    async def run():
        s, _ = local_session()
        await s.live_start()
        said = []

        async def emit(kind, **d):
            if kind == "live.transcript" and d["role"] == "agent":
                said.append(d["text"])
        s.emit = emit
        for ev in (LiveEvent("transcript_out", text="Let me ask what"), LiveEvent("interrupted"),
                   LiveEvent("transcript_in", text="what is it", final=True), LiveEvent("transcript_out", text="A network.")):
            await s.live._on_event(ev)
        await s.live_stop()
        return said

    assert asyncio.run(run())[-1] == "A network."


def test_thinking_after_a_first_sentence_is_cut_there():
    studio = Studio(replies=[{"role": "assistant", "content": "The screen is blank. The user said hey, so I will greet them."},
                             {"role": "assistant", "content": "What do you need?"}])

    async def run():
        b = backend(studio)
        await b.connect("sys", [])
        await b.send_text("Hey.")
        await asyncio.wait_for(b.turn, 5)
        await b.close()
        return "".join([e.text async for e in b.events() if e.kind == "transcript_out"])

    assert asyncio.run(run()) == "The screen is blank.\n\nWhat do you need?"
