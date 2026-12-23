"""What the user told Tandem to remember about them: "shorter answers", "I use
Chrome for work". Plain text, one per line, kept until they take it away (by
voice, or in Settings > Memory, which reads the same file). Goes into the
system prompt of every turn."""
from __future__ import annotations

import os
import re
from pathlib import Path

FILE = Path.home() / "Library/Application Support/Lookout/about-me.txt"
MAX, MAX_CHARS = 40, 200
_SECRET = re.compile(r"password|passcode|passwort|\bpin\b|api.?key|secret key|密碼|密码|驗證碼|验证码|\b(?:\d[ -]?){12,19}\b|\bsk-\w{8}", re.I)


def load() -> list[str]:
    try:
        return [ln.strip()[:MAX_CHARS] for ln in FILE.read_text().splitlines() if ln.strip()][-MAX:]
    except (OSError, UnicodeDecodeError):
        return []


def _save(lines: list[str]) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text("".join(f"{ln}\n" for ln in lines))
    os.chmod(tmp, 0o600)
    tmp.replace(FILE)


def add(text: str) -> str | None:
    """Remember it; returns why not, or None."""
    text = " ".join(text.split())
    if not text:
        return "nothing to remember"
    if len(text) > MAX_CHARS:
        return f"too long: say it in under {MAX_CHARS} characters"
    if _SECRET.search(text):
        return "passwords, codes and card numbers are never remembered"
    lines = load()
    if text.lower() in (ln.lower() for ln in lines):
        return None
    if len(lines) >= MAX:
        return f"{MAX} things are remembered already: ask the user which one to forget"
    _save([*lines, text])
    return None


def forget(text: str) -> list[str]:
    """Take away the line that is, or contains, this. Returns what went; [] if none or not clear which."""
    want, lines = " ".join(text.lower().split()), load()
    if not want:
        return []
    gone = [ln for ln in lines if ln.lower() == want] or [ln for ln in lines if want in ln.lower()]
    if len(gone) != 1:
        return []
    _save([ln for ln in lines if ln not in gone])
    return gone


def block() -> str:
    lines = load()
    return "\n\nWhat the user asked you to remember (follow it):\n" + "\n".join(f"- {ln}" for ln in lines) if lines else ""
