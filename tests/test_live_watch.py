"""watch_agent: Tandem waits for a coding agent to finish, then gets a note to reply."""

import asyncio
import io
import json
import time
from datetime import datetime, timezone

from PIL import Image

from lookout.live import agent as agent_mod
from lookout.live import agent_hook
from lookout.live.agent import LiveAgent
from lookout.live.agents import AgentLogs


class _Clock:
    def now(self):
        return 0.0


class _Frame:
    def __init__(self, shade):
        from io import BytesIO
        buf = BytesIO()
        Image.new("RGB", (64, 40), (shade, shade, shade)).save(buf, "JPEG")
        self.jpeg = buf.getvalue()


class _Ring:
    def __init__(self, frames):
        self.frames = frames

    def newest(self):
        return self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]


class _Session:
    def __init__(self, snaps, frames=None):
        self.snaps, self.clock, self.ring = snaps, _Clock(), _Ring(frames or [None])
        self.events, self.lines = [], []

    async def emit(self, type_, **data):
        self.events.append((type_, data))

    async def live_act(self, lines):
        """`focus` brings the named window forward; everything else just succeeds."""
        self.lines += lines
        if lines[0].startswith("focus "):
            hit = [s for s in getattr(self, "windows", []) if all(q in f"{s['app']} {s['window']}" for q in lines[0].split('"')[1::2])]
            if not hit:
                return [f"{lines[0]} (error: no_window)"]
            self.snaps = hit[:1]
        return [lines[0] + " ok"]

    async def text_context(self):
        return self.snaps.pop(0) if len(self.snaps) > 1 else self.snaps[0]


class _Backend:
    def __init__(self):
        self.notes = []
        self.agent_logs = None

    def busy(self):
        return False

    async def send_note(self, text):
        self.notes.append(text)


class _W(LiveAgent):
    def __init__(self, session):
        self.s, self.backend, self.closed, self.trace = session, _Backend(), False, []
        self.turn, self.watcher, self.watch_goal, self.watch_round = 1, None, "", 0
        self.user_text = self.agent_text = self.sent = self.watch_name = ""
        self.watch_in, self.watch_log, self.note_turn, self.came_from = ("", ""), None, -1, None
        self.submitted_turn, self.act_lock, self.last_act_t = -1, asyncio.Lock(), None


def _fast(monkeypatch):
    monkeypatch.setattr(agent_mod, "WATCH_FIRST_S", 0.0)
    monkeypatch.setattr(agent_mod, "WATCH_POLL_S", 0.01)
    monkeypatch.setattr(agent_mod, "WATCH_STILL_S", 0.05)
    monkeypatch.setattr(agent_mod, "WATCH_STILL_APP_S", 0.05)


def _term(text, window="claude"):
    return {"app": "Terminal", "window": window, "terminal": True, "before": text}


def test_waits_while_the_terminal_agent_works_then_sends_a_note(monkeypatch):
    _fast(monkeypatch)
    busy = [_term("> fix it\n✻ Thinking… (esc to interrupt)")] * 20
    w = _W(_Session(busy + [_term("> fix it\n⏺ Done: the tests pass.\n> ")]))

    async def run():
        r = await w.tool_watch_agent("fix the failing test")
        await asyncio.wait_for(w.watcher, 5)
        return r

    r = asyncio.run(run())
    assert r["ok"] and r["round"] == 1
    assert len(w.backend.notes) == 1 and "looks done" in w.backend.notes[0]
    assert "fix the failing test" in w.backend.notes[0] and "Terminal - claude" in w.backend.notes[0]
    assert w.turn == 2  # the note is a request of its own: one submit allowed


def test_an_app_agent_is_done_when_the_screen_stops_moving(monkeypatch):
    _fast(monkeypatch)
    frames = [_Frame(s) for s in (0, 80, 160, 240)] + [_Frame(30)]
    w = _W(_Session([{"app": "Claude", "window": "Claude", "terminal": False}], frames))
    asyncio.run(w._watch_agent("draft the plan", 1))
    assert len(w.backend.notes) == 1 and "Claude - Claude" in w.backend.notes[0]


def test_rounds_are_capped_and_stop_ends_the_watch(monkeypatch):
    _fast(monkeypatch)
    monkeypatch.setattr(agent_mod, "WATCH_FIRST_S", 60.0)
    w = _W(_Session([_term("> ")]))

    async def run():
        out = [await w.tool_watch_agent("g") for _ in range(agent_mod.WATCH_ROUNDS + 1)]
        stopped = await w.tool_watch_agent(stop=True)
        await asyncio.sleep(0)
        return out, stopped

    out, stopped = asyncio.run(run())
    assert all(r["ok"] for r in out[:-1]) and not out[-1]["ok"]
    assert stopped == {"ok": True, "watching": False} and w.watcher.cancelled()


