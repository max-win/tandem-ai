"""Streaming speech to text: Cohere Transcribe 2.0 behind a WebSocket (server/stt).

Audio goes to the server while the user speaks, so only the last chunk and
about 20-35 ms of model time are left when they stop (measured end of speech
to text: 27-88 ms over the tailnet, against 100-190 ms for posting the whole
clip). The service keeps the model loaded and the GPU warm by itself.

One WebSocket stays open; each utterance is
  {"type":"start","rate":24000,"language":"auto"}, PCM16 binary frames,
  {"type":"end"}  ->  {"type":"final","text":...}
Finals come back in the order the utterances ended. If the stream breaks, the
utterance is sent again whole on a new connection, so a dropped link costs
time, never the words.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import os
import sys

import websockets

from ..config import current

CHUNK_BYTES = 9600  # 200 ms at 24 kHz: a whole clip resent after a drop goes in pieces


OTHER_SCRIPT = re.compile(r"[\u3040-\u30ff\uac00-\ud7af\u1100-\u11ff\u0e00-\u0e7f\u0400-\u04ff\u0600-\u06ff]")


async def in_their_language(stt, text: str, pcm: bytes, rate: int) -> str:
    """Someone who speaks only English and Chinese did not say that Korean word: a short clip was misjudged."""
    if OTHER_SCRIPT.search(text) and current().speaks("Chinese") and current().speaks_only("English", "Chinese"):
        with contextlib.suppress(Exception):
            again = await stt.transcribe(pcm, rate, "zh")
            trace(f"stt: {text[:40]!r} heard again as Chinese: {again[:40]!r}")
            return again
    return text


class StreamSTT:
    def __init__(self, url: str, api_key: str | None, *, client: str = "lookout", language: str = "auto",
                 timeout_s: float = 10.0):
        self.url = url
        self.headers = {"X-Client": client, **({"Authorization": f"Bearer {api_key}"} if api_key else {})}
        self.language = language
        self.timeout_s = timeout_s
        self._ws = None
        self._reader: asyncio.Task | None = None
        self._out: asyncio.Queue = asyncio.Queue()  # frames to send, in order
        self._sender: asyncio.Task | None = None
        self._finals: list[asyncio.Future] = []  # one per sent "end", oldest first
        self.on_partial = None  # async (text): the words so far, about twice a second
        self._open = False  # an utterance has started and not ended
        self._broken = False  # the current utterance lost frames
        self._lock = asyncio.Lock()

    # ----------------------------------------------------------- connection
    async def connect(self) -> None:
        """Opens the socket ahead of speech, so the handshake is not on the critical path."""
        async with self._lock:
            if self._ws is not None and self._reader is not None and not self._reader.done():
                return
            self._ws = await websockets.connect(self.url, additional_headers=self.headers, max_size=None,
                                                open_timeout=5, ping_interval=15, ping_timeout=10)
            self._reader = asyncio.get_running_loop().create_task(self._read(self._ws))

    async def _read(self, ws) -> None:
        try:
            async for raw in ws:
                if isinstance(raw, bytes):
                    continue
                msg = json.loads(raw)
                kind = msg.get("type")
                if kind == "partial" and self._open and self.on_partial is not None:
                    await self.on_partial(str(msg.get("text") or "").strip())
                if kind in ("final", "error") and self._finals:
                    f = self._finals.pop(0)
                    if not f.done():
                        if kind == "final":
                            f.set_result(str(msg.get("text") or "").strip())
                        else:
                            f.set_exception(RuntimeError(msg.get("message") or "stt error"))
        except Exception as exc:
            trace(f"stt stream closed: {type(exc).__name__}: {exc}")
        finally:
            for f in self._finals:
                if not f.done():
                    f.set_exception(ConnectionError("stt stream closed"))
            self._finals.clear()
            if self._ws is ws:
                self._ws = None

    async def _send_loop(self) -> None:
        while True:
            payload, fut, start = await self._out.get()
            if start:
                self._broken = False
            if self._broken:  # this utterance lost frames: its end resends the clip whole
                self._fail(fut)
                continue
            try:
                if self._ws is None:
                    if not start:
                        raise ConnectionError("stt stream dropped mid-utterance")
                    await self.connect()
                await self._ws.send(payload)
            except Exception as exc:
                trace(f"stt send failed: {type(exc).__name__}: {exc}")
                self._broken = True
                self._ws = None
                self._fail(fut)

    def _fail(self, fut: asyncio.Future | None) -> None:
        if fut is None:
            return
        if fut in self._finals:
            self._finals.remove(fut)
        if not fut.done():
            fut.set_exception(ConnectionError("stt stream broken"))

    def _push(self, payload, fut: asyncio.Future | None = None, start: bool = False) -> None:
        if self._sender is None or self._sender.done():
            self._sender = asyncio.get_running_loop().create_task(self._send_loop())
        self._out.put_nowait((payload, fut, start))

    # ------------------------------------------------------------ utterances
    def begin(self, rate: int, preroll: bytes = b"") -> None:
        if self._open:
            self._push(json.dumps({"type": "cancel"}))
        self._open = True
        self._push(json.dumps({"type": "start", "rate": rate, "language": self.language,
                               "partials": self.on_partial is not None}), start=True)
        for i in range(0, len(preroll), CHUNK_BYTES):
            self._push(bytes(preroll[i:i + CHUNK_BYTES]))

    def feed(self, pcm: bytes) -> None:
        if self._open and pcm:
            self._push(bytes(pcm))

    def cancel(self) -> None:
        if self._open:
            self._open = False
            self._push(json.dumps({"type": "cancel"}))

    def end(self) -> asyncio.Future:
        """Ends the utterance; the future gets its text."""
        f = asyncio.get_running_loop().create_future()
        if not self._open:
            f.set_exception(RuntimeError("no utterance"))
            return f
        self._open = False
        self._finals.append(f)
        self._push(json.dumps({"type": "end"}), f)
        return f

    async def result(self, f: asyncio.Future, pcm: bytes, rate: int) -> str:
        """The streamed text, or, if the stream failed, the clip sent again whole."""
        try:
            text = await asyncio.wait_for(asyncio.shield(f), self.timeout_s)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            trace(f"stt stream failed ({type(exc).__name__}: {exc}); resending the clip")
            text = await self.transcribe(pcm, rate)
        return await in_their_language(self, text, pcm, rate)

    async def transcribe(self, pcm: bytes, rate: int, language: str = "") -> str:
        """A whole clip on its own connection."""
        async with websockets.connect(self.url, additional_headers=self.headers, max_size=None,
                                      open_timeout=5) as ws:
            await ws.send(json.dumps({"type": "start", "rate": rate, "language": language or self.language}))
            for i in range(0, len(pcm), CHUNK_BYTES):
                await ws.send(pcm[i:i + CHUNK_BYTES])
            await ws.send(json.dumps({"type": "end"}))
            async with asyncio.timeout(self.timeout_s):
                async for raw in ws:
                    msg = json.loads(raw)
                    if msg.get("type") == "final":
                        return str(msg.get("text") or "").strip()
                    if msg.get("type") == "error":
                        raise RuntimeError(msg.get("message") or "stt error")
        raise ConnectionError("stt closed without a result")

    async def close(self) -> None:
        for t in (self._sender, self._reader):
            if t is not None:
                t.cancel()
                with contextlib.suppress(BaseException):
                    await t
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
            self._ws = None


def trace(msg: str) -> None:
    if os.environ.get("LOOKOUT_STUDIO_TRACE"):
        print(f"studio live: {msg}", file=sys.stderr, flush=True)
