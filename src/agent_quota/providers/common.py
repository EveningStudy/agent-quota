from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class ProviderError(RuntimeError):
    """Raised when a provider fails to collect quota."""


class ProviderRateLimitedError(ProviderError):
    """Raised when an upstream endpoint responds with HTTP 429."""

    def __init__(self, message: str, retry_after_sec: int | None = None) -> None:
        super().__init__(message)
        self.retry_after_sec = retry_after_sec


def parse_iso_ms(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ms = int(dt.timestamp() * 1000)
    return ms if ms > 0 else None


def parse_unix_ms(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num <= 0:
        return None
    if num < 10_000_000_000:
        return int(num * 1000)
    return int(num)


def format_number(value: float) -> str:
    if abs(value - round(value)) < 0.05:
        return f"{int(round(value)):,}"
    return f"{value:,.1f}"


def run_json_cmd(
    args: list[str], timeout: float = 20.0, *, env: dict[str, str] | None = None
) -> Any:
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=creationflags,
            env=env,
        )
    except FileNotFoundError as exc:
        raise ProviderError(f"Binary not found: {args[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ProviderError(f"Command timed out after {timeout:.0f}s: {args[0]}") from exc
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise ProviderError(f"Command exited with {proc.returncode}: {err[:200]}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ProviderError(f"Invalid JSON output from {Path(args[0]).name}") from exc
