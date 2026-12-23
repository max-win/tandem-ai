"""Live mode: offline tests (fake backend, local session, no network)."""
import array
import asyncio
import json
import math
from io import BytesIO

from PIL import Image

from lookout.config import Config
from lookout.live import make_backend, match_ax
from lookout.live.agent import voiced
from lookout.live.base import resample_pcm16
from lookout.live.fake import FakeLiveBackend
from lookout.server.session import Session
from lookout.types import Frame

FIXTURE = [
    dict(role="AXStaticText", value="Fixture", x=907, y=526, w=54, h=20),
    dict(role="AXTextField", placeholder="Search", id="search-field", x=907, y=558, w=259, h=20),
    dict(role="AXButton", label="Search", id="search-button", x=1172, y=558, w=57, h=20),
    dict(role="AXStaticText", id="result-label", value="Results for Jev", x=907, y=590, w=120, h=15),
    dict(role="AXButton", title="Jev result 1", id="result-1", x=907, y=612, w=90, h=16),
    dict(role="AXButton", title="Jev result 2", id="result-2", x=907, y=632, w=90, h=16),
    dict(role="AXButton", title="Jev result 3", id="result-3", x=907, y=652, w=90, h=16),
]


def tone(seconds, amp=0.3, rate=24000):
    a = array.array("h", (int(amp * 32767 * math.sin(2 * math.pi * 220 * i / rate)) for i in range(int(seconds * rate))))
    return a.tobytes()


def silence(seconds, rate=24000):
    return b"\0" * (int(seconds * rate) * 2)


def jpeg(w=1280, h=831):
    b = BytesIO()
    Image.new("RGB", (w, h), "black").save(b, "JPEG")
    return b.getvalue()


def test_match_ax_targets_and_ordinals():
    get = lambda t: (match_ax(t, FIXTURE) or ({},))[0].get("id")  # noqa: E731
    assert get("search field") == "search-field"
    assert get("the Search button") == "search-button"
    assert get("second result") == "result-2"
    assert get("the second result in the list") == "result-2"
    assert get("last result") == "result-3"
    assert get("send button") is None


def test_exact_names_beat_role_words():
    """"Menu Bar" once clicked Go Back (a menu button) and "Screen Time" Date & Time."""
    side = [dict(role="AXMenuButton", title="Go Back", x=0, y=0, w=9, h=9), dict(role="AXButton", title="Date & Time", x=0, y=20, w=9, h=9),
            dict(role="AXButton", title="Menu Bar", x=0, y=40, w=9, h=9), dict(role="AXButton", title="Screen Time", x=0, y=60, w=9, h=9),
            dict(role="AXRow", value="Downloads", x=0, y=80, w=9, h=9)]
    for name, y in [("Menu Bar button", 40), ("Menu Bar in the sidebar", 40), ("the Screen Time page", 60), ("Downloads in the Finder sidebar", 80)]:
        assert match_ax(name, side)[0]["y"] == y, name


def test_numbered_items_follow_what_moved_and_settle_sees_nothing_changed():
    async def run():
        s, _ = local_session()
        s.live_provider = None
        await s.live_start(act=True)
        a = s.live
        s.front_app, s.front_windows = "FixtureApp", [[900, 500, 400, 300]]
        text = await a.items()
        moved = [dict(e, y=e["y"] + 50) for e in FIXTURE]

        async def later():
            return moved

        s.ax_query = later
        a.step_t = s.clock.now()  # something was clicked since the list was made
        line, err = await a._resolve_line('click @"Jev result 2"')
        s.ax_query = a.resolver.ax_query = lambda: asyncio.sleep(0, [])
        a.resolver.grounder = None
        gone = await a._resolve_line('click @"Jev result 2"')
        a.step_t = s.clock.now()
        still = await a.settle()
        await s.live_stop()
        return text, line, err, gone, still

    text, line, err, gone, still = asyncio.run(run())
    assert 'field "Search field"' in text and 'button "Search button"' in text and "FixtureApp" in text
    assert err is None and line == "click 952 690"
    assert gone[0] is None and "could not find" in gone[1]
    assert still is False


