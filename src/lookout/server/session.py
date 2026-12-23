"""One app, one task store and at most one acting turn at a time."""

import asyncio
import os
import sys
import json
import math
import struct
import uuid
from dataclasses import asdict
from io import BytesIO

from PIL import Image

from ..audio.stt import make_stt
from ..brain import BrainConfig
from ..capture.ring import FrameRing
from ..clock import SessionClock
from ..decide import Question, get_decider
from ..providers import get_provider
from ..tasks import TaskStore
from ..types import Frame
from .dispatch import DryRunOnly, SessionBrain, WireGate, WireSink, scripted

HEADER = struct.Struct(">BdI")
MODES = {"dry-run", "background", "drive"}


def _inside(a, b):
    return a is not b and b[0] <= a[0] and b[1] <= a[1] and a[0] + a[2] <= b[0] + b[2] and a[1] + a[3] <= b[1] + b[3]


def _one_window(a, b):
    """A full-screen browser's toolbar is a window of its own on top of the page: a strip as wide as the page and touching it."""
    low, high = sorted((a, b), key=lambda w: w[3])
    return (abs(a[0] - b[0]) <= 2 and abs(a[2] - b[2]) <= 2 and low[3] * 3 <= high[3]
            and low[1] <= high[1] <= low[1] + low[3] + 2)


