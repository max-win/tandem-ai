"""Typed configuration from TOML + environment + CLI overrides.

Lookup order (later wins): defaults, ~/.config/lookout/config.toml,
./lookout.toml, environment (LOOKOUT_*), CLI flags. Everything that depends on
whose Mac this is belongs in that file (config.example.toml lists it), never in
the code.

API keys are never stored in config: it names the file or the environment
variable that holds each key.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

# vendor -> env var names tried in order
DEFAULT_KEY_ENVS: dict[str, list[str]] = {
    "openai": ["OPENAI_API_KEY"],
    "openai-compatible": ["OPENAI_COMPATIBLE_API_KEY"],
    # Bearer key of a Liquid d1 /v1/decisions server (optional).
    "d1": ["LOOKOUT_D1_KEY"],
}

DEFAULT_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "ollama": "http://localhost:11434/v1",
    "lmstudio": "http://localhost:1234/v1",
    "vllm": "http://localhost:8000/v1",
    "openai-compatible": "http://localhost:8000/v1",
    "d1": "http://localhost:8086",
}

CONFIG_PATHS = [
    Path.home() / ".config" / "lookout" / "config.toml",
    Path("lookout.toml"),
]


@dataclass
class Config:
    # The models. Any server with /v1/chat/completions, images and tool calls.
    chat_url: str = "http://localhost:1234/v1"
    chat_model: str = "qwen4-35b-a3b"
    chat_key_file: str = ""  # a file with the server's key; empty = none
    # Added to every chat request. This turns Qwen's thinking off; other models may need something else, or {}.
    chat_extra: dict[str, Any] = field(default_factory=lambda: {"chat_template_kwargs": {"enable_thinking": False}})
    # http(s)://.../v1: any server with /v1/audio/transcriptions. ws://...: server/stt, which hears you while you talk.
    speech_url: str = "http://localhost:8080/v1"
    speech_model: str = ""
    speech_key_file: str = ""  # empty = the chat key

    # you
    languages: list[str] = field(default_factory=list)  # e.g. ["English", "German"]; empty = any
    machines: dict[str, str] = field(default_factory=dict)  # name -> ssh host, for read-only commands there
    notes_command: list[str] = field(default_factory=list)  # searches your notes; the question is added at the end
    search_url: str = ""  # a SearXNG /search address; empty = only open the results page
    search_ssh: str = ""  # reach it through this ssh host

    provider: str = "chat"  # "chat" here and below = the chat model above
    decider: str = "chat"
    dry_run: bool = True

    # capture
    max_edge: int = 1280
    fps: float = 4.0
    jpeg_quality: int = 70
    change_threshold: float = 1.5  # mean abs diff (0..255) on a small gray thumbnail
    heartbeat_s: float = 2.0  # keep a frame at least this often even if unchanged
    ring_size: int = 8
    display: int = 0  # 0 = display under the cursor, else CGDirectDisplayID index (1-based)
    exclude_bundle_ids: list[str] = field(default_factory=list)

    # brain
    max_turns: int = 40
    max_seconds: float = 120.0
    max_tokens: int = 600
    frames_per_turn: int = 1
    app_response_timeout_s: float = 1.5
    coordinate_space: str = "auto"  # how the planner writes X Y: auto (per provider) | pixels | norm1000

    # safety
    risk_threshold: float = 0.6  # normalized 0..1; at or above needs confirmation
    risk_timeout_s: float = 2.5
    risk_check: str = "mutating"  # "mutating" | "off"

    # voice
    stt: str = "speech"

    # live mode (README: Live mode)
    live_provider: str = "studio"
    # Finds a described element on the picture when the accessibility list has no match; "" = off
    grounder: str = "chat"
    live_silence_ms: int = 300  # end-of-speech silence before the live model answers

    # storage
    runs_dir: str = "runs"
    log_sessions: bool = False  # serve: write one JSONL timing log per app session to runs_dir
    data_dir: str = str(Path.home() / ".lookout")

    key_envs: dict[str, list[str]] = field(default_factory=lambda: {k: list(v) for k, v in DEFAULT_KEY_ENVS.items()})
    base_urls: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_BASE_URLS))

    # ---- secrets (never stored, read from env at call time) ----
    def api_key(self, vendor: str) -> str | None:
        for name in self.key_envs.get(vendor, []):
            value = os.environ.get(name)
            if value:
                return value
        if vendor in ("openai-compatible", "d1"):
            return read_key(self.chat_key_file)
        return self.speech_key() if vendor == "openai" else None

    def speech_key(self) -> str | None:
        return read_key(self.speech_key_file or self.chat_key_file)

    def speaks_only(self, *names: str) -> bool:
        return bool(self.languages) and {x.lower() for x in self.languages} <= {n.lower() for n in names}

    def speaks(self, name: str) -> bool:
        return name.lower() in {x.lower() for x in self.languages}

    def fill_in(self) -> "Config":
        """Put the chat and speech servers where the parts that name a provider look for them."""
        chat = f"openai-compatible:{self.chat_model}"
        self.provider = chat if self.provider in ("chat", "studio", "studio:") else self.provider
        self.grounder = chat if self.grounder == "chat" else self.grounder
        self.decider = f"structured:{chat}" if self.decider == "chat" else self.decider
        self.base_urls["openai-compatible"] = self.chat_url
        if self.stt == "speech":
            self.stt = f"openai:{self.speech_model or 'whisper-1'}"
            if self.speech_url.startswith("http"):
                self.base_urls["openai"] = self.speech_url
        return self

    def api_key_source(self, vendor: str) -> str | None:
        """Name of the env var that supplies the key (never the value)."""
        for name in self.key_envs.get(vendor, []):
            if os.environ.get(name):
                return name
        return None

    def base_url(self, vendor: str) -> str:
        env = os.environ.get(f"LOOKOUT_{vendor.upper().replace('-', '_')}_BASE_URL")
        return (env or self.base_urls.get(vendor) or "").rstrip("/")

    def set_key_env(self, vendor: str, env_name: str) -> None:
        envs = self.key_envs.setdefault(vendor, [])
        if env_name in envs:
            envs.remove(env_name)
        envs.insert(0, env_name)

    def public_dict(self) -> dict[str, Any]:
        """Config for logs. Contains env var names only, never values."""
        return {f.name: getattr(self, f.name) for f in fields(self)}


def read_key(path: str) -> str | None:
    try:
        return Path(path).expanduser().read_text().strip() or None if path else None
    except OSError:
        return None


_current: Config | None = None


def current() -> Config:
    """The settings of this brain, for the parts that are not handed them."""
    global _current
    if _current is None:
        _current = load_config()
    return _current


def _apply(cfg: Config, data: dict[str, Any]) -> None:
    names = {f.name for f in fields(cfg)}
    for key, value in data.items():
        key = key.replace("-", "_")
        if key == "keys" and isinstance(value, dict):
            for vendor, env_name in value.items():
                cfg.set_key_env(vendor, str(env_name))
        elif key == "base_urls" and isinstance(value, dict):
            cfg.base_urls.update({k: str(v) for k, v in value.items()})
        elif key in names:
            setattr(cfg, key, value)


def _coerce(current: Any, raw: str) -> Any:
    if isinstance(current, bool):
        return raw.lower() in {"1", "true", "yes", "on"}
    if isinstance(current, int):
        return int(raw)
    if isinstance(current, float):
        return float(raw)
    if isinstance(current, list):
        return [p for p in raw.split(",") if p]
    return raw


def load_config(path: str | Path | None = None, overrides: dict[str, Any] | None = None) -> Config:
    cfg = Config()
    paths = [Path(path)] if path else CONFIG_PATHS
    for p in paths:
        if p.is_file():
            with p.open("rb") as fh:
                _apply(cfg, tomllib.load(fh))
    for f in fields(cfg):
        raw = os.environ.get(f"LOOKOUT_{f.name.upper()}")
        if raw is not None and not isinstance(getattr(cfg, f.name), dict):
            setattr(cfg, f.name, _coerce(getattr(cfg, f.name), raw))
    if overrides:
        _apply(cfg, {k: v for k, v in overrides.items() if v is not None})
    global _current
    _current = cfg.fill_in()
    return cfg


def split_spec(spec: str) -> tuple[str, str]:
    """"openai-compatible:qwen4-35b-a3b" -> ("openai-compatible", "qwen4-35b-a3b")."""
    vendor, sep, rest = spec.partition(":")
    if not sep:
        return vendor.strip().lower(), ""
    return vendor.strip().lower(), rest.strip()
