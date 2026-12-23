"""Live mode: one always-on realtime session (voice + screen) that acts
through Tandem line commands."""
from __future__ import annotations

import importlib

from ..config import split_spec
from .agent import LiveAgent
from .base import LiveBackend, LiveEvent, Usage
from .resolve import Found, ProviderGrounder, Resolver, match_ax

__all__ = [
    "LiveAgent", "LiveBackend", "LiveEvent", "Usage", 
    "Found", "ProviderGrounder", "Resolver", "match_ax", "make_backend", "DEFAULT_LIVE",
]

DEFAULT_LIVE = "studio"
LIVE_VENDORS = {
    "studio": "studio",  # your own chat and speech servers
    "fake": "fake",  # scripted, for tests
}


def make_backend(spec: str | None, config, **kw) -> LiveBackend:
    vendor, model = split_spec(spec or DEFAULT_LIVE)
    mod = LIVE_VENDORS.get(vendor)
    if mod is None:
        raise ValueError(f"unknown live provider {vendor!r}; known: {', '.join(sorted(LIVE_VENDORS))}")
    module = importlib.import_module(f"{__name__}.{mod}")
    return module.create(model, config, **kw)