def test_voiced_and_resample():
    assert voiced(tone(0.04)) and not voiced(silence(0.04))
    out = resample_pcm16(tone(0.1), 24000, 16000)
    assert abs(len(out) // 2 - 1600) <= 1


def local_session():
    cfg = Config(provider="fake:scripted", decider="local", grounder="", live_provider="fake:fixture")
    s = Session(cfg)
    s.capabilities = {"ax.query"}
    s.ring.push(Frame(jpeg(), 1280, 831, s.clock.now()))
    seen = []

    async def ax_query():
        seen.append(1)
        return FIXTURE

    s.ax_query = ax_query
    return s, seen


def test_live_agent_end_to_end_with_fake_backend():
    async def run():
        s, seen = local_session()
        await s.live_start()
        assert isinstance(s.live.backend, FakeLiveBackend)
        # utterance 1, pause, utterance 2, pause: sent like a client mic
        for chunk in (tone(0.6), silence(0.5), tone(0.6), silence(0.5)):
            for i in range(0, len(chunk), 1920):
                s.media(bytes([2]) + b"\0" * 12 + chunk[i : i + 1920])
            await asyncio.sleep(0.05)
        for _ in range(100):
            if len(s.live.backend.results) >= 3:
                break
            await asyncio.sleep(0.05)
        results = s.live.backend.results
        trace = s.live.trace
        await s.live_stop()
        return results, trace, seen

    results, trace, seen = asyncio.run(run())
    acts = [r for n, r in results if n == "act"]
    assert len(acts) == 2 and all(a["ok"] for a in acts), results
    assert acts[0]["done"][0].startswith('click @"search field"')  # search field center
    assert acts[1]["done"][0].startswith('click @"second result"')  # second result center
    assert seen and any(t.get("vad") == "end" for t in trace)


def test_act_rejects_raw_coordinates_and_unknown_refs():
    async def run():
        s, _ = local_session()
        await s.live_start()
        a = s.live
        raw = await a.tool_act(["click 100 100"])
        ref = await a.tool_act(["click @t9"])
        found = await a.tool_find("Search button")
        by_ref = await a.tool_act([f"click @{found['ref']}"])
        near = await a.tool_act(["click 1200 567"])  # within 16 px of a find result
        await s.live_stop()
        return raw, ref, found, by_ref, near

    raw, ref, found, by_ref, near = asyncio.run(run())
    assert not raw["ok"] and "raw coordinates" in raw["error"]
    assert not ref["ok"] and "not on the screen" in ref["error"]
    assert found["found"] and found["via"] == "ax"
    assert by_ref["ok"] and near["ok"]


def test_frame_pacing_fast_when_speaking_slow_when_idle():
    async def run():
        s, _ = local_session()
        await s.live_start()
        a = s.live
        idle = a.frame_gap()
        a.last_voice_t = s.clock.now()
        talking = a.frame_gap()
        await s.live_stop()
        return idle, talking

    idle, talking = asyncio.run(run())
    assert idle == 3.0 and talking == 1.0


def test_live_protocol_events_route_audio_and_stop():
    class WS:
        def __init__(self):
            self.sent = []

        async def send(self, m):
            self.sent.append(m)

    async def run():
        s, _ = local_session()
        s.ws, s.local = WS(), False
        await s.receive(json.dumps({"type": "live.start", "data": {}}))
        s.media(bytes([2]) + b"\0" * 12 + tone(0.04))
        await asyncio.sleep(0.05)
        heard = s.live.metrics.audio_s
        await s.receive(json.dumps({"type": "computer.input.nack", "data": {"scope": "escape", "cmd_ids": [], "released": []}}))
        types = [json.loads(m)["type"] for m in s.ws.sent if isinstance(m, str)]
        return heard, s.live, types, len(s.audio)

    heard, live, types, buffered = asyncio.run(run())
    assert heard > 0 and buffered == 0  # live audio is not buffered
    assert live is None  # Esc twice ends the live session
    assert types.count("live.state") == 2


def test_scripted_models_need_dry_run_or_a_declared_target_app():
    async def run():
        s, _ = local_session()
        s.local = False
        s.modes = {"dry-run", "background", "drive"}
        s.mode = "background"
        out = {"dry": s.scripted_ok("dry-run"), "bg_no_target": s.scripted_ok("background")}
        await s.live_start()
        out["live_act_no_target"] = await s.live_act(["press enter"])
        s.target_app = "FixtureApp"
        out["bg_target"] = s.scripted_ok("background")
        s.consent = True
        out["drive_target"] = s.scripted_ok("drive")
        await s.live_stop()
        return out

    out = asyncio.run(run())
    assert out["dry"] and not out["bg_no_target"] and out["bg_target"] and not out["drive_target"]
    assert out["live_act_no_target"][0].startswith("denied")


def test_grounder_follows_the_provider_coordinate_space():
    from lookout.live.resolve import ProviderGrounder

    class Stub:
        def __init__(self, space, reply):
            self.coordinate_space, self.reply, self.prompt = space, reply, ""

        async def stream(self, msgs, images=None, max_tokens=0):
            self.prompt = msgs[-1].content
            yield self.reply

    def grounder(provider):
        g = ProviderGrounder.__new__(ProviderGrounder)
        g.provider, g.calls, g.input_tokens, g.output_tokens = provider, 0, 0, 0
        return g

    frame = Frame(jpeg(1000, 800), 1000, 800, 0.0)
    grid = Stub("norm1000", "click 500 500")
    assert asyncio.run(grounder(grid).locate("Search", frame)) == (500, 400)
    assert "0-1000 grid" in grid.prompt
    assert asyncio.run(grounder(Stub("norm1000", "click [500, 250]")).locate("Search", frame)) == (500, 200)
    assert asyncio.run(grounder(Stub("norm1000", "none")).locate("Search", frame)) is None
    px = Stub("pixels", "click 500 500")
    assert asyncio.run(grounder(px).locate("Search", frame)) == (500, 500)
    assert "1000x800" in px.prompt


def test_make_backend_specs():
    cfg = Config()
    assert make_backend("fake:fixture", cfg).name == "fake:fixture"
    try:
        make_backend("nope:x", cfg)
    except ValueError as exc:
        assert "unknown live provider" in str(exc)
    else:
        raise AssertionError


def test_watch_text_and_app_commands_are_marked_to_run_in_dry_run():
    from lookout.commands import parse_line
    from lookout.server.dispatch import WireGate, WireSink

    async def run():
        s, _ = local_session()
        s.local, s.mode, s.cmd_id = False, "dry-run", "c_1"
        sent = []

        async def request(key, kind, timeout, **data):
            sent.append(data["cmds"][0])
            return {"ok": True}

        async def label(_text):
            pass

        s.request, s.label = request, label
        frame = s.ring.newest()
        sink = WireSink(s)
        gate = WireGate(s, None)
        lines = ['insert "hi"', 'replace "a" "b"', 'open "Calculator"', 'quit "Calculator"', "press enter"]
        cmds = [parse_line(line, width=frame.width, height=frame.height) for line in lines]
        out = {"live_idle": gate.live}
        await sink.execute(cmds[0], frame)  # not from a watch tool: simulated
        s.watch_act = True
        out["live_watch"] = gate.live
        for c in cmds:
            await sink.execute(c, frame)
        return sent, out

    sent, out = asyncio.run(run())
    assert "watch" not in sent[0]
    assert [c.get("watch") for c in sent[1:]] == [True, True, True, True, None]  # a key press stays simulated
    assert out == {"live_idle": False, "live_watch": True}  # risky watch actions are confirmed
