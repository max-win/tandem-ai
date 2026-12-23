"""Explaining by drawing: the script as it comes in, and what is said while it is up."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from lookout.live import sketch as sk
from lookout.live.sketch import Sketches, finished, partial, quick
from test_live_studio import Studio, _call, backend

NODES = [{"id": "a", "label": "A", "icon": "globe"}, {"id": "b", "label": "B", "icon": "globe"}]
STEPS = [{"say": "One.", "draw": ["a"]},
         {"say": "Two.", "draw": ["b"], "arrows": [["a", "b"]], "moves": [{"from": "a", "to": "b", "text": "hi"}]},
         {"say": "All.", "whole": True}]
SCRIPT = {"title": "T", "nodes": NODES, "links": [["a", "b"]], "steps": STEPS}


class Backend:
    def __init__(self, *answers):
        self.answers, self.asked, self.is_busy, self.awake = list(answers), [], False, 0

    async def write_json(self, messages, schema):
        self.asked.append(messages[-1]["content"])
        raw = json.dumps(self.answers.pop(0))
        for i in range(9, len(raw) + 9, 9):
            await asyncio.sleep(0)
            yield raw[:i]

    def occupied(self):
        return self.is_busy

    def stay_awake(self):
        self.awake += 1


def make(*answers):
    sent = []

    async def emit(kind, **d):
        sent.append(json.loads(json.dumps(d)))
    a = SimpleNamespace(backend=Backend(*answers), s=SimpleNamespace(emit=emit), user_text="How does it work?")
    return Sketches(a), sent


def test_partial_gives_only_what_is_complete():
    raw = json.dumps(SCRIPT)
    assert partial(raw[:raw.index('"links"')])["nodes"] == NODES
    assert "nodes" not in partial(raw[:raw.index('"b"')])
    assert [s["say"] for s in partial(raw[:raw.index('"All.')])["steps"]] == ["One.", "Two."]
    assert partial(raw)["steps"] == STEPS


def test_the_script_ends_at_the_closing_step_which_runs_the_whole_route():
    done = finished([*STEPS, {"say": "Junk."}])
    assert [s["say"] for s in done] == ["One.", "Two.", "All."] and done[-1]["moves"] == [{"from": "a", "to": "b"}]


def test_steps_go_out_while_the_script_is_written():
    s, sent = make(SCRIPT)
    out = asyncio.run(s.explain("it"))
    assert out == {"ok": True, "drawn": True, "said": "One. Two. All."}
    assert [(len(e["sketch"]["steps"]), e["more"]) for e in sent] == [(0, True), (1, True), (2, True), (3, False)]
    assert all(e["sketch"]["nodes"] == NODES for e in sent[1:])


def test_a_useless_script_is_taken_down_and_explained_in_words():
    s, sent = make({"title": "", "nodes": [], "links": [], "steps": []})
    out = asyncio.run(s.explain("it"))
    assert not out["ok"] and "words" in out["next"] and sent[-1] == {"on": False, "id": 1} and not s.on


def test_a_question_is_answered_next_to_the_box_pointed_at():
    async def go():
        s, sent = make(SCRIPT, {"kind": "question", "nodes": [{"id": "c", "label": "C", "icon": "book"}], "links": [["b", "c"]],
                                "steps": [{"say": "Because.", "draw": ["c"], "arrows": [["b", "c"]]}]})
        await s.explain("it")
        await s.seen({"id": 1.0, "step": 1.0, "at": "b"})
        await s.seen({"id": 1.0, "step": 1.0})  # moved off it just now
        del sent[:]
        assert await s.divert("why this one?") == "Because."
        assert "The pointer is on: B (b)" in s.a.backend.asked[-1] and "on the screen now: Two." in s.a.backend.asked[-1]
        assert sent[0]["heard"] == "why this one?"
        assert [x["say"] for x in sent[-1]["sketch"]["steps"]] == ["One.", "Two.", "Because.", "All."] and sent[-1]["now"]
        assert sent[-1]["sketch"]["nodes"][-1] == {"id": "c", "label": "C", "icon": "book", "extra": True}
        assert s.on
    asyncio.run(go())


def test_another_request_takes_the_drawing_down_and_room_talk_does_not():
    async def go():
        s, sent = make(SCRIPT, {"kind": "ignore"}, {"kind": "other"})
        await s.explain("it")
        assert await s.divert("dinner is ready") == "" and s.on
        assert await s.divert("open Safari") is None and not s.on and sent[-1] == {"on": False, "id": 1}
        assert await s.divert("anything") is None  # nothing up: the usual way
    asyncio.run(go())


@pytest.mark.parametrize("text,kind", [
    ("Stop.", "stop"), ("ok, got it", "stop"), ("謝謝", "stop"), ("Wait.", "pause"), ("hold on a second", "pause"), ("Okay, go on.", "go_on"),
    ("next", "go_on"), ("繼續。", "go_on"), ("go back", "back"), ("再来一次", "again"), ("from the start", "again"),
    ("go back to the resolver, why?", None), ("next to what?", None), ("wait, why does it do that?", None), ("why?", None), ("stop signs?", None)])
def test_plain_commands_need_no_model(text, kind):
    assert quick(text) == kind


def test_commands_go_to_the_app_and_stop_closes():
    async def go():
        s, sent = make(SCRIPT)
        await s.explain("it")
        assert await s.divert("wait") == "" and sent[-1]["do"] == "pause"
        assert await s.divert("stop") == "" and sent[-1]["on"] is False
        await s.explain("", again=True)
        assert s.on and s.id == 2 and len(sent[-1]["sketch"]["steps"]) == 3
        await s.seen({"id": 1, "on": False})  # late news about the first one
        assert s.on
        await s.seen({"id": 2, "on": False})
        assert not s.on and s.a.backend.awake == 2
    asyncio.run(go())


def test_it_waits_while_the_user_talks(monkeypatch):
    monkeypatch.setattr(sk, "HOLD_S", 0.01)

    async def go():
        s, sent = make(SCRIPT)
        await s.explain("it")
        s.a.backend.is_busy = True
        s.listen()
        await asyncio.sleep(0.05)
        assert sent[-1]["hold"] is True
        s.a.backend.is_busy = False
        await asyncio.sleep(0.05)
        assert sent[-1]["hold"] is False
    asyncio.run(go())


def test_words_said_in_a_drawing_are_not_for_the_bubble():
    async def go():
        studio = Studio(replies=[{"role": "assistant", "content": None, "tool_calls": [_call("c1", "explain", topic="it")]}])
        b = backend(studio)
        up = {"on": False}

        async def divert(text):
            return "Because." if up["on"] else None
        b.divert, b.drawing = divert, lambda: up["on"]
        await b.send_text("how does it work")
        out = []

        async def turn():
            async for ev in b.events():
                out.append(ev)
                if ev.kind == "tool_call":
                    await b.send_tool_result(ev.call_id, ev.name, {"ok": True, "drawn": True, "said": "One. Two."})
                if ev.kind == "turn_complete":
                    return
        await asyncio.wait_for(turn(), 10)
        assert [(e.text, e.drawn) for e in out if e.kind == "transcript_out"] == [("One. Two.", True)]
        n = len(studio.chats)
        up["on"] = True
        assert b.busy() and not b._wake_needed()
        await b.send_text("why?")
        await asyncio.wait_for(turn(), 10)
        assert out[-2].text == "Because." and out[-2].drawn and len(studio.chats) == n  # no other call
        assert b.history[-1]["content"] == "Because."
        await b.close()
    asyncio.run(go())


@pytest.mark.parametrize("text,note,may", [
    ("explain DNS on the whiteboard", 1, 1), ("use white board to explain", 1, 1), ("explain it to me in details", 1, 1), ("draw me how a car engine works", 1, 1),
    ("explain inflation with a chart", 1, 1), ("用白板讲一下", 1, 1), ("用白瓶。", 1, 1), ("不是白冰,用白板。", 1, 1), ("Explain in white butt.", 1, 1), ("用中文。", 0, 0), ("use the white button", 0, 0), ("詳細解釋一下DNS", 1, 1), ("画出来给我解释", 1, 1), ("draw it", 0, 1), ("画一个小人", 0, 1),
    ("how does DNS work?", 0, 0), ("explain the water cycle to me", 0, 0), ("why do we have seasons?", 0, 0), ("飛機為什麼能飛？", 0, 0), ("what is a transformer", 0, 0),
    ("don't use the whiteboard, just tell me how it works", 0, 0), ("close the whiteboard", 0, 0), ("why did you open the whiteboard?", 0, 0), ("不要用白板，直接说", 0, 0)])
def test_the_whiteboard_waits_until_it_is_asked_for(text, note, may):
    assert sk.note(text).startswith(sk.NOTE[:40]) == bool(note) and sk.asked(text) == bool(may)


def test_explain_is_refused_when_nobody_asked_for_it():
    from lookout.live.agent import LiveAgent
    drawn = []

    async def explain(*a, **kw):
        drawn.append(a)
        return {"ok": True}
    a = LiveAgent.__new__(LiveAgent)
    a.backend, a.guide, a.sketch = Backend(), SimpleNamespace(on=False), SimpleNamespace(explain=explain)
    a.user_text = "how does DNS work?"
    out = asyncio.run(a.tool_explain("How does DNS work?"))
    assert not out["ok"] and "bubble" in out["next"] and not drawn
    a.user_text = "explain DNS on the whiteboard"
    assert asyncio.run(a.tool_explain("How does DNS work?"))["ok"] and drawn


def test_an_answer_about_a_box_not_drawn_yet_stays_where_the_talk_is():
    async def go():
        s, sent = make(SCRIPT, {"kind": "question", "steps": [{"say": "Later.", "at": "b"}]})
        await s.explain("it")
        await s.divert("and then?")
        assert sent[-1]["sketch"]["steps"][1] == {"say": "Later.", "at": "a", "whole": False}
    asyncio.run(go())


def test_a_correction_draws_the_thing_they_meant():
    async def go():
        s, sent = make(SCRIPT, {"kind": "new", "topic": "How does an AI transformer work?"}, SCRIPT)
        s.a.backend.lately = lambda: "User: what a transformer is\nYou: The network behind modern AI."
        await s.explain("What is a transformer?")
        assert "The network behind modern AI." in s.a.backend.asked[0]
        assert await s.divert("No, I meant the language model") == "One. Two. All."
        assert s.on and s.id == 2 and s.topic == "How does an AI transformer work?" and s.asked == "No, I meant the language model"
        assert "What is a transformer?" in s.a.backend.asked[-1]
    asyncio.run(go())


@pytest.mark.parametrize("text", ["Yeah, explain that.", "Can you explain?", "Just explain.", "Explain it to me", "解释一下", "那你解釋一下吧"])
def test_explain_that_means_what_was_just_talked_about(text):
    assert sk.note(text) == sk.THAT_NOTE
    assert sk.note("explain that error on my screen") != sk.THAT_NOTE


def test_a_closing_step_that_does_not_say_so_still_lights_the_whole_picture():
    s, sent = make({**SCRIPT, "steps": [*STEPS[:2], {"say": "All."}]})
    asyncio.run(s.explain("it"))
    last = sent[-1]["sketch"]["steps"][-1]
    assert last["whole"] and last["moves"] == [{"from": "a", "to": "b"}] and not sent[-1]["more"]


def test_a_plain_how_question_gets_a_short_answer():
    assert sk.note("how does DNS work?") == sk.BRIEF.format("English") and "Chinese" in sk.note("天空为什么是蓝色的？")
    assert sk.note("how do I make a folder?") == sk.note("open Safari") == ""


@pytest.mark.parametrize("text,chinese", [("explain inflation with a chart", False), ("用白板讲一下 DNS", True), ("詳細解釋 how HTTPS works on the whiteboard", False), ("用白板解釋 language model 怎麼選下一個字", True)])
def test_the_drawing_is_in_the_language_they_spoke(text, chinese):
    assert ("Chinese" in sk.language(text)) == chinese and sk.language(text) in sk.note(text)


def test_two_drawings_asked_for_at_once_are_one():
    async def go():
        s, sent = make(SCRIPT, SCRIPT)
        one, two = await asyncio.gather(s.explain("tides"), s.explain("the moon"))
        assert one["said"] == "One. Two. All." and two["ok"] and s.id == 1 and s.topic == "tides"
    asyncio.run(go())


def _turn(said, reply, *steps):
    return [{"role": "user", "content": said}, *steps, {"role": "assistant", "content": reply}]


def test_a_whiteboard_asked_for_in_pieces_is_still_wanted():
    ask = _turn("用白板解释一下", sk.CUT)
    assert sk.pending([ask], "tiny habit") == "用白板解释一下"
    assert sk.pending([ask, _turn("tiny habit", sk.CUT), _turn("这本书。", "你说的是哪本？")], "Tiny habit")
    assert not sk.pending([ask], "不要用白板")
    assert not sk.pending([ask, _turn("tiny habit", "It is a book.")], "what time is it")  # answered since
    assert not sk.pending([_turn("how does DNS work?", sk.CUT)], "the internet one")
    assert not sk.pending([_turn("用白板解释一下", sk.STOPPED, {"role": "tool", "content": '{"ok": true, "drawn": true}'})], "open Safari")


def test_an_explanation_asked_for_in_pieces_is_short_too():
    assert not sk.note("how to get rich")
    assert sk.note(sk.whole([_turn("Explain.", sk.CUT)], "how to get rich")).startswith("[Tandem: answer in one or two short")
    assert sk.whole([_turn("Explain.", "What?")], "how to get rich") == "how to get rich"


def test_words_cut_off_before_an_answer_are_kept_and_the_whiteboard_with_them():
    async def go():
        studio = Studio(replies=[{"role": "assistant", "content": "Which one?"}])
        b = backend(studio)

        async def divert(text):
            return None
        b.divert, b.drawing = divert, lambda: False
        slow, real = asyncio.Event(), b._chat

        async def stuck(*a, **kw):
            slow.set()
            await asyncio.sleep(60)
        b._chat = stuck
        await b.send_text("explain it on the whiteboard")
        await asyncio.wait_for(slow.wait(), 10)
        b._chat = real
        await b.send_text("tiny habits")
        await asyncio.wait_for(b.turn, 10)
        assert [m["content"] for m in b.history] == ["explain it on the whiteboard", sk.CUT, "tiny habits", "Which one?"]
        assert "explain it on the whiteboard" in json.dumps(studio.chats[-1]["messages"][-1])
        assert b.board_wanted("the book")
        await b.close()
    asyncio.run(go())


def test_starting_to_speak_does_not_take_the_words_from_the_job_in_hand():
    from lookout.live.agent import LiveAgent
    from lookout.live.base import LiveEvent

    async def go():
        async def emit(*a, **kw):
            pass
        a = LiveAgent.__new__(LiveAgent)
        a.s = SimpleNamespace(emit=emit, clock=SimpleNamespace(now=lambda: 0.0))
        a.metrics = SimpleNamespace(speech_events=[], tool_calls=[], errors=[])
        a.trace, a.turn, a.user_text, a.new_words = [], 0, "", True
        a.guide, a.sketch = SimpleNamespace(heard=lambda t: None), SimpleNamespace(listen=lambda: None)
        await a._on_event(LiveEvent("transcript_in", text="用白板。", final=True))
        await a._on_event(LiveEvent("activity", active=True))
        assert a.user_text == "用白板。"
        for part in ("open ", "Safari"):
            await a._on_event(LiveEvent("transcript_in", text=part, final=False))
        assert a.user_text == "open Safari"
    asyncio.run(go())


@pytest.mark.parametrize("text, about", [
    ("What is Tandem AI?", True), ("explain how Tandem works on the whiteboard", True), ("what can you do?", True), ("Tandem 是什么？", True), ("你能做什么", True),
    ("open the tandem folder", False), ("Tandem, what time is it?", False), ("what does this do?", False), ("commit the tandem repo", False),
])
def test_what_it_says_about_itself_comes_from_the_facts(text, about):
    note = sk.note(text)
    assert ("open-source voice and screen assistant" in note) == about and "{}" not in note
    if "whiteboard" in text:
        assert note.startswith(sk.NOTE[:40])
