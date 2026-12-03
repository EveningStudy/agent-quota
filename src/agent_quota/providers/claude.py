from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from ..cache import now_ms
from ..model import AgentQuota, RateLimitWindow
from .common import ProviderError, ProviderRateLimitedError, parse_iso_ms

USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
WINDOW_SPECS = (
    ("five_hour", "5h"),
    ("seven_day", "7d"),
    ("seven_day_opus", "7d opus"),
    ("seven_day_sonnet", "7d sonnet"),
)


def credentials_path() -> Path:
    cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    root = Path(cfg) if cfg else Path.home() / ".claude"
    return root / ".credentials.json"


def _read_access_token() -> str:
    path = credentials_path()
    if not path.is_file():
        raise ProviderError("Claude credentials file not found")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProviderError("Unable to read Claude credentials") from exc
    oauth = data.get("claudeAiOauth")
    token = oauth.get("accessToken") if isinstance(oauth, dict) else None
    if not isinstance(token, str) or not token.strip():
        raise ProviderError("Claude OAuth access token missing")
    return token.strip()


def parse_claude_oauth_usage(payload: Any, observed_at: int | None = None) -> AgentQuota:
    if not isinstance(payload, dict):
        raise ProviderError("Unexpected Claude usage payload")

    limits: list[RateLimitWindow] = []
    for key, label in WINDOW_SPECS:
        window = payload.get(key)
        if not isinstance(window, dict):
            continue
        util = window.get("utilization_precise")
        if not isinstance(util, (int, float)):
            util = window.get("utilization")
        if not isinstance(util, (int, float)):
            continue
        used_pct = float(util)
        # Anthropic returns 0..100 percentages; guard in case a future field uses 0..1 fraction.
        if 0.0 < used_pct <= 1.0 and window.get("utilization") == util and isinstance(util, float) and used_pct < 1.0:
            # Keep raw value since utilization_precise 0.0 / 0.5 is already percent (0.5% used).
            pass
        limits.append(
            RateLimitWindow(
                label=label,
                used_percent=max(0.0, min(100.0, used_pct)),
                resets_at=parse_iso_ms(window.get("resets_at")),
            )
        )

    if not limits:
        raise ProviderError("Claude OAuth usage payload contained no known windows")

    return AgentQuota(
        agent_id="claude",
        updated_at=observed_at if observed_at is not None else now_ms(),
        limits=limits,
        source="Claude OAuth",
        override=True,
    )


def fallback_from_verre_state() -> AgentQuota | None:
    verre_home = os.environ.get("VERRE_HOME")
    state_path = (Path(verre_home) if verre_home else Path.home() / ".verre") / "state.json"
    if not state_path.is_file():
        return None
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    claude = data.get("agents", {}).get("claude")
    if not isinstance(claude, dict):
        return None
    raw_limits = claude.get("rateLimits")
    if not isinstance(raw_limits, list) or not raw_limits:
        return None
    limits = []
    for item in raw_limits:
        if isinstance(item, dict) and "label" in item and "usedPercent" in item:
            limits.append(
                RateLimitWindow(
                    label=str(item["label"]),
                    used_percent=float(item["usedPercent"]),
                    resets_at=int(item["resetsAt"]) if item.get("resetsAt") is not None else None,
                )
            )
    if not limits:
        return None
    return AgentQuota(
        agent_id="claude",
        updated_at=int(claude.get("rateLimitsUpdatedAt") or now_ms()),
        limits=limits,
        source="Verre cached snapshot",
        override=False,
    )


def collect() -> AgentQuota:
    token = _read_access_token()
    req = urllib.request.Request(
        USAGE_URL,
        headers={
            "Authorization": f"Bearer {token}",
            "anthropic-beta": "oauth-2025-04-20",
            "Accept": "application/json",
            "User-Agent": "claude-code/2.1",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=12.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            retry_after = exc.headers.get("Retry-After")
            retry_sec = int(retry_after) if retry_after and retry_after.isdigit() else None
            raise ProviderRateLimitedError("Claude OAuth usage rate-limited (HTTP 429)", retry_sec) from exc
        raise ProviderError(f"Claude OAuth usage returned HTTP {exc.code}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise ProviderError(f"Claude OAuth usage request failed: {exc}") from exc

    return parse_claude_oauth_usage(payload)
