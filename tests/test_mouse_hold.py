import asyncio

from lookout.act.events import HeldState, plan_events, release_all
from lookout.act.mapping import Mapping
from lookout.commands import Command, Rejected, parse_line
from lookout.decide.fake import FakeDecider
from lookout.safety.gate import SafetyGate

M = Mapping(1280, 800, 0, 0, 1440, 900)


def test_mouse_hold_drag_release_events():
    held = HeldState()
    assert plan_events(parse_line("hold mouse"), M, held)[0].kind == "mouse_down"
    assert held.describe() == "mouse:left"
    assert plan_events(parse_line("hold mouse"), M, held) == []
    assert plan_events(parse_line("move 100 100"), M, held)[0].kind == "mouse_drag"
    up = plan_events(parse_line("release mouse"), M, held)
    assert up[0].kind == "mouse_up" and "cursor" in up[0].describe()
    assert plan_events(parse_line("move 100 100"), M, held)[0].kind == "mouse_move"
    plan_events(parse_line("hold mouse right"), M, held)
    assert [e.kind for e in release_all(held)] == ["mouse_up"]
    assert isinstance(parse_line("hold mouse sideways"), Rejected)


def test_mouse_hold_is_risk_checked():
    d = FakeDecider({"risk": 0})
    asyncio.run(SafetyGate(d).check(parse_line("hold mouse")))
    assert d.calls and d.calls[0]["questions"] == ["risk"]
