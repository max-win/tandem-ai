import asyncio
import json
import tomllib
from pathlib import Path

import httpx

from lookout import config
from lookout.config import Config, load_config
from lookout.live import prompts, wake
from lookout.live.http_stt import HttpSTT
from lookout.live.memory import misheard
from lookout.live.stream_stt import StreamSTT
from lookout.live.studio import create

EXAMPLE = Path(__file__).parents[1] / "config.example.toml"


def test_the_example_settings_are_the_defaults_and_every_name_in_them_exists():
    raw = tomllib.loads(EXAMPLE.read_text())
    offered = [ln[2:].split(" = ")[0] for ln in EXAMPLE.read_text().splitlines() if ln.startswith("# ") and " = " in ln and ln[2].islower()]
    known = set(Config.__dataclass_fields__)
    assert all(getattr(Config(), k) == v for k, v in raw.items())
    assert {n for n in offered if n.isidentifier()} - {"studio"} <= known


def test_one_address_reaches_every_part(tmp_path):
    (tmp_path / "key").write_text("secret\n")
    f = tmp_path / "c.toml"
    f.write_text(f'chat_url = "http://box:1/v1"\nchat_model = "m"\nchat_key_file = "{tmp_path}/key"\nspeech_url = "http://box:2/v1"\n')
    cfg = load_config(f)
    assert cfg.provider == cfg.grounder == "openai-compatible:m" and cfg.decider == "structured:openai-compatible:m"
    assert cfg.base_url("openai-compatible") == "http://box:1/v1" and cfg.base_url("openai") == "http://box:2/v1"
    assert cfg.api_key("openai-compatible") == cfg.api_key("openai") == "secret" and "secret" not in json.dumps(cfg.public_dict())
    assert config.current() is cfg
    b = create("", cfg)
    assert b.model == "m" and isinstance(b.stt, HttpSTT) and b._http.headers["authorization"] == "Bearer secret"
    cfg.speech_url, cfg.chat_key_file = "ws://box:3", ""
    b = create("", cfg)
    assert isinstance(b.stt, StreamSTT) and "authorization" not in b._http.headers  # a server without a key is fine


def test_the_model_hears_only_of_what_there_is():
    prompt, tools = prompts.told(Config(), act=True)
    names = {t.name: t for t in tools}
    assert "search_notes" not in prompt and "search_notes" not in names and "act" in names
    assert "machine" not in names["shell"].parameters["properties"] and "speaks only" not in prompt
    prompt, tools = prompts.told(Config(languages=["German"], machines={"nas": "nas.local"}, notes_command=["x"]), act=False)
    names = {t.name: t for t in tools}
    assert "speaks only German;" in prompt and "search_notes" in prompt and "search_notes" in names and "act" not in names
    assert "nas" in names["shell"].parameters["properties"]["machine"]["description"]


def test_other_languages_are_not_misheard_unless_you_say_so(monkeypatch):
    monkeypatch.setattr(config, "_current", Config())
    assert not misheard("Спасибо за просмотр") and misheard("...")


def test_the_wake_word_can_be_changed(monkeypatch):
    wake.WAKE_WORD.write_text("Hey Nova\n")
    assert wake.strip("Hey, Nova, open Safari") == "open Safari" and wake.strip("open Safari, hey nova.") == "open Safari"
    assert wake.strip("computer, open Safari") is None and wake.ack("Hey Nova.") == "Yes?" and "Hey Nova" in wake.hint()
    assert wake.strip("系統，打開 Safari") == "打開 Safari"
    monkeypatch.setattr(config, "_current", Config(languages=["English"]))
    assert wake.strip("系統，打開 Safari") is None and wake.strip("She don't.") is None  # sound-alikes are for Chinese speakers only
    wake.WAKE_WORD.write_text("  \n")
    assert wake.word() == "Computer"


def test_speech_from_an_openai_compatible_server():
    seen = []

    def server(request):
        seen.append(request)
        return httpx.Response(200, json={"text": " open Safari "})

    async def go():
        s = HttpSTT("http://box/v1/", "k", transport=httpx.MockTransport(server))
        s.begin(24000, b"\1\0" * 100)
        s.feed(b"\2\0" * 100)
        assert await s.result(s.end(), b"", 24000) == "open Safari"
        s.begin(24000)
        s.cancel()
        try:
            await s.end()
        except RuntimeError:
            pass
        await s.close()
    asyncio.run(go())
    assert len(seen) == 1 and str(seen[0].url) == "http://box/v1/audio/transcriptions" and seen[0].headers["authorization"] == "Bearer k"
    assert b"RIFF" in seen[0].content and b"\1\0\1\0\2\0"[:2] in seen[0].content
