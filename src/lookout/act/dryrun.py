"""The brain never posts input itself: the Mac app does. This backend only
records what a command would do, for dry runs and tests."""
from __future__ import annotations

from .events import OSEvent


class DryRunBackend:
    """Records events instead of posting them. Injects nothing."""

    name = "dry-run"

    def __init__(self) -> None:
        self.posted: list[OSEvent] = []

    def post(self, e: OSEvent) -> None:
        self.posted.append(e)
