"""The coding agents the user runs (Claude Code, Codex), followed through their
session logs: which session a window shows, whether it is working, done or
asking something, and what was said, all without looking at the screen.

A log says when a turn ends (Claude Code: an assistant message that stops with
`end_turn`; Codex: `task_complete`). It does not say when Claude Code shows a
permission prompt; `agent_hook.py`, run by Claude Code's Notification hook,
writes those to EVENTS_FILE.
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from .memory import _clip, plain_title

CLAUDE_LOGS = Path.home() / ".claude/projects"
CODEX_LOGS = Path.home() / ".codex/sessions"
EVENTS_FILE = Path.home() / "Library/Application Support/Lookout/agent-events.jsonl"
MAX_AGE_S = 30 * 60
FIRST_BYTES = 4_000_000  # first read of a log; later reads take only new bytes
MAX_CHARS = 3000
KEEP_TURNS = 60
NEWEST = {"Claude": 5, "Codex": 2}  # sessions of each kind to follow at once

# Records that can matter (tool output is skipped unparsed: it is most of a log).
_WANTED = re.compile(rb'"text"|"content":\s*"|"cwd"|"ai-title"|"custom-title"|"turn_duration"|"task_|"turn_aborted"|"tool_use"')
_ASKS = {"AskUserQuestion", "ExitPlanMode"}


def _injected(text: str) -> bool:
    t = text.lstrip()
    return not t or t.startswith(("<", "# AGENTS.md", "Caveat:", "This session is being continued"))


def _squash(text: str) -> str:
    return " ".join(re.sub(r"[*`#>|│⏺•]+", " ", text).split()).lower()


def _stamp(record: dict) -> float:
    try:
        return datetime.fromisoformat(str(record.get("timestamp")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


class Session:
    """One session log, read incrementally."""

    def __init__(self, name: str, path: Path):
        self.name, self.path = name, path  # "Claude" | "Codex"
        self.offset: int | None = None
        self.rest = b""
        self.mtime = 0.0
        self.cwd = self.title = ""
        self.turns: list[tuple[str, str]] = []
        self.state = ""  # working | done | asking
        self.question = ""  # what it asks, when asking
        self.last_t = 0.0  # time of the last message

    def read(self) -> None:
        st = self.path.stat()
        self.mtime = st.st_mtime
        if self.offset is not None and st.st_size < self.offset:
            self.__init__(self.name, self.path)  # rewritten: start over
            self.mtime = st.st_mtime
        cut = False
        if self.offset is None:
            self.offset = max(0, st.st_size - FIRST_BYTES)
            cut = self.offset > 0
        if st.st_size == self.offset:
            return
        with self.path.open("rb") as f:
            f.seek(self.offset)
            data = self.rest + f.read(st.st_size - self.offset)
        self.offset = st.st_size
        *lines, self.rest = data.split(b"\n")
        for ln in lines[1:] if cut else lines:  # a cut first line may start mid-record
            if b'"tool_result"' in ln:
                if self.name == "Claude" and b'"isSidechain":true' not in ln:
                    self.state, self.question = "working", ""
                continue
            if not _WANTED.search(ln):
                continue
            try:
                d = json.loads(ln)
            except ValueError:
                continue
            if isinstance(d, dict):
                (self._claude if self.name == "Claude" else self._codex)(d)
        del self.turns[:-KEEP_TURNS]

    def _add(self, role: str, texts: list[str]) -> str:
        text = "\n".join(t for t in texts if isinstance(t, str) and not _injected(t)).strip()
        if text:
            self.turns.append((role, text))
        return text

    def _claude(self, d: dict) -> None:
        kind = d.get("type")
        if kind in ("ai-title", "custom-title"):
            self.title = str(d.get("customTitle") or d.get("aiTitle") or self.title)
            return
        if d.get("isMeta") or d.get("isSidechain"):
            return
        if kind == "system" and d.get("subtype") == "turn_duration":
            self.state, self.question = "done", ""
        if kind not in ("user", "assistant"):
            return
        self.cwd = d.get("cwd") or self.cwd
        self.last_t = _stamp(d) or self.last_t
        msg = d.get("message") or {}
        content = msg.get("content")
        blocks = [c for c in content if isinstance(c, dict)] if isinstance(content, list) else []
        texts = [content] if isinstance(content, str) else [c.get("text", "") for c in blocks if c.get("type") == "text"]
        if kind == "user":
            if texts and texts[0].startswith("[Request interrupted"):
                self.state, self.question = "done", ""
            elif self._add("user", texts):
                self.state, self.question = "working", ""
            return
        text = self._add("agent", texts)
        asks = [c for c in blocks if c.get("type") == "tool_use" and c.get("name") in _ASKS]
        if asks:
            self.state = "asking"
            qs = (asks[0].get("input") or {}).get("questions") or []
            self.question = " / ".join(str(q.get("question", "")) for q in qs if isinstance(q, dict)) or "whether to go ahead with its plan"
        elif msg.get("stop_reason") in ("end_turn", "stop_sequence", "max_tokens", "refusal"):
            if text:
                self.state, self.question = "done", ""
        else:
            self.state, self.question = "working", ""

    def _codex(self, d: dict) -> None:
        p = d.get("payload")
        if not isinstance(p, dict):
            return
        kind = p.get("type")
        self.last_t = _stamp(d) or self.last_t
        if d.get("type") in ("session_meta", "turn_context") and p.get("cwd"):
            self.cwd = p["cwd"]
        elif kind == "task_started":
            self.state = "working"
        elif kind in ("task_complete", "turn_aborted"):
            self.state = "done"
        elif d.get("type") == "response_item" and kind == "message" and p.get("role") in ("user", "assistant"):
            texts = [c.get("text", "") for c in p.get("content") or []
                     if isinstance(c, dict) and c.get("type") in ("input_text", "output_text")]
            if self._add("user" if p["role"] == "user" else "agent", texts) and p["role"] == "user":
                self.state = "working"

    @property
    def id(self) -> str:
        return self.path.stem

    def got(self, sent: str) -> bool:
        """The prompt `sent` is in the log (short ones, like "1", are not looked for)."""
        q = _squash(sent)[:160]
        return len(q) < 8 or any(q in _squash(t) for r, t in self.turns[-12:] if r == "user")

    def answer(self) -> str:
        """What the agent said since the last prompt (its last few messages)."""
        out: list[str] = []
        for role, text in reversed(self.turns):
            if role == "user" or len(out) == 3:
                break
            out.insert(0, text)
        return "\n\n".join(out)

    def digest(self, now: float, max_chars: int = MAX_CHARS) -> str:
        """Its folder and the last prompts and answers, newest kept."""
        if not self.turns:
            return ""
        name = {"Claude": "Claude Code"}.get(self.name, self.name)
        who = {"user": "User", "agent": name}
        # The last few prompts matter most; agent narration must not crowd them out.
        users = [i for i, (r, _) in enumerate(self.turns) if r == "user"][-3:]
        agents = [i for i, (r, _) in enumerate(self.turns) if r == "agent"][-5:]
        out: list[str] = []
        used = 0
        for i in sorted(set(users + agents), reverse=True):
            role, text = self.turns[i]
            short = _clip(re.sub(r"\n{3,}", "\n\n", text), 600)
            line = f"{who[role]}: {short}"
            if used + len(line) > max_chars and out:
                break
            out.append(line)
            used += len(line)
        where = self.cwd.replace(str(Path.home()), "~", 1) if self.cwd else "?"
        ago = max(0, int(now - self.mtime))
        when = f"last active {ago // 60} min ago" if ago >= 60 else "active now"
        state = {"working": ", working", "done": ", waiting for the user", "asking": ", asking the user something"}.get(self.state, "")
        return f"{name} session in {where}, {when}{state}\n" + "\n".join(reversed(out))


class AgentLogs:
    """The sessions changed in the last `max_age_s`. Safe to call from threads."""

    def __init__(self, claude_dir: Path = CLAUDE_LOGS, codex_dir: Path = CODEX_LOGS,
                 max_age_s: float = MAX_AGE_S, max_chars: int = MAX_CHARS, events: Path = EVENTS_FILE):
        self.claude_dir, self.codex_dir, self.events = claude_dir, codex_dir, events
        self.max_age_s, self.max_chars = max_age_s, max_chars
        self.known: dict[Path, Session] = {}
        self.lock = threading.Lock()

    def _recent(self, now: float) -> list[Session]:
        """Newest first, each read up to its end."""
        out: list[Session] = []
        for name, root, pattern in (("Claude", self.claude_dir, "*/*.jsonl"), ("Codex", self.codex_dir, "*/*/*/rollout-*.jsonl")):
            hits = []
            for p in root.glob(pattern) if root.is_dir() else ():
                try:
                    m = p.stat().st_mtime
                except OSError:
                    continue
                if now - m <= self.max_age_s:
                    hits.append((m, p))
            for _, p in sorted(hits, reverse=True)[: NEWEST[name]]:
                s = self.known.setdefault(p, Session(name, p))
                try:
                    s.read()
                except OSError:
                    continue
                out.append(s)
        for p in [p for p, s in self.known.items() if s not in out and now - s.mtime > self.max_age_s]:
            del self.known[p]
        return sorted(out, key=lambda s: s.mtime, reverse=True)

    def refresh(self, s: Session, since: float = 0.0) -> Session:
        """Bring one session up to date, permission prompts shown after `since` included."""
        with self.lock:
            try:
                s.read()
            except OSError:
                return s
            if s.state == "working" and s.name == "Claude" and (q := self._prompt(s, since)):
                s.state, s.question = "asking", q
            return s

    def _prompt(self, s: Session, since: float) -> str:
        """The permission prompt Claude Code shows in this session now, from its hook."""
        try:
            lines = self.events.read_text().splitlines()[-50:]
        except OSError:
            return ""
        for ln in reversed(lines):
            try:
                e = json.loads(ln)
            except ValueError:
                continue
            if e.get("session") == s.id:
                # Once answered, the log goes on past the prompt.
                return str(e.get("message") or "permission") if float(e.get("t", 0)) > max(s.last_t, since) else ""
        return ""

    def match(self, window: str = "", screen: str = "", sent: str = "", now: float | None = None) -> Session | None:
        """The session a window shows: by the prompt just sent to it, its title
        in the window's title, or its last answer on the screen."""
        with self.lock:
            sessions = self._recent(time.time() if now is None else now)
        title, seen = _squash(plain_title(window)), _squash(screen)
        best, top = None, 0
        for s in sessions:
            score = 0
            if len(_squash(sent)) >= 8 and s.got(sent):
                score += 100
            own = _squash(plain_title(s.title))
            if len(own) >= 6 and own in title:
                score += 50
            if seen:
                lines = [q for t in s.answer().splitlines() if len(q := _squash(t)[:60]) >= 24][-15:]
                score += 10 * sum(q in seen for q in lines)
            if score > top:
                best, top = s, score
        return best

    def digest(self, snap: dict | None = None, now: float | None = None) -> str:
        """The session in the front window, else the one used last."""
        now = time.time() if now is None else now
        s = None
        if snap and (snap.get("terminal") or snap.get("app") in ("Claude", "Codex")):
            s = self.match(str(snap.get("window") or ""), str(snap.get("before") or "") if snap.get("terminal") else "", now=now)
            if s is not None:
                return "This is the session in the front window.\n" + s.digest(now, self.max_chars)
        with self.lock:
            for s in self._recent(now):
                if (d := s.digest(now, self.max_chars)):
                    return d
        return ""
