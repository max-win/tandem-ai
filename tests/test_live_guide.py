"""Showing the user a step at a time, and what they asked to be remembered."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from lookout.live import guide as G
from lookout.live import prefs
from lookout.live.agent import LiveAgent
from lookout.live.resolve import Found
from test_live_studio import Studio, backend


def el(title, x=100, y=100, w=80, h=20, role="AXButton", **kw):
    return dict(role=role, title=title, x=x, y=y, w=w, h=h, front=True, **kw)


class Stub:
    """The parts of LiveAgent and the session that Guide uses."""

    def __init__(self, els):
        self.els, self.front_app, self.sent, self.notes = els, "Settings", [], []
        self.s = self
        self.win = [0, 0, 800, 600]
        self.clock = SimpleNamespace(now=lambda: 0.0)
        self.named, self.trace, self.closed, self.guided_note, self.step_t = {}, [], False, False, 0.0
        self.busy_now = False
        self.backend = SimpleNamespace(send_note=self.note, busy=lambda: self.busy_now)
        self.resolver = SimpleNamespace(find=self.nothing)

    async def ax_query(self):
        return [dict(e) for e in self.els]

    def front_window(self):
        return self.win

    async def nothing(self, target, wait_s=0):
        return None

    async def emit(self, kind, **d):
        self.sent.append((kind, d))

    async def note(self, text):
        self.notes.append(text)

    async def settle(self):
        return True


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(G, "POLL_S", 0.01)
    monkeypatch.setattr(G, "TYPED_S", 0.05)
    monkeypatch.setattr(G, "FIELD_IDLE_S", 0.1)


def play(els, script, target="Displays"):
    async def run():
        a = Stub(els)
        g = G.Guide(a)
        a.guide = g
        out = await g.show("turn on Night Shift", target, "Click it.")
        await script(a, g)
        await asyncio.sleep(0.08)
        g._cancel()
        return a, g, out
    return asyncio.run(run())


def test_a_step_is_marked_and_a_click_brings_the_next():
    async def script(a, g):
        assert a.sent == [("live.guide", dict(on=True, step=1, text="Click it.", x=100, y=100, w=80, h=20))]
        await asyncio.sleep(0.05)
        assert not a.notes  # waits
        g.clicked.set()

    a, g, out = play([el("Displays")], script)
    assert out == {"ok": True, "step": 1, "said": "Click it."}
    assert a.sent[-1] == ("live.guide", {"on": False})
    assert len(a.notes) == 1 and "step 1 is done" in a.notes[0] and "turn on Night Shift" in a.notes[0]
    assert a.guided_note


def test_keyboard_users_count_too_the_element_going_or_changing_is_done():
    async def gone(a, g):
        a.els = [el("Night Shift")]

    async def ticked(a, g):
        a.els = [el("Displays", role="AXCheckBox", value="1")]

    assert len(play([el("Displays")], gone)[0].notes) == 1
    assert len(play([el("Displays", role="AXCheckBox", value="0")], ticked)[0].notes) == 1


def test_the_mark_follows_scrolling_and_hides_over_another_app():
    async def script(a, g):
        a.els = [el("Displays", y=60)]
        await asyncio.sleep(0.05)
        assert a.sent[-1][1]["y"] == 60 and a.sent[-1][1]["step"] == 1
        a.front_app, a.els = "Mail", [el("Inbox")]
        await asyncio.sleep(0.05)
        assert a.sent[-1] == ("live.guide", {"on": False}) and not a.notes
        a.front_app, a.els = "Settings", [el("Displays")]
        await asyncio.sleep(0.05)
        assert a.sent[-1][1]["on"] and not a.notes

    play([el("Displays")], script)


def test_a_field_is_done_when_typing_stops_not_on_the_click():
    async def script(a, g):
        g.clicked.set()
        await asyncio.sleep(0.03)
        assert not a.notes
        for v in ("n", "ni", "night"):
            a.els = [el("Search", role="AXTextField", value=v)]
            await asyncio.sleep(0.03)
            assert not a.notes

    a, _, _ = play([el("Search", role="AXTextField", value="")], script, "Search")
    assert "night" in a.notes[0]


def test_something_not_on_the_screen_is_said_so_and_stop_clears():
    async def nothing(a, g):
        pass

    a, g, out = play([el("Displays")], nothing, "Printers")
    assert not out["ok"] and not a.sent and g.step == 0

    async def stop(a, g):
        await g.stop()

    a, g, _ = play([el("Displays")], stop)
    assert a.sent[-1] == ("live.guide", {"on": False}) and not a.notes and not g.on


def test_a_target_found_on_the_picture_hides_too_and_is_followed_once_it_has_a_name():
    async def run():
        a = Stub([el("Cancel")])

        async def seen(target, wait_s=0):
            return Found(500, 400, "Open", "picture", 0.0)
        a.resolver = SimpleNamespace(find=seen)
        g = G.Guide(a)
        await g.show("x", "Open", "Click Open.")
        assert a.sent[-1][1]["x"] == 464
        a.front_app = "Terminal"
        await asyncio.sleep(0.05)
        hidden = a.sent[-1] == ("live.guide", {"on": False})
        a.front_app, a.els = "Settings", [el("Open", x=480, y=390)]
        await asyncio.sleep(0.05)
        g._cancel()
        return hidden, a.sent[-1][1]
    hidden, last = asyncio.run(run())
    assert hidden and last["on"] and last["x"] == 480


def test_full_screen_finds_a_picture_target_again():
    async def run():
        a = Stub([el("Cancel")])
        places = [Found(500, 400, "Open", "picture", 0.0), Found(900, 700, "Open", "picture", 0.0)]

        async def seen(target, wait_s=0):
            return places.pop(0)
        a.resolver = SimpleNamespace(find=seen)
        g = G.Guide(a)
        await g.show("x", "Open", "Click Open.")
        await asyncio.sleep(0.03)
        a.win = [0, 0, 1728, 1117]
        await asyncio.sleep(0.05)
        g._cancel()
        return a.sent[-1][1], places
    last, places = asyncio.run(run())
    assert last["on"] and last["x"] == 864 and not places  # looked once more, not over and over


def test_a_place_is_not_the_thing_in_it():
    from lookout.live.resolve import match_ax
    els = [el("Media Pool", role="AXCheckBox"), el("Thumbnail View", role="AXCheckBox")]
    assert match_ax("the clip thumbnail in the Media Pool", els) is None
    assert match_ax("Media Pool", els)
    row = {"role": "AXRow", "label": "All iCloud", "x": 1, "y": 1, "w": 99, "h": 20}
    assert match_ax("Allow", [row]) is None  # it once clicked this for a permission dialog
    menus = [el("File", role="AXMenuBarItem"), el("File", role="AXStaticText", x=500), el("Edit", role="AXMenuBarItem")]
    for name in ("File menubar", "File menu", "File in the menu bar", "File menu bar"):
        assert match_ax(name, menus)[0]["x"] == 100, name


def test_a_nameless_field_is_the_same_one_while_typing():
    was = el("", role="AXTextField", value="New Project 1")
    assert G._nearest(was, [el("", role="AXTextField", value="Loo")])
    assert not G._nearest(was, [el("", role="AXTextField", value="Loo", x=900)])


def test_a_line_copied_from_the_list_is_the_exact_name():
    from lookout.live.resolve import match_name
    assert G._plain('button "New Project"', {"new project": 1}) == "New Project"
    assert G._plain('field "Search"', {"search field": 1}) == "Search field"
    assert G._plain("the blue icon", {}) == "the blue icon"
    els = [el("New Project 1", role="AXStaticText", x=700), el("New Project", role="AXButton", x=1000)]
    assert match_name(G._plain('button "New Project"', {}), els)["x"] == 1000


def test_a_finished_step_is_refused_once():
    async def run():
        a = Stub([el("Import Media"), el("Edit", x=500)])
        g = G.Guide(a)
        await g.show("x", "Import Media", "Click Import Media.")
        g.clicked.set()
        await asyncio.wait_for(g.task, 5)
        a.guided_note = True
        dragged = await g.show("x", "Import Media", "Drag Import Media onto the Edit.")
        assert dragged["ok"]  # another step with the same thing
        first = await g.show("x", "Import Media", "Click Import Media.")
        second = await g.show("x", "Import Media", "Click Import Media.")
        g._cancel()
        return first, second
    first, second = asyncio.run(run())
    assert not first["ok"] and first["look"] and second["ok"]


def test_an_app_is_looked_up_before_the_first_step():
    a = Stub([])
    g = G.Guide(a)
    a.front_app = "Finder"
    assert g.unread() == ""
    a.front_app = "DaVinci Resolve"
    assert g.unread() == "DaVinci Resolve"
    g.searches.append("davinci resolve 21 add a title")
    assert g.unread() == ""


def test_a_click_that_did_nothing_is_told_from_one_that_did():
    from io import BytesIO
    from PIL import Image, ImageDraw

    def pic(*boxes):
        im = Image.new("RGB", (800, 600), (30, 30, 30))
        for b in boxes:
            ImageDraw.Draw(im).rectangle(b, fill=(200, 200, 200))
        buf = BytesIO()
        im.save(buf, "JPEG", quality=70)
        return SimpleNamespace(jpeg=buf.getvalue(), width=800, height=600)
    win, box = [0, 0, 800, 600], [100, 100, 40, 20]
    assert G.changed_outside(pic(), pic((102, 102, 138, 118)), win, box) < G.SAME  # only the button lit up
    assert G.changed_outside(pic(), pic((400, 300, 460, 320)), win, box) >= G.SAME
    assert G.changed_outside(None, pic(), win, box) is None


def test_a_step_that_did_nothing_is_asked_for_again(monkeypatch):
    changes = iter([0, 500])
    monkeypatch.setattr(G, "LATE_S", -1)
    monkeypatch.setattr(G, "changed_outside", lambda *a: next(changes))

    async def run():
        a = Stub([el("Append"), el("Clip", x=500)])
        g = G.Guide(a)
        for name, say in (("Append", "Click Append."), ("Clip", "Select the clip.")):
            await g.show("x", name, say)
            g.clicked.set()
            await asyncio.wait_for(g.task, 5)
            a.guided_note = True
        third = await g.show("x", "Append", "Click Append.")
        g._cancel()
        return a.notes, third
    notes, third = asyncio.run(run())
    assert "NOTHING ELSE CHANGED" in notes[0] and "was tried" in notes[0] and "Done so far" not in notes[0]
    assert "ask for it again now: Click Append." in notes[1] and third["ok"]


def test_the_look_up_for_a_guide_never_opens_the_browser(monkeypatch):
    from lookout.live import agent as A
    shown = []

    async def web(query, show):
        shown.append(show)
        return {"ok": True}
    monkeypatch.setattr(A.search, "web_search", web)

    async def run():
        a = Stub([el("New Project")])
        a.front_app, a.guide = "DaVinci Resolve", G.Guide(a)
        first = await A.LiveAgent.tool_guide(a, target="New Project", say="Click New Project.")
        await A.LiveAgent.tool_web_search(a, "davinci resolve new project")
        await A.LiveAgent.tool_web_search(a, "weather")
        second = await A.LiveAgent.tool_guide(a, target="New Project", say="Click New Project.")
        a.guide._cancel()
        return first, second
    first, second = asyncio.run(run())
    assert not first["ok"] and second["ok"] and shown == [False, True]


def test_a_call_written_as_text_is_a_call_and_never_shown():
    from lookout.live.studio import clean_reply, written_call
    text = 'guide(\ngoal="Add a title",\ntarget="Create",\nsay="Click \\"Create\\".")'
    call = written_call(text, {"guide"})
    assert json.loads(call["function"]["arguments"])["say"] == 'Click "Create".' and clean_reply(text) == ""
    assert written_call("```python\nguide(stop=True)\n```", {"guide"})
    for no in (text[:-1], "print(x=1)", "guide(open('x'))", "Use guide(goal=...) like so."):
        assert written_call(no, {"guide"}) is None
    assert clean_reply("The sum (a=1) is fine.") == "The sum (a=1) is fine."


def test_a_dialog_that_opens_late_is_still_a_change(monkeypatch):
    changes = iter([0, 8, 900])
    monkeypatch.setattr(G, "changed_outside", lambda *a: next(changes))

    async def run():
        a = Stub([el("New Project")])
        g = G.Guide(a)
        await g.show("x", "New Project", "Click New Project.")
        g.clicked.set()
        await asyncio.wait_for(g.task, 5)
        return a.notes, g.redo
    notes, redo = asyncio.run(run())
    assert "NOTHING" not in notes[0] and redo == ""


def test_a_drop_above_something_means_the_empty_place():
    assert "not on it" in G.beside("timeline above the clip") and "just above it" in G.beside("timeline above the clip")
    assert G.beside("the timeline") == "the timeline"


def test_a_greyed_out_button_is_not_pointed_at():
    async def run():
        a = Stub([{**el("Open"), "off": True}, el("clip.mp4", x=500)])
        g = G.Guide(a)
        first, second = await g.show("x", "Open", "Click Open."), await g.show("x", "clip.mp4", "Click the clip.")
        g._cancel()
        return first, second
    first, second = asyncio.run(run())
    assert not first["ok"] and "greyed out" in first["error"] and second["ok"]


def test_a_missing_drop_place_means_something_comes_first():
    async def run():
        a = Stub([el("Text+")])
        g = G.Guide(a)
        first = await g.show("x", "Text+", "Drag Text+ onto the clip.", drag_to="the clip on the timeline")
        again = await g.show("x", "Text+", "Drag Text+ onto the clip.", drag_to="the clip on the timeline")
        g._cancel()
        return first, again, g.to
    first, again, to = asyncio.run(run())
    assert not first["ok"] and first["look"] and again["ok"] and to is None


def test_a_label_is_no_place_to_drop():
    async def run():
        return await G.Guide(Stub([el("Text"), el("V1")])).show("x", "Text", "Drag Text onto the V1 track header.", drag_to="V1 track header")
    r = asyncio.run(run())
    assert not r["ok"] and "label" in r["error"]


def test_the_drop_place_is_read_from_the_sentence():
    for say, where in {"Drag the clip from the Media Pool down onto the empty timeline.": "the empty timeline",
                       "把影片拖到時間軸。": "時間軸", "Drag Text+ above the clip": "the clip"}.items():
        assert G.DRAG.search(say)[1] == where
    assert not G.DRAG.search("Click Open to import it.")


def test_a_drag_shows_where_it_ends():
    async def run():
        a = Stub([el("Clip"), el("Timeline", x=400, y=500, w=600, h=100)])
        g = G.Guide(a)
        await g.show("x", "Clip", "Drag it down.", drag_to="Timeline")
        g._cancel()
        return a.sent[0][1]
    sent = asyncio.run(run())
    assert (sent["x"], sent["to_x"], sent["to_y"]) == (100, 700, 550)


def test_names_that_occur_twice_mark_the_listed_one():
    async def nothing(a, g):
        pass

    async def run():
        a = Stub([el("Edit", y=100), el("Edit", y=300)])
        a.named = {"edit #2": Found(140, 310, "AXButton 'Edit'", "ax", 0.0)}
        g = G.Guide(a)
        await g.show("x", "Edit #2", "Click it.")
        g._cancel()
        return a
    assert asyncio.run(run()).sent[0][1]["y"] == 300


def test_guide_answers_in_one_model_call():
    call = {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {
        "name": "guide", "arguments": json.dumps({"target": "Displays", "say": "Click Displays."})}}]}
    studio = Studio(replies=[call])

    async def run():
        b = backend(studio)
        await b.connect("sys", [])
        await b.send_text("how do I turn on night shift")
        said = []
        async for e in b.events():
            if e.kind == "tool_call":
                await b.send_tool_result(e.call_id, e.name, {"ok": True, "step": 1, "said": "Click Displays."})
            if e.kind == "transcript_out":
                said.append(e.text)
            if e.kind == "turn_complete":
                break
        turns = list(b._turns)
        await b.close()
        return said, turns

    said, turns = asyncio.run(run())
    assert said == ["Click Displays."] and len(studio.chats) == 1
    assert [m["role"] for m in turns[-1]] == ["user", "assistant", "tool", "assistant"]


# ------------------------------------------------------------- remembering
def test_remember_and_forget():
    assert prefs.load() == [] and prefs.block() == ""
    assert prefs.add("Wants  shorter answers") is None and prefs.add("Uses Chrome for work") is None
    assert prefs.add("wants shorter answers") is None  # once
    assert prefs.load() == ["Wants shorter answers", "Uses Chrome for work"]
    assert "- Uses Chrome for work" in prefs.block()
    assert prefs.forget("e") == []  # not clear which
    assert prefs.forget("chrome") == ["Uses Chrome for work"] and prefs.load() == ["Wants shorter answers"]
    assert oct(prefs.FILE.stat().st_mode)[-3:] == "600"


def test_secrets_are_not_remembered():
    for t in ("my password is hunter2", "card 4242 4242 4242 4242", "我的密碼是 1234", "x" * 300, " "):
        assert prefs.add(t)
    assert prefs.load() == []


def test_only_the_user_can_make_it_remember():
    a = SimpleNamespace(turn=3, note_turn=3, guided_note=False)
    assert not asyncio.run(LiveAgent.tool_remember(a, "Likes x"))["ok"]
    a.note_turn = -1
    assert asyncio.run(LiveAgent.tool_remember(a, "Likes x"))["ok"] and prefs.load() == ["Likes x"]


def test_what_is_remembered_reaches_the_model():
    prefs.add("Wants shorter answers")
    studio = Studio(replies=[{"role": "assistant", "content": "Sure."}])

    async def run():
        b = backend(studio)
        await b.connect("sys", [])
        await b.send_text("hello")
        async for e in b.events():
            if e.kind == "turn_complete":
                break
        await b.close()
    asyncio.run(run())
    assert "Wants shorter answers" in studio.chats[0]["messages"][0]["content"]


def test_a_quiet_look_up_says_so_by_the_cursor(monkeypatch):
    from lookout.live import agent as A
    sent = []

    async def web(query, show):
        await asyncio.sleep(0.05)
        return {"ok": True}
    monkeypatch.setattr(A.search, "web_search", web)

    async def run():
        a = Stub([])
        a.guide = G.Guide(a)

        async def emit(kind, **p):
            sent.append((kind, p))
        a.s.emit = emit
        await A.LiveAgent.tool_web_search(a, "davinci", quiet=True)
    asyncio.run(run())
    assert sent == [("live.hint", {"text": "Taking a look online…", "by_cursor": True})]


def test_going_full_screen_is_not_a_step_done(monkeypatch):
    monkeypatch.setattr(G, "RESIZE_S", 0.3)

    async def run():
        a = Stub([el("Transitions")])
        g = G.Guide(a)
        await g.show("x", "Transitions", "Click Transitions.")
        a.els, a.win = [], [0, 0, 1280, 800]
        await asyncio.sleep(0.1)
        a.els = [el("Transitions", x=300)]
        await asyncio.sleep(0.1)
        notes, marked = list(a.notes), a.sent[-1]
        a.els, a.win = [], [0, 0, 400, 300]  # gone for good
        await asyncio.wait_for(g.task, 5)
        return notes, marked, a.notes
    notes, marked, after = asyncio.run(run())
    assert notes == [] and marked[1]["x"] == 300 and len(after) == 1


def test_point_uses_the_real_place_of_a_described_button():
    from lookout.live.agent import LiveAgent
    a = Stub([el("Titles"), el("Transitions", x=300)])
    a.s = SimpleNamespace(ax_query=a.ax_query, emit=a.emit, ring=SimpleNamespace(newest=lambda: None))
    r = asyncio.run(LiveAgent.tool_point(a, "Transitions button in the top-left toolbar", x=178, y=60))
    assert r["found"] and a.sent[-1][1]["params"]["x"] == 300


@pytest.mark.parametrize("text, stops", [("Stop guiding. Just circle it.", True), ("stop", True), ("OK, never mind.", True), ("算了", True), ("請停止。", True),
                                         ("stop the video", False), ("How do I cancel the export?", False), ("what now?", False)])
def test_the_users_own_stop_takes_the_marks_away(text, stops):
    async def run():
        a = Stub([el("Displays")])
        g = G.Guide(a)
        await g.show("x", "Displays", "Click Displays.")
        await asyncio.sleep(0.03)
        g.heard(text)
        await asyncio.sleep(0.03)
        on = g.on
        await g.stop()
        return on
    assert asyncio.run(run()) is not stops
