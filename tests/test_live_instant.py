"""Requests that skip the model."""

import asyncio
import json

from types import SimpleNamespace

import pytest

from lookout.commands import Command, parse_line
from lookout.live.agent import LiveAgent, consequential
from lookout.live.instant import instant, named, twice
from lookout.live.resolve import Found
from lookout.live.studio import PROMISED, in_their_language, needs_no_picture

from test_live_studio import Studio, backend


@pytest.mark.parametrize("text,step", [
    ("Scroll down.", "scroll down"), ("can you scroll down a bit please", "scroll down"), ("scroll the page up", "scroll up"),
    ("向下滚动", "scroll down"), ("請往上滑一下", "scroll up"), ("next tab", "press control+tab"), ("go to the previous tab", "press control+shift+tab"),
    ("Go back.", "press cmd+["), ("上一頁", "press cmd+["), ("refresh the page", "press cmd+r"), ("zoom in", "press cmd+="),
])
def test_plain_requests_need_no_model(text, step):
    assert instant(text)[0] == step
    assert step.startswith("scroll") or isinstance(parse_line(step), Command)


@pytest.mark.parametrize("text", [
    "", "scroll down to the comments", "scroll down and open the first link", "go back to what you said", "don't scroll down", "how do I open a new tab",
    "go back to the inbox", "next", "the next tab is broken", "zoom", "refresh my memory", "不要向下滚动", "close the tab", "why did you scroll down",
])
def test_anything_more_is_for_the_model(text):
    assert instant(text) is None


def test_going_back_is_only_for_apps_with_pages():
    assert "Safari" in instant("go back")[1] and "Notes" not in instant("go back")[1]
    assert instant("scroll down")[1] is None


def test_moving_to_the_trash_is_deleting():
    assert consequential("Move to Trash") == "delete" and consequential("Trash") is None


class _Agent:
    can_act, front = True, "Safari"
    _resolve_line, instant, _still_there, _ref = LiveAgent._resolve_line, LiveAgent.instant, LiveAgent._still_there, LiveAgent._ref

    def __init__(self, text="", els=(), ok=True):
        class S:
            front_app, act_about = self.front, ""
            ring = type("R", (), {"newest": staticmethod(lambda: None)})
            clock = type("C", (), {"now": staticmethod(lambda: 1.0)})

            async def ax_query(self):
                return list(els)
        self.s, self.user_text, self.lines, self.ok = S(), text, [], ok
        self.refs, self.named, self.trace, self.step_t, self.listed_t = {}, {}, [], 0.0, 1.0
        self.guide = type("G", (), {"on": False})

    async def tool_act(self, lines):
        self.lines += lines
        return {"ok": self.ok, "done": lines}


def line(agent, text):
    return asyncio.run(agent._resolve_line(text))


def test_a_name_copied_with_the_whole_line_of_the_list():
    a = _Agent("turn on Bluetooth")
    a.named = {"bluetooth": Found(30, 20, "AXCheckBox 'Bluetooth'", "ax", 0.0, 1.0, "AXCheckBox")}
    for copied in ('click @"checkbox \\"Bluetooth\\" = off"', 'click @"checkbox "Bluetooth" = off"', 'click @checkbox "Bluetooth"'):
        assert line(a, copied) == ("click 30 20", None), copied


def test_instant_asks_the_model_when_it_cannot():
    a = _Agent()
    assert asyncio.run(a.instant("go back"))[0] == {"lines": ["press cmd+["]}
    a.s.front_app = "Notes"
    assert asyncio.run(a.instant("go back")) is None and len(a.lines) == 1
    assert asyncio.run(_Agent(ok=False).instant("scroll down")) is None  # nothing moved: the model says why
    a = _Agent()
    a.can_act = False
    assert asyncio.run(a.instant("scroll down")) is None and not a.lines


def test_an_instant_turn_calls_no_model_and_is_remembered():
    async def go():
        studio = Studio(replies=[{"role": "assistant", "content": "Sure."}])
        b, asked = backend(studio), []

        async def do(text):
            asked.append(text)
            return ({"lines": ["scroll down"]}, {"ok": True}) if text == "scroll down" else None
        b.instant = do
        await b.send_text("scroll down")
        await asyncio.wait_for(b.turn, 10)
        assert not studio.chats and [m["role"] for m in b.history] == ["user", "assistant", "tool", "assistant"]
        await b.send_text("and what is this?")
        await asyncio.wait_for(b.turn, 10)
        assert len(asked) == 2 and "scroll down" in json.dumps(studio.chats[0]["messages"])
        await b.send_note("the agent is done")
        await asyncio.wait_for(b.turn, 10)
        assert len(asked) == 2  # a note is not the user asking
        await b.close()
    asyncio.run(go())


def test_the_language_is_named_when_nothing_changed():
    assert in_their_language("click it") == " Reply in English." and in_their_language("點一下") == " Reply in Chinese."
    assert in_their_language("où est-ce ?") == ""


