"""Step-tagged errors. Every failure carries the pipeline step it happened in,
so the Sheets log and the user both see exactly where a run stopped."""

from __future__ import annotations

import contextlib
from typing import Iterator


class FlowError(Exception):
    """Base error. `step` names the pipeline step (config, ingest, grade, ...)."""

    def __init__(self, step: str, message: str, *, hint: str | None = None):
        self.step = step
        self.message = message
        self.hint = hint
        super().__init__(f"[{step}] {message}" + (f" — fix: {hint}" if hint else ""))


class ConfigError(FlowError):
    def __init__(self, message: str, *, hint: str | None = None):
        super().__init__("config", message, hint=hint)


class PrereqError(FlowError):
    def __init__(self, message: str, *, hint: str | None = None):
        super().__init__("prereq", message, hint=hint)


class ResolveError(FlowError):
    pass


@contextlib.contextmanager
def step(name: str) -> Iterator[None]:
    """Wrap a block so any non-Flow exception becomes a FlowError tagged `name`."""
    try:
        yield
    except FlowError:
        raise
    except Exception as exc:  # noqa: BLE001 — we re-tag everything on purpose
        raise FlowError(name, f"{type(exc).__name__}: {exc}") from exc