class Session:
    def __init__(self, cfg, ws=None):
        self.ws = ws
        self.local = ws is None
        self.cfg = cfg
        self.id = "s_" + uuid.uuid4().hex
        self.clock = SessionClock()
        self.ring = FrameRing(cfg.ring_size)
        self.tasks = TaskStore()
        self.mode = "dry-run"
        self.modes = {"dry-run"}
        self.consent = False
        self.serial = 0
        self.pending = {}
        self.audio = bytearray()
        self.job = None
        self.current = None
        self.stopping = False
        self.stopped = set()
        self.state = {}
        self.held = set()
        self.status = "Listening"
        self.fresh_after = None
        self.transcription = None
        self.display = 0
        self.live = None
        self.live_act_pref = None  # the app's last Computer use switch, from live.start
        self.live_provider = None  # and the live backend it asked for
        # Set from session.create when the client limits itself to one app
        # (frames masked and cropped to its windows).
        self.target_app = None
        self.last_error = None
        self.front_app, self.front_windows, self.front_menus = "", [], []  # from the last ax.query
        self.act_about = ""  # the name of what the current live click is on
        self.capabilities = set()
        self.acted = []  # (t, verb, line) for every acknowledged mutating command
        self.telemetry = None  # also set by the bench for planner runs
        if getattr(cfg, "log_sessions", False):
            from ..telemetry import Telemetry

            self.telemetry = Telemetry(cfg.runs_dir, self.clock, session_id=self.id)

    async def emit(self, kind, **data):
        if self.ws is not None:
            await self.ws.send(
                json.dumps(
                    dict(
                        type=kind,
                        id="evt_" + uuid.uuid4().hex,
                        session=self.id,
                        ts=self.clock.now(),
                        data=data,
                    ),
                    allow_nan=False,
                )
            )

    async def label(self, value):
        if value in ("Paused", "Listening"):
            self.held.clear()
        if value != self.status:
            self.status = value
            await self.emit("computer.label.updated", label=value)

    async def request(self, key, kind, timeout, **data):
        future = self.pending[key] = asyncio.get_running_loop().create_future()
        try:
            await self.emit(kind, **data)
            return await asyncio.wait_for(future, timeout)
        except TimeoutError:
            return None
        finally:
            self.pending.pop(key, None)

    def resolve(self, key, value):
        future = self.pending.get(key)
        if future and not future.done():
            future.set_result(value)

    def validate_mode(self, mode):
        if mode not in MODES or mode not in self.modes:
            raise ValueError("mode unavailable on this client")
        if mode == "drive" and not self.consent:
            raise ValueError("drive requires explicit app consent")

    def scripted_ok(self, mode):
        """May a scripted model (fake:) send input in `mode`? Dry-run always.
        Otherwise only background mode for a client that limits capture and
        input to one declared app (`target_app`, e.g. FixtureApp in tests
        and benches): events then go to that app's pid and nowhere else."""
        return mode == "dry-run" or (mode == "background" and bool(self.target_app) and not self.local)

    async def create(self, data):
        modes = data.get("modes", [])
        displays = data.get("displays", [])
        if not isinstance(modes, list) or not isinstance(displays, list):
            raise ValueError("invalid session capabilities")
        if displays and (type(displays[0]["id"]) is not int or not 0 <= displays[0]["id"] <= 0xFFFFFFFF):
            raise ValueError("invalid display")
        self.modes = MODES.intersection(modes) | {"dry-run"}
        self.consent = data.get("drive_consent") is True
        self.mode = data.get("mode", "dry-run")
        self.validate_mode(self.mode)
        if data.get("displays"):
            self.display = data["displays"][0]["id"]
        self.capabilities = {c for c in data.get("capabilities", []) if isinstance(c, str)}
        target = data.get("target_app")
        if target is not None and not (isinstance(target, str) and len(target) <= 256 and target.isprintable()):
            raise ValueError("invalid target_app")
        self.target_app = target if isinstance(target, str) and target.strip() else None
        await self.emit(
            "session.created",
            session=self.id,
            brain="lookout/0.2",
            provider=self.cfg.provider,
            decider=self.cfg.decider,
        )
        await self.emit("computer.label.updated", label=self.status)

    def media(self, msg):
        kind, ts, seq = HEADER.unpack_from(msg)
        if not math.isfinite(ts) or ts < 0:
            raise ValueError('invalid timestamp')
        payload = msg[HEADER.size :]
        if kind == 2 and self.live is not None:
            if len(payload) % 2:
                raise ValueError("invalid PCM16")
            self.live.feed_audio(payload)
            return
        if kind == 2:
            if len(payload) % 2 or len(self.audio) + len(payload) > 24000 * 2 * 120:
                self.audio.clear()
                raise ValueError("invalid or oversized PCM16")
            self.audio.extend(payload)
            return
        if kind != 1 or (self.ring.newest() and seq <= self.ring.seq):
            raise ValueError("invalid frame kind or sequence")
        try:
            image = Image.open(BytesIO(payload), formats=["JPEG"])
        except Image.DecompressionBombError as exc:
            raise ValueError("frame too large") from exc
        with image as im:
            if im.width * im.height > 16000000:
                raise ValueError("frame too large")
            im.load()
            w, h = im.size
        prev = self.ring.newest()
        self.ring.push(
            Frame(
                payload,
                w,
                h,
                self.clock.now(),
                changed=not prev or prev.jpeg != payload,
                meta={"client_ts": ts, "display": self.display},
            ),
            seq=seq,
        )

    async def listen(self, pcm):
        try:
            import array
            a = array.array("h", pcm[: len(pcm) // 2 * 2])
            peak = max((abs(x) for x in a), default=0)
            text = await make_stt(self.cfg.stt, self.cfg).transcribe(pcm, 24000)
            print(f"voice: {len(pcm) / 48000:.1f}s peak={peak} text={text!r}", file=sys.stderr, flush=True)
            if text.strip():
                await self.start(text)
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"[:300]  # local only, for logs and benches
            print(f"voice error: {self.last_error}", file=sys.stderr, flush=True)
            await self.emit(
                "error", code="audio", message="Cannot transcribe or start task"
            )

    async def receive(self, msg):
        if isinstance(msg, bytes):
            self.media(msg)
            return
        event = json.loads(msg)
        d = event["data"]
        if not isinstance(d, dict):
            raise ValueError("invalid event data")
        match event["type"]:
            case "media.frame.meta":
                if type(d["seq"]) is not int or ("display" in d and (
                    type(d["display"]) is not int or not 0 <= d["display"] <= 0xFFFFFFFF
                )):
                    raise ValueError("invalid frame metadata")
                for f in self.ring.latest(self.cfg.ring_size):
                    if f.seq == d["seq"]:
                        f.meta.update(
                            {
                                k: d[k]
                                for k in ("display", "scale", "changed_rect", "region", "windows")
                                if k in d
                            }
                        )
            case "input.audio.end":
                if (
                    not self.audio
                    or self.transcription
                    and not self.transcription.done()
                ):
                    raise ValueError("missing audio or busy")
                self.transcription = asyncio.create_task(self.listen(bytes(self.audio)))
                self.audio.clear()
            case "input.text.append":
                if self.live is not None:
                    # Live is on: typed text is a question for the live model, not a task.
                    text = str(d["text"])[:4000]
                    if hasattr(self.live, "heard"):
                        self.live.heard(text)
                    await self.live.backend.send_text(text)
                else:
                    await self.start(d["text"])
            case "client.state":
                held = d.get("held", [])
                if not isinstance(held, list) or not all(isinstance(k, str) for k in held):
                    raise ValueError("invalid held keys")
                self.state.update(d)
                if "drive_consent" in d:
                    self.consent = d["drive_consent"] is True
                    if not self.consent and self.mode == "drive":
                        await self.stop()
                        self.mode = "dry-run"
            case "computer.command.results":
                for r in d["results"]:
                    if r["cmd_id"] == getattr(self, "cmd_id", None):
                        self.resolve(r["cmd_id"], r)
            case "confirm.reply":
                if d["confirm_id"] != getattr(self, "cmd_id", None):
                    self.resolve(d["confirm_id"], d["approved"] is True)
            case "computer.input.nack":
                await self.stop()
                if d.get("scope") == "escape":
                    await self.live_stop()  # Esc twice ends the live session too
            case "live.start":
                await self.live_start(d.get("provider"), act=d.get("act"))
            case "live.stop":
                await self.live_stop()
            case "live.watch":  # Stop on the "Watching Claude" pill
                if self.live is not None and d.get("on") is False and hasattr(self.live, "stop_watching"):
                    await self.live.stop_watching()
            case "live.guide":  # the user clicked in the marked place
                if self.live is not None and d.get("hit") is True and hasattr(self.live, "guide"):
                    self.live.guide.clicked.set()
            case "live.sketch":  # which step it shows, or that the user closed it
                if self.live is not None and hasattr(self.live, "sketch"):
                    await self.live.sketch.seen(d)
            case "ax.result":
                self.resolve(d["query_id"], d)
            case "task.activate" | "task.dismiss" | "task.finish":
                key = int(d["task_id"])
                if not self.tasks.get(key):
                    raise ValueError("unknown task")
                if self.current == key or (
                    event["type"] == "task.activate"
                    and self.job
                    and not self.job.done()
                ):
                    await self.stop()
                if event["type"] == "task.activate":
                    await self.start(self.tasks.get(key).title, key=key)
                else:
                    self.tasks.done(key)
                    if event["type"] == "task.dismiss":
                        self.stopped.add(key)
                    else:
                        self.stopped.discard(key)
                    await self.publish_tasks()
            case _:
                raise ValueError("unknown event")

    def describe(self, t):
        if t is None:
            raise ValueError("unknown task")
        return dict(
            task_id=t.id,
            title=t.title,
            state="stopped" if t.id in self.stopped else t.status,
            notes=self.tasks.notes(t.id),
        )

    async def publish_tasks(self):
        for t in self.tasks.list():
            await self.emit("task.updated", **self.describe(t))

    def brain(self, provider=None, decider=None, planning=False):
        """planning=True: the provider writes the lines (a task), not the owner (`act`)."""
        cfg = self.cfg
        decision = get_decider(decider or cfg.decider, cfg)
        sink = WireSink(self, scripted=planning and scripted(provider or cfg.provider))
        sink.held.keys = list(self.state.get("held", []))
        b = SessionBrain(
            provider=get_provider(provider or cfg.provider, cfg),
            decider=decision,
            ring=self.ring,
            executor=sink,
            clock=self.clock,
            tasks=self.tasks,
            gate=WireGate(self, decision),
            printer=lambda _: None,
            telemetry=self.telemetry,
            config=BrainConfig(
                dry_run=self.mode == "dry-run",
                max_turns=cfg.max_turns,
                max_seconds=cfg.max_seconds,
                max_tokens=cfg.max_tokens,
                frames_per_turn=cfg.frames_per_turn,
                app_response_timeout_s=cfg.app_response_timeout_s,
                coordinate_space=cfg.coordinate_space,
            ),
        )
        # drive_consent is the app's business, not the planner's: models read
        # "drive_consent": false as "not allowed to act" and give up.
        state = {k: v for k, v in self.state.items() if k != "drive_consent"}
        if state:
            b.hints.append("Client state (untrusted): " + json.dumps(state)[:1024])
        return b

    def idle(self):
        if self.stopping or self.job and not self.job.done():
            raise ValueError("busy, stop the active task first")

    async def start(self, text, mode=None, provider=None, decider=None, key=None):
        self.idle()
        if not text.strip():
            raise ValueError("empty task")
        self.validate_mode(mode or self.mode)
        # A scripted planner (fake:demo and friends) replays fixed clicks and
        # keys without looking at the screen: never let them reach a real app.
        if scripted(provider or self.cfg.provider) and not self.scripted_ok(mode or self.mode):
            raise DryRunOnly()
        previous = self.mode
        self.mode = mode or self.mode
        try:
            b = self.brain(provider, decider, planning=True)
        except Exception:
            self.mode = previous
            raise
        t = self.tasks.activate(key) if key else self.tasks.add(text, activate=True)
        if self.telemetry:
            self.telemetry.event("task_start", task_id=t.id, mode=self.mode)
        self.stopped.discard(t.id)
        self.current = t.id
        self.job = asyncio.create_task(self.plan(b, t))
        return self.describe(t)

    async def fresh(self):
        if self.fresh_after is not None:
            if not await self.ring.wait_for(lambda f: f.t > self.fresh_after, 5):
                raise ValueError("waiting for a fresh frame")
            self.fresh_after = None

    async def plan(self, b, t):
        try:
            await self.publish_tasks()
            await self.label("Thinking")
            async with asyncio.timeout(self.cfg.max_seconds):
                await self.fresh()
                result = await b.run(t.title)
            self.tasks.note(result.summary or result.status, t.id)
            if result.status != "done":
                self.stopped.add(t.id)
                await self.emit(
                    "error",
                    code=result.status,
                    message="Task ended without verification",
                )
        except Exception:
            self.stopped.add(t.id)
            await self.emit("error", code="task", message="Task failed")
        self.tasks.done(t.id)
        self.current = None
        await self.publish_tasks()
        await self.label("Listening")

    # ------------------------------------------------------------- live mode
    async def live_start(self, provider=None, act=None):
        from ..live import LiveAgent, ProviderGrounder, Resolver, make_backend

        if self.live is not None:
            return
        cfg = self.cfg
        if provider:
            self.live_provider = provider
        backend = make_backend(provider or cfg.live_provider, cfg, silence_ms=cfg.live_silence_ms)
        if act is not None:
            backend.can_act = bool(act)  # the app's "Computer use" switch
            self.live_act_pref = bool(act)
        grounder = None
        if cfg.grounder:
            try:
                grounder = ProviderGrounder(cfg.grounder, cfg)
            except Exception:
                grounder = None
        ax = self.ax_query if "ax.query" in self.capabilities else None
        decider = get_decider(cfg.decider, cfg)
        resolver = Resolver(ax, grounder, self.ring.newest, self.front_window)
        agent = LiveAgent(self, backend, resolver, decider)
        try:
            await agent.start()
        except Exception:
            await backend.close()
            await self.emit("live.state", on=False, provider=backend.name, error="cannot start the live session")
            raise ValueError("live session failed to start")
        self.live = agent
        self.audio.clear()
        await self.emit("live.state", on=True, provider=backend.name, fps=backend.max_fps, audio_rate=24000, act=agent.can_act)
        await self.label("Listening")

    async def live_stop(self):
        agent, self.live = self.live, None
        if agent is not None:
            await agent.close()
            await self.emit("live.state", on=False, provider=agent.backend.name)

    async def ax_query(self):
        """Actionable elements of the session's target app (only that app when
        one is set; the frontmost app only without a target), in frame px."""
        key = "ax_" + uuid.uuid4().hex
        reply = await self.request(key, "ax.query", 2.0, query_id=key)
        if not reply:
            return None
        self.front_app = str(reply.get("app") or "")
        self.front_windows = [w for w in reply.get("windows") or [] if isinstance(w, list) and len(w) == 4]
        self.front_menus = [w for w in reply.get("menus") or [] if isinstance(w, list) and len(w) == 4]
        return [e for e in reply.get("elements", []) if isinstance(e, dict)]

    def front_window(self):
        """The window in use in frame pixels (x, y, w, h), with its open menus, from the last ax.query."""
        real = [w for w in self.front_windows if w[2] >= 60 and w[3] >= 60]  # front to back
        if not real:
            return None
        box = next((w for w in real[1:] if _inside(real[0], w)), real[0])  # a sheet: show the window it is on
        if part := next((w for w in real if w is not box and _one_window(box, w)), None):
            y0 = min(box[1], part[1])
            box = [box[0], y0, box[2], max(box[1] + box[3], part[1] + part[3]) - y0]
        x0, y0 = min(b[0] for b in [box, *self.front_menus]), min(b[1] for b in [box, *self.front_menus])
        x1, y1 = max(b[0] + b[2] for b in [box, *self.front_menus]), max(b[1] + b[3] for b in [box, *self.front_menus])
        return [x0, y0, x1 - x0, y1 - y0]

    async def text_context(self):
        """What the user is working on in text: app, window title, selection,
        text around the caret, or a terminal's last lines. None when the
        client cannot read it (older client, or no answer in time)."""
        if "text.context" not in self.capabilities:
            return None
        key = "tx_" + uuid.uuid4().hex
        reply = await self.request(key, "ax.query", 1.0, query_id=key, want="text")
        text = (reply or {}).get("text")
        return text if isinstance(text, dict) else None

    async def live_act(self, lines):
        """Live tool `act`: the same path as `act` (safety gate, modes)."""
        if self.job and not self.job.done():
            return ["busy: a delegated task is running (task stop to cancel it)"]
        self.validate_mode(self.mode)
        if self.live is not None and scripted(self.live.backend.name) and not self.scripted_ok(self.mode):
            return ["denied: " + DryRunOnly.MESSAGE]
        await self.fresh()
        self.watch_act = True
        try:
            b = self.brain()
            t0 = self.clock.now()
            out = await b.raw(lines)
            if os.environ.get("LOOKOUT_STUDIO_TRACE") and b.timings:
                x = b.timings[-1]
                print(f"live step {lines[-1][:50]!r}: check {x.extra.get('risk_ms', 0):.0f} ms, all {(self.clock.now() - t0) * 1000:.0f} ms, risk {x.extra.get('risk')} {x.extra.get('risk_backend', '')}", file=sys.stderr, flush=True)
            return out
        finally:
            self.watch_act = False
            await self.label("Listening")

    async def stop(self, notify=True):
        self.stopping = True
        self.audio.clear()
        if self.live is not None:
            self.live.cancel_tools()
        self.fresh_after = self.clock.now()
        for job in (self.transcription, self.job):
            if job and not job.done() and job != asyncio.current_task():
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
        if self.current:
            self.stopped.add(self.current)
            self.tasks.done(self.current)
            self.current = None
        self.stopping = False
        if notify:
            await self.label("Paused")
            await self.publish_tasks()

    async def close(self):
        await self.stop(False)
        await self.live_stop()
        self.tasks.close()
        if self.telemetry:
            self.telemetry.close()

    async def call(self, op, **args):
        if self.local and op == "run_task":
            self.validate_mode(args.get("mode") or self.mode)
        if self.local and op in ("act", "decide") and not await self.ring.wait_first():
            raise ValueError("no screen frame")
        match op:
            case "observe":
                if not await self.ring.wait_first():
                    raise ValueError("no screen frame")
                f = self.ring.newest()
                return dict(
                    jpeg=f.b64(),
                    seq=f.seq,
                    label=self.status,
                    mode=self.mode,
                    tasks=await self.call("tasks"),
                )
            case "tasks":
                return [self.describe(t) for t in self.tasks.list()]
            case "task_status":
                return self.describe(self.tasks.get(args["id"]))
            case "set_mode":
                self.idle()
                self.validate_mode(args["mode"])
                self.mode = args["mode"]
                return dict(mode=self.mode)
            case "stop":
                await self.stop()
                return dict(stopped=True)
            case "run_task":
                return await self.start(**args)
            case "act":
                self.idle()
                self.validate_mode(self.mode)

                async def act():
                    await self.fresh()
                    return await self.brain().raw(args["lines"])

                self.job = asyncio.create_task(act())
                try:
                    return await self.job
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                    raise ValueError("interrupted")
                finally:
                    await self.label("Listening")
            case "live_text":
                # The same path as a question typed in the top bar (for tests and scripts).
                if self.live is None:
                    act = args.get("act", self.live_act_pref)
                    await self.live_start(args.get("provider") or self.live_provider, act=act)
                    if self.live is None:
                        raise ValueError("live is off")
                text = str(args.get("text", ""))[:4000]
                if hasattr(self.live, "heard"):
                    self.live.heard(text)
                await self.live.backend.send_text(text)
                return dict(sent=True, act=self.live.can_act)
            case "decide":
                answers = await get_decider(self.cfg.decider, self.cfg).decide(
                    [Question(**q) for q in args["questions"]],
                    images=self.ring.latest(),
                )
                return [asdict(a) for a in answers]
            case _:
                raise ValueError("unknown operation")
