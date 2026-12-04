from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from ..cache import now_ms
from ..model import AgentQuota, RateLimitWindow
from .common import ProviderError, parse_iso_ms, run_json_cmd


def find_agy_binary() -> str | None:
    found = shutil.which("agy")
    if found:
        return found
    local = os.environ.get("LOCALAPPDATA")
    if local:
        cand = Path(local) / "agy" / "bin" / "agy.exe"
        if cand.is_file():
            return str(cand)
    return None


def parse_antigravity_usage(payload: Any, observed_at: int | None = None) -> AgentQuota:
    if not isinstance(payload, dict):
        raise ProviderError("Unexpected agy usage payload")
    status = payload.get("status")
    if isinstance(status, str) and status != "SUCCESS":
        raise ProviderError(f"agy usage returned status {status}")

    groups = payload.get("command", {}).get("data", {}).get("groups")
    if not isinstance(groups, list):
        raise ProviderError("agy usage payload missing command.data.groups")

    limits: list[RateLimitWindow] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        name = str(group.get("name") or "Antigravity").strip()
        buckets = group.get("buckets")
        if not isinstance(buckets, list):
            continue
        # Order 5h before weekly within each group for compact display.
        bucket_rank = {"5h": 0, "daily": 1, "weekly": 2}
        sorted_buckets = sorted(
            [b for b in buckets if isinstance(b, dict)],
            key=lambda b: bucket_rank.get(str(b.get("window", "")).lower(), 99),
        )
        for bucket in sorted_buckets:
            remaining = bucket.get("remaining_fraction")
            window = bucket.get("window")
            if not isinstance(remaining, (int, float)) or not isinstance(window, str):
                continue
            short_win = {"weekly": "7d", "daily": "1d"}.get(window.lower(), window)
            used_pct = max(0.0, min(100.0, (1.0 - float(remaining)) * 100.0))
            limits.append(
                RateLimitWindow(
                    label=f"{name} ({short_win})",
                    used_percent=used_pct,
                    resets_at=parse_iso_ms(bucket.get("reset_time")),
                )
            )

    if not limits:
        raise ProviderError("agy usage returned no quota buckets")

    return AgentQuota(
        agent_id="antigravity",
        updated_at=observed_at if observed_at is not None else now_ms(),
        limits=limits,
        source="agy usage",
        override=False,
    )


def collect() -> AgentQuota:
    binary = find_agy_binary()
    if not binary:
        raise ProviderError("agy binary not found")
    env = os.environ | {"AGY_CLI_DISABLE_AUTO_UPDATE": "true"} if os.name == "nt" else None
    payload = run_json_cmd([binary, "usage", "--json"], timeout=15.0, env=env)
    return parse_antigravity_usage(payload)
