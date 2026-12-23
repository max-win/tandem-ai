"""Run one shell command for the live agent, on this Mac or over ssh on one of the
user's other machines (the `machines` setting). Meant for looking things up; `refusal` blocks the obviously
destructive commands, since the model also reads untrusted text off the screen."""

from __future__ import annotations

import asyncio
import re
import time

from ..config import current

TIMEOUT_S = 12
MAX_OUT = 4000
THIS = {"", "this", "mac", "macbook"}
REMOTE_PATH = "export PATH=$HOME/.local/bin:/opt/homebrew/bin:$PATH; cd ~ && "

# Command words that change or destroy things, checked at the start of every
# pipeline segment (after sudo/env/xargs etc. are themselves refused).
BLOCKED = {
    "rm", "rmdir", "mv", "dd", "mkfs", "shred", "srm", "truncate", "chmod", "chown", "chflags",
    "sudo", "su", "doas", "kill", "killall", "pkill", "shutdown", "reboot", "halt", "launchctl",
    "diskutil", "tmutil", "csrutil", "nvram", "pmset", "defaults", "osascript", "crontab",
    "xargs", "eval", "exec", "source", ".", "env", "nohup", "curl", "wget", "scp", "rsync", "ssh",
    "brew", "pip", "pip3", "uv", "npm", "pnpm", "yarn", "trash", "security", "open", "tee", "ln",
}
GIT_WRITES = {"push", "reset", "clean", "checkout", "switch", "restore", "rebase", "merge", "commit", "rm", "mv", "stash", "gc", "branch", "tag", "am", "apply", "pull", "fetch"}
BAD_PATTERNS = [
    (re.compile(r"\bfind\b.*\s-(delete|exec|execdir|ok|fprint\w*)\b"), "find that changes files"),
    (re.compile(r"\bsed\b.*\s-[a-zA-Z]*i"), "sed -i edits files"),
    (re.compile(r"\bperl\b.*\s-[a-zA-Z]*i"), "perl -i edits files"),
]
GIT_LISTING = {"branch", "tag"}  # read-only when given only listing flags
GIT_LIST_FLAGS = {"-a", "-r", "-v", "-vv", "-l", "--list", "--all", "--remotes", "--show-current", "--merged", "--no-merged", "--contains", "-n"}


def git_read_only(args: list[str]) -> bool:
    sub, rest = args[0], args[1:]
    if sub in GIT_LISTING:
        return all(a in GIT_LIST_FLAGS for a in rest)
    return sub == "stash" and bool(rest) and rest[0] in {"list", "show"}


SEGMENT_SPLIT = re.compile(r"\|\||&&|[|;&\n]|\$\(|`|\(")


def refusal(cmd: str) -> str | None:
    """Why `cmd` is refused, or None if it may run."""
    if ">" in re.sub(r"\d?>&\d|2>\s*/dev/null", "", cmd):
        return "writes to a file"
    for pattern, why in BAD_PATTERNS:
        if pattern.search(cmd):
            return why
    for segment in SEGMENT_SPLIT.split(cmd):
        words = segment.strip().split()
        while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=\S*", words[0]):
            words = words[1:]  # leading VAR=value assignments
        if not words:
            continue
        head = words[0].rsplit("/", 1)[-1]
        if head in BLOCKED:
            return f"'{head}' can change the system"
        if head == "git" and len(words) > 1 and words[1] in GIT_WRITES and not git_read_only(words[1:]):
            return f"'git {words[1]}' changes the repository"
    return None


def command(cmd: str, machine: str) -> list[str]:
    if host := current().machines.get(machine):
        return ["ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", host, REMOTE_PATH + cmd]
    return ["/bin/zsh", "-c", "cd ~ && " + cmd]


async def run(cmd: str, machine: str = "") -> dict:
    cmd, machine = cmd.strip(), machine.strip().lower()
    machine = "this" if machine in THIS else machine
    if not cmd:
        return {"ok": False, "error": "empty command"}
    if machine != "this" and machine not in current().machines:
        return {"ok": False, "error": f"machine must be one of {['this', *current().machines]}"}
    why = refusal(cmd)
    if why:
        return {"ok": False, "error": f"refused: {why}. Only commands that look at things are allowed."}
    start = time.monotonic()
    proc = await asyncio.create_subprocess_exec(*command(cmd, machine), stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), TIMEOUT_S)
    except asyncio.TimeoutError:
        proc.kill()
        return {"ok": False, "machine": machine, "error": f"no result within {TIMEOUT_S}s"}
    text = out.decode(errors="replace").strip()
    return {"ok": proc.returncode == 0, "machine": machine, "exit": proc.returncode, "output": text[:MAX_OUT],
            "truncated": len(text) > MAX_OUT, "ms": round((time.monotonic() - start) * 1000)}
