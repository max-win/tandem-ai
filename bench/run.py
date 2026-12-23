"""Give Tandem everyday jobs in a practice window and count what it gets right.

    .venv/bin/python bench/run.py                 all jobs, once
    .venv/bin/python bench/run.py --only "tick,choose" --label "new prompt"

Only the page counts, not what Tandem says. It needs the app built and set up, and
Google Chrome, which it opens with an empty profile. Tandem works on the real screen:
leave the Mac alone while it runs (about three minutes), or it stops. Your own
history is not read or changed; Tandem is restarted before and after.
"""
import argparse
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from jobs import JOBS, PAGE, wrong

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app/build/Tandem.app"
CHROME = "/Applications/Google Chrome.app"
LOG = Path.home() / "Library/Logs/Lookout/brain.log"
LIMIT_S = 40
now_job, states, changes = [0], {}, {}


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/next"):
            here = int(self.path.rsplit("=", 1)[1])
            body = "stay" if here == now_job[0] else str(now_job[0])
        elif m := re.fullmatch(r"/job/(\d+)", self.path):
            i = int(m[1])
            body = PAGE % (JOBS[i].html, i, i)
        else:
            self.send_error(404)
            return
        self._send(body)

    def do_POST(self):
        d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if d["state"] != states.get(d["job"]):
            states[d["job"]] = d["state"]
            changes.setdefault(d["job"], []).append(time.monotonic())
        self._send("")

    def _send(self, body):
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def pids(name):
    return set(subprocess.run(["pgrep", "-x", name], capture_output=True, text=True).stdout.split())


def front() -> str:
    asn = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True).stdout.strip()
    out = subprocess.run(["lsappinfo", "info", "-only", "pid", asn], capture_output=True, text=True).stdout
    return (re.findall(r'pid\D+(\d+)', out) or [""])[0]


def restart(env: dict[str, str]):
    for pattern in ("Tandem.app/Contents/MacOS/Tandem", "lookout.cli serve"):
        subprocess.run(["pkill", "-f", pattern])
        time.sleep(1)
    subprocess.run(["open", *[x for k, v in env.items() for x in ("--env", f"{k}={v}")], str(APP)], check=True)
    for _ in range(40):
        time.sleep(0.5)
        if subprocess.run(["lsof", "-ti", ":8775", "-sTCP:LISTEN"], capture_output=True).stdout:
            break
    time.sleep(2)


def say(text):
    subprocess.run([sys.executable, str(ROOT / "app/scripts/brain_ctl.py"), "live_text", "--act", text],
                   env={**os.environ, "LOOKOUT_PORT": "8775"}, stdout=subprocess.DEVNULL, check=True)


def do(i: int, chrome: str) -> dict:
    job, t = JOBS[i], time.monotonic()
    if now_job[0] != i:
        states.pop(i, None)  # the page is loaded again
    now_job[0] = i
    while i not in states and time.monotonic() - t < 5:
        time.sleep(0.05)
    time.sleep(1.2)  # the picture and the list have the new page
    before = dict(states[i])
    changes[i] = []
    if front() != chrome:
        raise SystemExit("The practice window is not in front any more: stopped.")
    at, t0 = LOG.stat().st_size, time.monotonic()
    say(job.say)
    reply = None
    while reply is None and time.monotonic() - t0 < LIMIT_S:
        time.sleep(0.05)
        with LOG.open("rb") as f:
            f.seek(at)
            new = f.read().decode(errors="replace")
        reply = re.search(r" reply typed (.*)", new)
    took = time.monotonic() - t0
    time.sleep(0.4)
    said = re.findall(r"studio live: heard=.*? reply=(.*)", new)
    steps = re.findall(r'live agent: tool act \{"lines": (\[.*?\])\} ->', new)
    why = "no answer in time" if reply is None else wrong(job, before, states[i])
    if not why and job.asks and not said:
        why = "said nothing"
    return {"job": job.name, "ok": not why, "why": why, "first": round(changes[i][0] - t0, 2) if changes[i] else None,
            "last": round(changes[i][-1] - t0, 2) if changes[i] else None, "took": round(took, 2), "said": said[-1:] and said[-1], "steps": steps}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--only", default="", help="names of jobs, with commas")
    p.add_argument("--times", type=int, default=1, help="how often to go through them; with --only, name two jobs or more")
    p.add_argument("--label", default="")
    p.add_argument("--env", action="append", default=[], help="NAME=VALUE for the app, to compare two versions")
    p.add_argument("--out", type=Path, help="write the whole record here (JSON)")
    a = p.parse_args()
    only = {x.strip() for x in a.only.split(",") if x.strip()}
    todo = [i for i, j in enumerate(JOBS) if not only or j.name in only]
    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    now_job[0] = todo[0]
    restart({"LOOKOUT_STUDIO_TRACE": "1", "LOOKOUT_LIVE_MEMORY": "0", "LOOKOUT_AGENT_LOGS": "0", **dict(e.split("=", 1) for e in a.env)})
    profile, had, results, chrome = tempfile.mkdtemp(prefix="tandem-bench-"), pids("Google Chrome"), [], ""
    try:
        subprocess.run(["open", "-n", CHROME, "--args", f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
                        f"--app=http://127.0.0.1:{server.server_port}/job/{todo[0]}"], check=True)
        time.sleep(5)
        chrome = next(iter(pids("Google Chrome") - had), "")
        for i in todo * a.times:
            r = do(i, chrome)
            results.append(r)
            print(f"{'right' if r['ok'] else 'WRONG'}  {r['job']:16} first {r['first'] or '-':>5}  last {r['last'] or '-':>5}  {r['why']}", flush=True)
    finally:
        if chrome:
            subprocess.run(["kill", chrome])
            time.sleep(1)
        shutil.rmtree(profile, ignore_errors=True)
        restart({"LOOKOUT_STUDIO_TRACE": "1"} if os.environ.get("LOOKOUT_STUDIO_TRACE") else {})
    good = [r for r in results if r["ok"] and r["first"]]
    print(f"\n{a.label or 'Tandem'}: {sum(r['ok'] for r in results)} of {len(results)} right"
          + (f"; middle time to the first change {statistics.median(r['first'] for r in good):.1f} s, to the last {statistics.median(r['last'] for r in good):.1f} s" if good else ""))
    if a.out:
        a.out.write_text(json.dumps({"label": a.label, "results": results}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
