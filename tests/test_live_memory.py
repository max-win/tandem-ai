"""Context besides the screen: text snapshot, activity, agent logs, memory."""
import asyncio
import json
import os
import time

import httpx

from lookout.commands import parse_line
from lookout.live.agent import WATCH_ONLY_TOOLS
from lookout.live.agents import AgentLogs
from lookout.live.memory import Activity, clean_terminal, format_text, load_memory, misheard, plain_title, save_memory
from lookout.types import Frame
from test_live import jpeg
from test_live_studio import Studio, backend


def test_undo_is_a_bare_watch_command():
    c = parse_line("undo")
    assert c.verb == "undo" and c.args == {}
    assert parse_line("Undo the last change") is None  # prose
    assert "undo" in WATCH_ONLY_TOOLS


def test_format_text_for_a_field_and_a_terminal():
    t = format_text({"app": "TextEdit", "window": "Notes", "field": True, "selection": "two",
                     "before": "one ", "after": " three"})
    assert 'App in front: TextEdit — window "Notes"' in t
    assert "Text cursor in a text field: yes" in t
    assert "Selected text:\ntwo" in t and "Text before the cursor:\none" in t
    term = format_text({"app": "Terminal", "field": False, "terminal": True, "before": "$ ls   \n\n\n\na b\n$ "})
    assert "write pastes" in term and "Terminal, last lines:\n$ ls\n\na b\n$" in term
    assert format_text(None) == "" and format_text({"app": ""}) == ""


def test_clean_terminal_drops_blank_runs():
    assert clean_terminal("a  \r\n\n\n\nb\n\n") == "a\n\nb"


def test_activity_notes_switches_only():
    a = Activity(keep=3)
    assert a.see({"app": "Code", "window": "x.py"}, now=100)
    assert not a.see({"app": "Code", "window": "x.py"}, now=105)
    assert a.see({"app": "Terminal"}, now=110)
    a.add("screen: reading docs", now=150)
    out = a.recent(now=230)
    assert out.splitlines() == ['- 2 min ago: in Code — "x.py"', "- 2 min ago: in Terminal",
                                "- 1 min ago: screen: reading docs"]
    a.add("one more", now=231)
    assert len(a.events) == 3


def _jsonl(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")


def test_claude_code_digest_skips_tools_and_injected_text(tmp_path):
    log = tmp_path / "claude/proj/s1.jsonl"
    _jsonl(log, [
        {"type": "user", "cwd": str(tmp_path / "app"), "message": {"content": "add a login page"}},
        {"type": "user", "isMeta": True, "message": {"content": "meta stuff"}},
        {"type": "user", "message": {"content": "<system-reminder>x</system-reminder>"}},
        {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "hmm"},
                                                      {"type": "text", "text": "I'll add it in pages/login."},
                                                      {"type": "tool_use", "name": "Write", "input": {}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": "SECRET OUTPUT"}]}},
        {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "subagent"}]}},
    ])
    logs = AgentLogs(claude_dir=tmp_path / "claude", codex_dir=tmp_path / "none")
    d = logs.digest()
    assert d.startswith("Claude Code session in ") and "active now, working" in d
    assert "User: add a login page" in d and "Claude Code: I'll add it in pages/login." in d
    for gone in ("meta stuff", "system-reminder", "SECRET", "subagent", "hmm"):
        assert gone not in d
    # Later reads take only the new lines.
    _jsonl(log, [{"type": "user", "message": {"content": "now style it"}}])
    assert logs.digest().endswith("User: now style it")


