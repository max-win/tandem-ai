"""Liquid AI d1 decision models (d1-3B, D1 Omni) behind a `/v1/decisions` server.

Spec: `d1` or `d1:<model>`. The server is `mlx_vlm.server --decision-model ...`
or anything else that speaks the same native decision API:

    POST {base}/v1/decisions
    {"model"?: str, "state"?: str | dict, "images"?: [data URLs],
     "questions": {name: {"type": "choice", "instructions": str,
                          "criteria": {value: description}}}}
    -> {"answers": {name: {"value": str, "probabilities": {value: p}, ...}}}

Everything is sent as one request per observation. d1 has no predicate type,
so a predicate becomes a yes/no choice and its probability is P(yes). A score
becomes a choice over the level numbers and its value is the expected level.

Screenshots are shrunk to `LOOKOUT_D1_MAX_EDGE` (default 768 px) before
sending: on an M5 Max d1-3B answers in ~110 ms at 768 px against ~400 ms
at 1280 px, with the same accuracy on our screen-check set.

Env: LOOKOUT_D1_BASE_URL (default http://localhost:8086), LOOKOUT_D1_KEY
(bearer key, optional), LOOKOUT_D1_MAX_EDGE, LOOKOUT_D1_TIMEOUT (seconds).
"""

from __future__ import annotations

import base64
import io
import os
from time import perf_counter

import httpx

from ..providers._http import client
from .structured import answers, levels, validate

YES, NO = "yes", "no"


def shrink(jpeg: bytes, max_edge: int) -> tuple[bytes, str]:
    """Return (bytes, mime) with the long edge at most max_edge pixels."""
    if max_edge <= 0:
        return jpeg, "image/jpeg"
    try:
        from PIL import Image
    except ImportError:
        return jpeg, "image/jpeg"
    with Image.open(io.BytesIO(jpeg)) as im:
        if max(im.size) <= max_edge:
            return jpeg, "image/jpeg"
        im.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        im.convert("RGB").save(out, "JPEG", quality=85)
        return out.getvalue(), "image/jpeg"


def question(q) -> dict:
    if q.kind == "predicate":
        criteria = {YES: "Yes, this is true.", NO: "No, this is false."}
    elif q.kind == "choice":
        criteria = {option: option for option in q.options}
    else:
        criteria = {str(i): label for i, label in enumerate(levels(q))}
    return {"type": "choice", "instructions": q.instructions, "criteria": criteria}


def row(q, answer: dict) -> dict:
    """Translate one d1 answer into the shared `answers()` row format."""
    value = str(answer.get("value"))
    probs = {str(k): float(v) for k, v in (answer.get("probabilities") or {}).items()}
    confidence = (answer.get("metadata") or {}).get("confidence")
    out: dict = {"name": q.name, "type": q.kind}
    if q.kind == "predicate":
        if probs:
            total = probs.get(YES, 0.0) + probs.get(NO, 0.0)
            out["probability"] = probs.get(YES, 0.0) / total if total else 0.5
        else:
            out["probability"] = 1.0 if value == YES else 0.0
        return out
    if q.kind == "choice":
        out["choice"] = value
        if probs:
            out["probabilities"] = {o: probs.get(o, 0.0) for o in q.options}
    else:
        n = q.levels or 5
        if probs:
            total = sum(probs.get(str(i), 0.0) for i in range(n)) or 1.0
            out["score"] = min(n - 1, sum(i * probs.get(str(i), 0.0) for i in range(n)) / total)
        else:
            out["score"] = float(value)
    if isinstance(confidence, (int, float)) and 0 <= confidence <= 1:
        out["confidence"] = float(confidence)
    return out


class D1Decider:
    def __init__(self, model: str = "", *, api_key=None, base_url="http://localhost:8086",
                 max_edge: int = 768, timeout: float = 10.0):
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/").removesuffix("/v1")
        self.max_edge = max_edge
        self.timeout = timeout
        self.name = f"d1:{model}" if model else "d1"

    async def decide(self, questions, *, text="", images=(), state=None):
        if not questions:
            return []
        validate(questions)
        start = perf_counter()
        body: dict = {"questions": {q.name: question(q) for q in questions}}
        if self.model:
            body["model"] = self.model
        if state:
            body["state"] = dict(state, text=text) if text else state
        elif text:
            body["state"] = text
        if images:
            urls = []
            for frame in images:
                data, mime = shrink(frame.jpeg, self.max_edge)
                urls.append(f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}")
            body["images"] = urls
        if "state" not in body and "images" not in body:
            body["state"] = "(no evidence)"
        headers = {"X-Client": "lookout"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        response = await client(self.base_url).post(
            f"{self.base_url}/v1/decisions",
            json=body,
            headers=headers,
            timeout=httpx.Timeout(self.timeout, connect=5.0),
        )
        response.raise_for_status()
        got = response.json()["answers"]
        rows = [row(q, got[q.name]) for q in questions if q.name in got]
        return answers(questions, rows, self.name, start)


def create(model, config):
    return D1Decider(
        model or "",
        api_key=config.api_key("d1"),
        base_url=config.base_url("d1") or "http://localhost:8086",
        max_edge=int(os.environ.get("LOOKOUT_D1_MAX_EDGE", "768")),
        timeout=float(os.environ.get("LOOKOUT_D1_TIMEOUT", "10")),
    )