def test_an_agent_asking_permission_counts_as_done(monkeypatch):
    _fast(monkeypatch)
    ask = _term("● Running the tests\nDo you want to proceed?\n❯ 1. Yes\n  2. No\n\ntab to amend · esc to cancel")
    w = _W(_Session([_term("✻ Writing… (esc to interrupt)")] * 5 + [ask]))
    asyncio.run(w._watch_agent("add tests", 1))
    assert len(w.backend.notes) == 1 and "looks done" in w.backend.notes[0]


def test_waits_while_the_user_looks_at_another_tab(monkeypatch):
    _fast(monkeypatch)
    mine = "> add the tests for pal.py please\n"
    other = _term("~/repos $ tail -f server.log\nGET /health 200 in 3ms from 127.0.0.1\n", window="zsh")
    snaps = [_term(mine + "✻ Writing… (esc to interrupt)")] * 3 + [other] * 30 + [_term(mine + "⏺ Added 16 tests; all pass.\n> ")]
    w = _W(_Session(snaps))
    asyncio.run(w._watch_agent("add tests", 1))
    assert len(w.backend.notes) == 1 and "looks done" in w.backend.notes[0]
    assert w.s.snaps[0]["before"].startswith(mine)  # the note came only after the agent's tab was back


class _Ev:
    def __init__(self, name, **args):
        self.name, self.args = name, args


def test_enter_into_a_coding_agent_starts_the_watch_by_itself(monkeypatch):
    _fast(monkeypatch)
    monkeypatch.setattr(agent_mod, "WATCH_FIRST_S", 60.0)
    w = _W(_Session([_term("> write wordcount.py\n✻ Thinking… (esc to interrupt)")]))
    w.user_text = "get Claude to write wordcount.py, then tests, then run them"

    async def run():
        res = {"ok": True}
        await w._auto_watch(_Ev("act", lines=['type "write wordcount.py"', "press enter"]), res)
        w.watcher.cancel()
        return res

    res = asyncio.run(run())
    assert res["watching"] and w.watch_goal == w.user_text


def test_enter_into_a_plain_shell_or_a_note_app_does_not_watch(monkeypatch):
    _fast(monkeypatch)
    w = _W(_Session([_term("~ $ ls\nREADME.md\n~ $ ")]))
    res = {"ok": True}
    asyncio.run(w._auto_watch(_Ev("submit"), res))
    assert "watching" not in res and w.watcher is None
    w2 = _W(_Session([{"app": "Notes", "window": "Notes", "terminal": False}]))
    asyncio.run(w2._auto_watch(_Ev("act", lines=["press enter"]), res))
    assert w2.watcher is None
    w3 = _W(_Session([_term("Claude Code v2\n? for shortcuts")]))
    asyncio.run(w3._auto_watch(_Ev("act", lines=['type "hi"']), res))  # no Enter pressed
    assert w3.watcher is None


def test_a_spinner_in_the_title_is_not_another_tab(monkeypatch):
    _fast(monkeypatch)
    snaps = [_term("> run the tests\n✻ Running… (esc to interrupt)", window="⠂ tests — node")] * 3
    snaps += [_term("============ 16 passed in 0.02s ============\n> ", window="✳ tests — node")]
    w = _W(_Session(snaps))
    asyncio.run(w._watch_agent("run the tests", 1))
    assert len(w.backend.notes) == 1


def test_another_claude_tab_with_little_text_is_still_another_tab(monkeypatch):
    _fast(monkeypatch)
    mine = "> add the tests for wordcount.py please\n"
    snaps = [_term(mine + "✻ Writing… (esc to interrupt)", window="✳ wordcount — node")] * 3
    snaps += [_term("> 1\n", window="◑ Skydive notes — python")] * 30  # short lines only
    snaps += [_term(mine + "⏺ Added the tests.\n> ", window="⠂ wordcount — node")]
    w = _W(_Session(snaps))
    asyncio.run(w._watch_agent("add tests", 1))
    assert len(w.backend.notes) == 1 and w.s.snaps[0]["window"].endswith("wordcount — node")


# ---------------------------------------------------------------- session logs
def _claude_log(path, *records, title="Wordcount tests"):
    path.parent.mkdir(parents=True, exist_ok=True)
    out = [{"type": "ai-title", "aiTitle": title}] if not path.exists() else []
    now = datetime.now(timezone.utc).isoformat()
    for role, body in records:
        msg = {"content": body} if role == "user" else {"content": [{"type": "text", "text": body}], "stop_reason": "end_turn"}
        if role == "tool":
            role, msg = "assistant", {"content": [{"type": "tool_use", "name": body, "input": {}}], "stop_reason": "tool_use"}
        out.append({"type": role, "timestamp": now, "message": msg})
    with path.open("a") as f:
        f.writelines(json.dumps(r) + "\n" for r in out)