def test_codex_digest_and_staleness(tmp_path):
    log = tmp_path / "codex/2026/12/20/rollout-1.jsonl"
    _jsonl(log, [
        {"type": "session_meta", "payload": {"cwd": "/work/api"}},
        {"type": "response_item", "payload": {"type": "message", "role": "user",
                                              "content": [{"type": "input_text", "text": "# AGENTS.md rules"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "user",
                                              "content": [{"type": "input_text", "text": "fix the flaky test"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "assistant",
                                              "content": [{"type": "output_text", "text": "It races on the clock."}]}},
    ])
    logs = AgentLogs(claude_dir=tmp_path / "none", codex_dir=tmp_path / "codex")
    d = logs.digest()
    assert d.splitlines() == ["Codex session in /work/api, active now, working", "User: fix the flaky test",
                              "Codex: It races on the clock."]
    old = time.time() - 3600
    os.utime(log, (old, old))
    assert logs.digest() == ""


def test_memory_round_trip_and_expiry(tmp_path):
    p = tmp_path / "m/live-memory.json"
    save_memory(p, [[{"role": "user", "content": "hi"}]], [{"t": 1.0, "text": "in Code"}])
    d = load_memory(p)
    assert d["turns"] == [[{"role": "user", "content": "hi"}]] and d["activity"][0]["text"] == "in Code"
    assert load_memory(p, now=time.time() + 3 * 3600) == {}
    assert load_memory(None) == {} and load_memory(tmp_path / "missing") == {}


def test_turn_gets_context_but_history_keeps_only_the_words(tmp_path):
    studio = Studio(replies=[{"role": "assistant", "content": "You are fixing a test."}])
    snaps = []

    async def context():
        snaps.append(1)
        return {"app": "Code", "window": "test_x.py", "field": True, "before": "def test_x():"}

    log = tmp_path / "claude/p/s.jsonl"
    _jsonl(log, [{"type": "user", "message": {"content": "make test_x pass"}}])
    mem = tmp_path / "live-memory.json"

    async def run():
        b = backend(studio, memory_path=mem,
                    agent_logs=AgentLogs(claude_dir=tmp_path / "claude", codex_dir=tmp_path / "none"))
        b.context = context
        await b.connect("sys", [])
        await b.send_frame(Frame(jpeg(), 1280, 831, 0.0))
        b._start_turn(text="what am I doing?")
        await asyncio.wait_for(b.turn, 5)
        await b.close()
        return b

    b = asyncio.run(run())
    parts = studio.chats[0]["messages"][-1]["content"]
    assert parts[0]["text"] == "what am I doing?"
    ctx = parts[1]["text"]
    assert ctx.startswith("[context from Tandem") and ctx.endswith("[end of context]")
    assert "Text before the cursor:\ndef test_x():" in ctx
    assert 'in Code — "test_x.py"' in ctx and "User: make test_x pass" in ctx
    assert b.history[0] == {"role": "user", "content": "what am I doing?"}
    # The conversation survives a restart.
    again = backend(Studio(), memory_path=mem)
    assert again.history == b.history
    assert again.activity.events and again.activity.events[0].text.startswith("in Code")
    asyncio.run(again.close())


def test_idle_screen_is_captioned_and_a_turn_cancels_the_caption(monkeypatch):
    import lookout.live.studio as st

    monkeypatch.setattr(st, "WATCH_EVERY_S", 0.01)
    monkeypatch.setattr(st, "CAPTION_EVERY_S", 0.0)
    monkeypatch.setattr(st, "CAPTION_AFTER_TURN_S", 0.0)
    studio = Studio(replies=[{"role": "assistant", "content": "Editing a slide deck in Keynote."}])

    async def context():
        return {"app": "Keynote", "window": "Deck"}

    async def run():
        b = backend(studio)
        b.context = context
        await b.connect("sys", [])
        await b.send_frame(Frame(jpeg(), 1280, 831, 0.0, diff=9.0))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if any(e.text.startswith("screen:") for e in b.activity.events):
                break
        await b.close()
        return b

    b = asyncio.run(run())
    texts = [e.text for e in b.activity.events]
    assert texts[0] == 'in Keynote — "Deck"'
    assert "screen: Editing a slide deck in Keynote." in texts
    body = studio.chats[0]
    assert body["max_tokens"] == 60 and "tools" not in body


def test_speech_that_is_not_english_or_chinese_is_junk():
    assert misheard("ありがとうございました") and misheard("...") and misheard("Спасибо за просмотр")
    assert not misheard("open Safari") and not misheard("打開瀏覽器") and not misheard("1") and not misheard("去 café 看看")


def test_flipping_between_windows_does_not_fill_the_activity():
    assert plain_title("⠂ Fix it — node") == plain_title("✳ Fix it — node")
    a = Activity()
    for i in range(10):
        a.see({"app": "Terminal", "window": "⠂✳"[i % 2] + " Fix it"}, now=float(i))
        a.see({"app": "Safari", "window": "Docs"}, now=i + 0.5)
    assert len(a.events) == 2
