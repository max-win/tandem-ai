"""Cursor placement, focus and the explicit-Enter gate."""

import asyncio

import pytest

from lookout.commands import Rejected, parse_line
from lookout.live.agent import LiveAgent, asks_to_submit
from lookout.server.dispatch import WATCH_VERBS


def test_place_parses_anchor_and_side():
    assert parse_line('place "line one" before').args == {"anchor": "line one", "after": False}
    assert parse_line('place "Dear Sam,"').args == {"anchor": "Dear Sam,", "after": True}
    assert parse_line("place 'x' after").args["after"] is True


def test_focus_and_field_parse():
    assert parse_line('focus "Terminal" "lookout"').args == {"app": "Terminal", "window": "lookout"}
    assert parse_line('focus "Mail"').args == {"app": "Mail", "window": ""}
    assert parse_line('field "Subject"').args == {"text": "Subject"}


def test_submit_takes_no_arguments():
    assert parse_line("submit").verb == "submit"
    assert isinstance(parse_line("submit now"), Rejected)


def test_new_verbs_run_in_watch_mode():
    assert {"place", "focus", "field", "submit"} <= WATCH_VERBS


@pytest.mark.parametrize("text", [
    "press enter", "hit return", "send it", "ok send the prompt", "submit", "run it",
    "can you run that?", "write hello and send it", "Send.", "execute the command",
])
def test_explicit_requests_allow_submit(text):
    assert asks_to_submit(text)


@pytest.mark.parametrize("text", [
    "", "write a prompt for Claude", "don't send it yet", "write it but do not press enter",
    "what does enter do", "send me a summary", "send it to Sam later", "draft a reply",
])
def test_other_words_do_not(text):
    assert not asks_to_submit(text)


class _Agent:
    """Just the state tool_submit reads, with _one recorded."""

    def __init__(self, text):
        self.user_text, self.turn, self.submitted_turn, self.lines = text, 1, -1, []

    async def _one(self, line):
        self.lines.append(line)
        return True, "submit (ok)"

    _why = staticmethod(LiveAgent._why)


def test_submit_needs_no_magic_words():
    a = _Agent("请你让Claude帮我写一首诗")
    assert asyncio.run(LiveAgent.tool_submit(a))["ok"] and a.lines == ["submit"]


def test_submit_presses_once_per_request():
    a = _Agent("paste that and send it")
    assert asyncio.run(LiveAgent.tool_submit(a))["ok"]
    again = asyncio.run(LiveAgent.tool_submit(a))
    assert not again["ok"] and a.lines == ["submit"]
    a.turn += 1  # a new request that asks again
    assert asyncio.run(LiveAgent.tool_submit(a))["ok"]


class _Session:
    def __init__(self, snap):
        self.snap = snap

    async def text_context(self):
        return self.snap


@pytest.mark.parametrize("text,after,before,want", [
    ("line 1.5", "line one", "", "\nline 1.5"),     # whole line: a new line after it
    ("\nline 1.5", "line one", "", "\nline 1.5"),   # already starts one
    (" (draft)", "line one", "", " (draft)"),       # same-line addition
    ("more", "line", "", "more"),                   # anchor is part of a line
    ("intro", "", "line two", "intro\n"),           # new line before
])
def test_writing_next_to_a_whole_line_adds_a_line(text, after, before, want):
    a = _Agent("")
    a.s = _Session({"before": "Dear Sam,\nline one\n", "after": "line two\n", "terminal": False})
    assert asyncio.run(LiveAgent._own_line(a, text, after, before)) == want


def test_no_line_added_in_a_terminal():
    a = _Agent("")
    a.s = _Session({"before": "$ ls\n> ", "terminal": True})
    assert asyncio.run(LiveAgent._own_line(a, "hi", "$ ls", "")) == "hi"