def el(name, role="AXButton", x=0, **kw):
    return {"role": role, "title": name, "x": x, "y": 0, "w": 50, "h": 20, **kw}


@pytest.mark.parametrize("text,name", [
    ("Click Refresh.", "Refresh"), ("click the refresh button please", "Refresh"), ("press the Billing tab", "Billing"), ("click on Release notes", "Release notes"),
    ("點一下重新計算", "重新計算"), ("按一下「重新計算」", "重新計算"), ("select tab", "Tab"),
])
def test_one_thing_of_that_name_is_clicked(text, name):
    els = [el("Refresh"), el("Export", x=60), el("Billing", "AXRadioButton", 120), el("Release notes", "AXLink", 180), el("重新計算", x=240), el("Tab", x=300)]
    assert named(text, els)["title"] == name


@pytest.mark.parametrize("text,els", [
    ("click Edit", [el("Edit"), el("Edit", x=100)]),                                   # two of them
    ("click Refresh", [el("Refresh"), el("Refresh", "AXStaticText", 200)]),            # or the other thing of that name
    ("click Refresh", [el("Refresh all")]), ("click Refresh", [el("Refresh", off=True)]), ("click Refresh", [el("Refresh", front=False)]),
    ("click the Refresh link", [el("Refresh")]), ("click Refresh and then Export", [el("Refresh"), el("Export", x=60)]),
    ("should I click Refresh", [el("Refresh")]), ("don't click Refresh", [el("Refresh")]), ("what does Refresh do", [el("Refresh")]), ("click", [el("")]),
])
def test_anything_less_sure_is_for_the_model(text, els):
    assert named(text, els) is None


def test_the_words_on_the_button_itself_are_not_a_second_thing():
    assert named("click Refresh", [el("Refresh"), {**el("Refresh", "AXStaticText"), "x": 10, "w": 30}])


def test_two_of_a_name_are_asked_about():
    two = [el("Edit"), el("Edit", x=100), el("Save", x=200)]
    assert twice("click Edit", two) == (2, "Edit") and twice("click Save", two)[0] == 1 and twice("what is this", two)[0] == 0


@pytest.mark.parametrize("text", ['The field is focused. I will type "Ada" into it.', "I'll now click Save.", "Let me try scrolling down again. Let me scroll.", "A banner is in the way. I'll accept it first.", "我現在會把它改成高", "我来点击保存"])
def test_a_promise_is_not_the_deed(text):
    assert PROMISED.search(text)


@pytest.mark.parametrize("text", ["Done. I clicked Save.", "Let me know if you want more.", "I'll keep an eye on it.", "Will you click it?", "已經點擊了更新", "Want me to open it?"])
def test_other_words_are_no_promise(text):
    assert not PROMISED.search(text)


def test_the_picture_is_left_out_only_for_a_plain_action_on_a_listed_thing():
    items = 'In Shop you can use, by exact name:\nfield "Full name"\nbutton "Archive button #2"\nmenu "Size" = Small\nbutton "重新計算"\nbutton "OK"'
    for text in ("put Ada in the full name field", "archive invoice 12", "Set the size to Large", "請點一下重新計算"):
        assert needs_no_picture(text, items), text
    for text in ("click the red circle", "what does Archive do?", "resize it", "click the archives", "press ok", "how do I archive this"):
        assert not needs_no_picture(text, items), text


def test_the_bottom_of_the_page_is_a_place_to_scroll_to():
    from lookout.live import agent
    for name in ("bottom", "bottom of page", "the end of the list", "Top"):
        assert agent.PAGE_END.fullmatch(name), name
    for name in ("Load archive", "bottom drawer", "top sellers"):
        assert not agent.PAGE_END.fullmatch(name), name


def test_a_field_that_is_only_clicked_says_that_nothing_is_typed_yet():
    from lookout.live.agent import ONLY_FOCUSED, LiveAgent
    from lookout.live.resolve import Found

    a = LiveAgent.__new__(LiveAgent)
    a.can_act, a.act_lock = True, asyncio.Lock()
    a.refs = {"t1": Found(10, 20, "AXTextField 'Full name'", "ax", 0.0, 1.0, "AXTextField")}
    a.s = SimpleNamespace(clock=SimpleNamespace(now=lambda: 0.0), ring=SimpleNamespace(newest=lambda: None))

    async def resolve(line):
        return ("click 10 20" if line.startswith("click") else line), None

    async def live_act(lines):
        return [f"{x} (ok)" for x in lines]

    a._resolve_line, a.s.live_act = resolve, live_act
    done = asyncio.run(a.tool_act(['click @"Full name"']))["done"]
    assert done == ['click @"Full name" (ok) ' + ONLY_FOCUSED]
    done = asyncio.run(a.tool_act(['click @"Full name"', 'type "Ada"']))["done"]
    assert done == ['click @"Full name" (ok)', 'type "Ada" (ok)']
