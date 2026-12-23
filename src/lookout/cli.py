"""lookout serve | doctor"""
from __future__ import annotations

import argparse
import asyncio
import sys

from . import __version__
from .config import CONFIG_PATHS, Config, load_config


def _config_from_args(args) -> Config:
    overrides = {k: getattr(args, k, None) for k in ("provider", "decider", "stt", "runs_dir")}
    return load_config(getattr(args, "config", None), overrides)


async def _ping(spec: str, cfg: Config) -> str:
    from .providers import get_provider
    from .providers._http import aclose_all
    from .providers.base import Message, ProviderError

    try:
        p = get_provider(spec, cfg)
        text = ""
        async for piece in p.stream([Message("user", "Reply with the single word: ready")], max_tokens=16):
            text += piece
        t = p.timing
        ms = ((t.first_token_at or t.request_start) - t.request_start) * 1000
        return f"ok, first token {ms:.0f} ms" if text.strip() else "no text returned"
    except (ProviderError, ValueError) as exc:
        return f"failed: {exc}"
    except Exception as exc:  # network and parsing problems
        return f"failed: {type(exc).__name__}"
    finally:
        await aclose_all()


def cmd_doctor(args) -> int:
    """Do the models in the settings answer? The app checks its own permissions."""
    print(f"lookout {__version__}, python {sys.version.split()[0]}")
    cfg = _config_from_args(args)
    used = [p for p in CONFIG_PATHS if p.is_file()]
    print(f"  settings         {', '.join(map(str, used)) or 'none yet: copy config.example.toml to ' + str(CONFIG_PATHS[0])}")

    async def check() -> list[str]:
        return [await _ping(cfg.provider, cfg), await _sees(cfg), await _calls_tools(cfg), await _hears(cfg)]
    names = (f"chat             {cfg.chat_model} at {cfg.chat_url}", "sees pictures   ", "calls tools     ", f"speech           {cfg.speech_url}")
    results = asyncio.run(check())
    for name, result in zip(names, results):
        print(f"  {name}: {result}")
    if all(r.startswith("ok") for r in results):
        return 0
    print("  fix: start the server, or correct its address, model or key in the settings. AGENTS.md says what each one needs.")
    return 1


async def _ask(cfg: Config, content, **extra) -> dict:
    """One plain chat call; what the model answered."""
    import httpx

    key = cfg.api_key("openai-compatible")
    async with httpx.AsyncClient(timeout=60, headers={"Authorization": f"Bearer {key}"} if key else {}) as http:
        r = await http.post(f"{cfg.chat_url.rstrip('/')}/chat/completions", json={
            "model": cfg.chat_model, "messages": [{"role": "user", "content": content}], "max_tokens": 200, "temperature": 0,
            **cfg.chat_extra, **extra})
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:120]}")
    return r.json()["choices"][0]["message"]


async def _sees(cfg: Config) -> str:
    import base64
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (320, 200), (220, 20, 20)).save(buf, "JPEG")
    url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    try:
        said = str((await _ask(cfg, [{"type": "text", "text": "What color is this picture? One word."},
                                     {"type": "image_url", "image_url": {"url": url}}])).get("content") or "")
        return "ok" if "red" in said.lower() else f"failed: shown red, it said {said[:60]!r}. It needs a model with vision."
    except Exception as exc:
        return f"failed: {type(exc).__name__} {exc}"[:200]


async def _calls_tools(cfg: Config) -> str:
    tool = {"type": "function", "function": {"name": "open_app", "description": "Open an app.", "parameters": {
        "type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}}}
    try:
        calls = (await _ask(cfg, "Use the open_app tool to open Safari.", tools=[tool])).get("tool_calls")
        return "ok" if calls else "failed: it answered in words. It needs a model and a server with tool calls."
    except Exception as exc:
        return f"failed: {type(exc).__name__} {exc}"[:200]


async def _hears(cfg: Config) -> str:
    from .live.http_stt import HttpSTT
    from .live.stream_stt import StreamSTT

    stt = (StreamSTT(cfg.speech_url, cfg.speech_key()) if cfg.speech_url.startswith("ws")
           else HttpSTT(cfg.speech_url, cfg.speech_key(), cfg.speech_model))
    try:
        await stt.transcribe(bytes(24000 * 2), 24000)  # a second of silence: any answer will do
        return "ok"
    except Exception as exc:
        return f"failed: {type(exc).__name__} {exc}"[:200]
    finally:
        await stt.close()


def cmd_serve(args) -> int:
    from .server import serve

    cfg = _config_from_args(args)
    if getattr(args, "runs_dir", None):
        cfg.log_sessions = True
    print(f"brain listening on ws://{args.host}:{args.port}/v1/session "
          f"(provider={cfg.provider} decider={cfg.decider})", flush=True)
    try:
        asyncio.run(serve(args.host, args.port, cfg))
    except OSError as exc:
        if exc.errno == 48:  # EADDRINUSE on macOS
            print(f"error: port {args.port} is already in use. Another brain may be running "
                  f"(check with: lsof -i :{args.port}), or pass --port.", file=sys.stderr)
            return 2
        raise
    except KeyboardInterrupt:
        pass
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="lookout", description="The brain behind Tandem.app")
    p.add_argument("--version", action="version", version=f"lookout {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    serve = sub.add_parser("serve", help="run the brain the app talks to")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    for key in ("provider", "decider", "stt", "config"):
        serve.add_argument("--" + key)
    serve.add_argument("--runs-dir", help="write a JSONL timing log per app session here (local only)")
    serve.set_defaults(func=cmd_serve)
    doctor = sub.add_parser("doctor", help="check that the models in the settings answer")
    doctor.add_argument("--config")
    doctor.set_defaults(func=cmd_doctor)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
