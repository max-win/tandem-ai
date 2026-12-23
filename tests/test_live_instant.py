"""Requests that skip the model."""

import asyncio
import json

import pytest

from lookout.commands import Command, parse_line
from lookout.live.agent import LiveAgent, consequential
from lookout.live.instant import instant
from lookout.live.resolve import Found
from lookout.live.studio import in_their_language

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
