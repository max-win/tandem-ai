import asyncio
import json

import httpx
import pytest

from lookout.config import Config, load_config, split_spec
from lookout.decide import get_decider
from lookout.providers import _http, get_provider
from lookout.providers.base import Message, ProviderError
from lookout.types import Frame

FRAME = Frame(b"jpg", 4, 2, 0.0)
MSGS = [Message("system", "sys"), Message("user", "do it")]


def sse(events):
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


@pytest.fixture
def mock(monkeypatch):
    seen = []

    def install(handler):
        def wrapped(request):
            seen.append(request)
            return handler(request)

        c = httpx.AsyncClient(transport=httpx.MockTransport(wrapped))
        monkeypatch.setattr(_http, "client", lambda base_url="": c)
        return seen

    return install


def collect(provider, images=(FRAME,)):
    async def go():
        return [c async for c in provider.stream(MSGS, images=images, max_tokens=50)]

    return asyncio.run(go())


def cfg_with(monkeypatch, **env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return Config()


def test_openai_compatible_stream(mock, monkeypatch):
    seen = mock(lambda r: sse([
        {"choices": [{"delta": {"content": "wait 5"}}]},
        {"choices": [{"delta": {"content": "\n"}}], "usage": {"prompt_tokens": 7, "completion_tokens": 2}},
    ]))
    cfg = cfg_with(monkeypatch, OPENAI_COMPATIBLE_API_KEY="o", LOOKOUT_OPENAI_COMPATIBLE_BASE_URL="http://studio.test/v1")
    p = get_provider("openai-compatible:any/model-id:free", cfg)
    assert p.model == "any/model-id:free"
    assert "".join(collect(p)) == "wait 5\n"
    body = json.loads(seen[0].content)
    assert seen[0].url.host == "studio.test" and seen[0].headers["authorization"] == "Bearer o"
    assert body["messages"][-1]["content"][0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    monkeypatch.delenv("OPENAI_COMPATIBLE_API_KEY")
    local = get_provider("ollama:llava", cfg)
    collect(local, images=())
    assert seen[1].url.host == "localhost" and seen[1].url.port == 11434
    assert "authorization" not in seen[1].headers


def test_http_error_is_sanitized(mock, monkeypatch):
    mock(lambda r: httpx.Response(404, json={"error": {"message": "model gone", "code": 404}, "user_id": "user_secret"}))
    p = get_provider("openai-compatible:x/y", cfg_with(monkeypatch, OPENAI_COMPATIBLE_API_KEY="o"))
    with pytest.raises(ProviderError) as e:
        collect(p)
    assert "model gone" in str(e.value) and "user_secret" not in str(e.value)


def test_registry_and_config(monkeypatch, tmp_path):
    assert split_spec("ollama:a/b:free") == ("ollama", "a/b:free")
    with pytest.raises(ValueError):
        get_provider("nope:x")
    with pytest.raises(ValueError):
        get_provider("ollama")
    assert get_decider("local").name == "local"
    assert get_decider("fake").name == "fake"
    monkeypatch.setenv("MY_KEY", "secret-value-123")
    toml = tmp_path / "c.toml"
    toml.write_text('provider = "ollama:m"\nmax_turns = 9\n[keys]\nd1 = "MY_KEY"\n')
    cfg = load_config(toml)
    assert cfg.provider == "ollama:m" and cfg.max_turns == 9
    assert cfg.api_key("d1") == "secret-value-123" and cfg.api_key_source("d1") == "MY_KEY"
    assert "secret-value-123" not in json.dumps(cfg.public_dict())
    monkeypatch.setenv("LOOKOUT_MAX_TURNS", "4")
    assert load_config(toml).max_turns == 4
