"""Claude Code's Notification hook: note that a session shows a permission
prompt, so Tandem can tell while the window is in the background. Reads the
hook's JSON on stdin, writes one line, never blocks or fails Claude Code.
Standard library only; run with /usr/bin/python3."""
import json
import os
import sys
import time

FILE = os.path.expanduser("~/Library/Application Support/Lookout/agent-events.jsonl")
QUIET = ("idle_prompt", "auth_success")  # not questions


def main(stdin=sys.stdin, path=FILE):
    try:
        d = json.load(stdin)
        if d.get("notification_type") in QUIET or "waiting for your input" in str(d.get("message", "")):
            return
        line = json.dumps({"t": time.time(), "session": d.get("session_id"), "message": str(d.get("message", ""))[:300]})
        old = []
        if os.path.exists(path):
            with open(path) as f:
                old = f.read().splitlines()[-50:]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = "%s.%d" % (path, os.getpid())
        with open(tmp, "w") as f:
            f.write("\n".join(old + [line]) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        pass


if __name__ == "__main__":
    main()
