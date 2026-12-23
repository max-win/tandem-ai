"""Speech to text from any server with OpenAI's /v1/audio/transcriptions.

The same calls as StreamSTT, but the clip goes out whole when the user stops,
so the words come a little later and there are none while they are talking.
"""
from __future__ import annotations

import asyncio
import contextlib

import httpx

from ..audio.stt import pcm_to_wav
from .stream_stt import in_their_language

MAX_S = 120


class HttpSTT:
    def __init__(self, url: str, api_key: str | None, model: str = "", *, timeout_s: float = 20.0,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.url = url.rstrip("/")
        self.model = model or "whisper-1"  # OpenAI's servers need a name; most local ones ignore it
        self.on_partial = None  # never called: the server hears the clip only once it is over
        self._http = httpx.AsyncClient(timeout=timeout_s, transport=transport,
                                       headers={"Authorization": f"Bearer {api_key}"} if api_key else {})
        self._buf: bytearray | None = None
        self._rate = 24000
        self._tasks: set[asyncio.Task] = set()

    async def connect(self) -> None:
        """Opens the connection ahead of speech; what it answers does not matter."""
        await self._http.get(f"{self.url}/models")

    def begin(self, rate: int, preroll: bytes = b"") -> None:
        self._rate, self._buf = rate, bytearray(preroll)

    def feed(self, pcm: bytes) -> None:
        if self._buf is not None and len(self._buf) < MAX_S * self._rate * 2:
            self._buf += pcm

    def cancel(self) -> None:
        self._buf = None

    def end(self) -> asyncio.Future:
        loop = asyncio.get_running_loop()
        if self._buf is None:
            f = loop.create_future()
            f.set_exception(RuntimeError("no utterance"))
            return f
        pcm, self._buf = bytes(self._buf), None
        t = loop.create_task(self.transcribe(pcm, self._rate))
        self._tasks.add(t)
        t.add_done_callback(self._done)
        return t

    def _done(self, t: asyncio.Task) -> None:
        self._tasks.discard(t)
        if not t.cancelled():
            t.exception()  # looked at here: an answer nobody waits for any more is no error

    async def result(self, f: asyncio.Future, pcm: bytes, rate: int) -> str:
        try:
            text = await asyncio.shield(f)
        except httpx.TransportError:  # the connection went stale: once more on a new one
            text = await self.transcribe(pcm, rate)
        return await in_their_language(self, text, pcm, rate)

    async def transcribe(self, pcm: bytes, rate: int, language: str = "") -> str:
        r = await self._http.post(f"{self.url}/audio/transcriptions",
                                  data={"model": self.model, "response_format": "json", **({"language": language} if language else {})},
                                  files={"file": ("audio.wav", pcm_to_wav(pcm, rate), "audio/wav")})
        if r.status_code >= 400:
            raise RuntimeError(f"speech server: HTTP {r.status_code} {r.text[:200]}")
        return str(r.json().get("text") or "").strip()

    async def close(self) -> None:
        for t in list(self._tasks):
            t.cancel()
        with contextlib.suppress(Exception):
            await self._http.aclose()
