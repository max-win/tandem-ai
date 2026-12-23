"""StreamSTT against a local fake of the lookout-stt WebSocket protocol."""
import asyncio
import json

import websockets

from lookout.live.stream_stt import StreamSTT


async def fake_service(drop_after_chunks=None):
    """Answers each utterance with the number of audio bytes it got; can drop
    the first connection mid-utterance."""
    state = {"conns": 0}

    async def handler(ws):
        state["conns"] += 1
        first = state["conns"] == 1
        assert ws.request.headers["Authorization"] == "Bearer k"
        got, chunks = 0, 0
        async for msg in ws:
            if isinstance(msg, bytes):
                got += len(msg)
                chunks += 1
                if first and drop_after_chunks is not None and chunks >= drop_after_chunks:
                    await ws.close()
                    return
                continue
            m = json.loads(msg)
            if m["type"] == "start":
                got = 0
                assert m["rate"] == 24000
            elif m["type"] == "end":
                await ws.send(json.dumps({"type": "final", "text": f"{got} bytes"}))

    server = await websockets.serve(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, f"ws://127.0.0.1:{port}", state


def test_streams_utterances_on_one_connection():
    async def run():
        server, url, state = await fake_service()
        stt = StreamSTT(url, "k")
        await stt.connect()
        texts = []
        for n in (3, 5):
            stt.begin(24000, b"\0" * 100)
            for _ in range(n):
                stt.feed(b"\1" * 960)
            texts.append(await stt.result(stt.end(), b"", 24000))
        stt.begin(24000)
        stt.feed(b"\1" * 10)
        stt.cancel()  # a cough: nothing comes back
        await stt.close()
        server.close()
        assert texts == [f"{100 + 3 * 960} bytes", f"{100 + 5 * 960} bytes"] and state["conns"] == 1
    asyncio.run(run())


def test_a_dropped_stream_resends_the_whole_clip():
    async def run():
        server, url, state = await fake_service(drop_after_chunks=2)
        stt = StreamSTT(url, "k", timeout_s=3)
        stt.begin(24000)
        pcm = bytearray()
        for _ in range(6):
            chunk = b"\2" * 960
            pcm += chunk
            stt.feed(chunk)
            await asyncio.sleep(0.02)
        text = await stt.result(stt.end(), bytes(pcm), 24000)
        await stt.close()
        server.close()
        assert text == f"{6 * 960} bytes" and state["conns"] >= 2
    asyncio.run(run())