def _logs(tmp_path):
    return AgentLogs(claude_dir=tmp_path / "claude", codex_dir=tmp_path / "codex", events=tmp_path / "events.jsonl")


SENT = "write wordcount.py with tests"
MAIL = {"app": "Mail", "window": "Inbox", "field": True}


def test_the_log_says_when_an_agent_in_the_background_is_done(monkeypatch, tmp_path):
    _fast(monkeypatch)
    log = tmp_path / "claude/p/a.jsonl"
    _claude_log(tmp_path / "claude/p/other.jsonl", ("user", "something else"), ("assistant", "All done here."), title="Other")
    _claude_log(log, ("user", SENT), ("tool", "Bash"))
    w = _W(_Session([_term("✻ Thinking… (esc to interrupt)"), MAIL]))
    w.backend.agent_logs, w.sent = _logs(tmp_path), SENT

    async def run():
        await w.tool_watch_agent("get wordcount.py done")
        await asyncio.sleep(0.15)
        assert not w.backend.notes and w.watch_log.id == "a"
        assert w.s.events[-1] == ("live.watch", {"on": True, "name": "Claude"})
        _claude_log(log, ("assistant", "Wrote it; 16 tests pass."))
        await asyncio.wait_for(w.watcher, 5)

    asyncio.run(run())
    assert len(w.backend.notes) == 1
    assert "looks done" in w.backend.notes[0] and "Wrote it; 16 tests pass." in w.backend.notes[0]
    assert not [ln for ln in w.s.lines if ln.startswith("focus")]  # the user stays where they are


def test_replies_go_to_the_agents_window_and_the_user_comes_back(monkeypatch, tmp_path):
    _fast(monkeypatch)
    monkeypatch.setattr(agent_mod, "user_idle_s", lambda: 60.0)
    log = tmp_path / "claude/p/a.jsonl"
    _claude_log(log, ("user", SENT), ("assistant", "Wrote it. Shall I add tests?"))
    mine = _term("Wrote it. Shall I add tests?", window="✳ Wordcount tests — node")
    w = _W(_Session([MAIL]))
    w.s.windows = [mine, MAIL]
    w.backend.agent_logs = _logs(tmp_path)
    w.watch_log, w.watch_in = w.backend.agent_logs.match(sent=SENT), ("Terminal", "⠂ Wordcount tests — node")
    w.note_turn = w.turn
    asyncio.run(w._to_agent())
    assert w.s.snaps == [mine] and w.came_from == ("Mail", "Inbox")
    asyncio.run(w._back_to_user())
    assert w.s.snaps == [MAIL] and w.came_from is None
    # The tab is gone: refuse, and type nowhere.
    w.s.windows = [MAIL]
    assert "nothing was typed" in asyncio.run(w._to_agent()) and w.s.snaps == [MAIL]


def test_a_permission_prompt_in_the_background_comes_from_the_hook(tmp_path):
    log = tmp_path / "claude/p/a.jsonl"
    _claude_log(log, ("user", SENT), ("tool", "Bash"))
    logs = _logs(tmp_path)
    s = logs.match(sent=SENT)
    assert logs.refresh(s).state == "working"
    hook = {"session_id": "a", "message": "Claude needs your permission to use Bash", "notification_type": "permission_prompt"}
    agent_hook.main(io.StringIO(json.dumps(hook)), str(tmp_path / "events.jsonl"))
    agent_hook.main(io.StringIO(json.dumps({**hook, "notification_type": "idle_prompt"})), str(tmp_path / "events.jsonl"))
    assert logs.refresh(s).state == "asking" and "permission to use Bash" in s.question
    assert len((tmp_path / "events.jsonl").read_text().splitlines()) == 1
    with log.open("a") as f:
        f.write(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}}) + "\n")
    assert logs.refresh(s, since=time.time()).state == "working"


def test_stop_on_the_pill_ends_the_watch(monkeypatch):
    _fast(monkeypatch)
    w = _W(_Session([_term("✻ Thinking… (esc to interrupt)")]))

    async def run():
        await w.tool_watch_agent("g")
        await asyncio.sleep(0.05)
        await w.stop_watching()
        await asyncio.sleep(0)

    asyncio.run(run())
    assert w.watcher.cancelled() and w.s.events[-1] == ("live.watch", {"on": False, "name": None})
