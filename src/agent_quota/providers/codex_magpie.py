from __future__ import annotations

import json
import os
import shutil
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from ..cache import now_ms
from ..model import AgentQuota, RateLimitWindow
from .common import ProviderError, parse_iso_ms, run_json_cmd

WINDOW_LABELS = {
    "5 hours": "5h",
    "5-hour": "5h",
    "5h": "5h",
    "7 days": "7d",
    "7-day": "7d",
    "weekly": "7d",
    "7d": "7d",
    "1 day": "1d",
    "daily": "1d",
    "1d": "1d",
}


def find_magpie_binary() -> str | None:
    found = shutil.which("magpie")
    if found:
        return found
    local = os.environ.get("LOCALAPPDATA")
    if local:
        for name in ("magpie.com", "magpie.exe"):
            cand = Path(local) / "Programs" / "magpie" / name
            if cand.is_file():
                return str(cand)
    return None


def _account_name(entry: dict[str, Any], index: int) -> str:
    alias = entry.get("alias")
    if isinstance(alias, str) and alias.strip():
        return alias.strip()
    user = entry.get("user")
    if isinstance(user, str) and user.strip():
        return user.split("@", 1)[0]
    return f"Account {index + 1}"


def parse_magpie_codex(payload: Any, observed_at: int | None = None) -> AgentQuota:
    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        payload = payload["data"]
    if not isinstance(payload, list):
        raise ProviderError("Unexpected magpie quota payload (expected JSON array)")

    codex_entries = [
        item
        for item in payload
        if isinstance(item, dict) and str(item.get("provider", "")).lower() == "codex"
    ]
    subscriptions = [
        item for item in codex_entries if str(item.get("kind", "")).lower() == "subscription"
    ]
    accounts = subscriptions or codex_entries
    if not accounts:
        raise ProviderError("No Codex accounts found in magpie quota")

    # Preserve canonical window order: 5h, 7d, then any others.
    grouped: dict[str, list[tuple[str, float, float, int | None]]] = {}
    for idx, account in enumerate(accounts):
        acct_name = _account_name(account, idx)
        for win in account.get("windows") or []:
            if not isinstance(win, dict):
                continue
            if win.get("text") is True or win.get("lane") == "images":
                continue
            raw_name = str(win.get("name", "")).strip()
            if not raw_name:
                continue
            label = WINDOW_LABELS.get(raw_name.lower(), raw_name)
            used = win.get("used")
            remaining = win.get("remaining")
            if isinstance(used, (int, float)):
                used_pct = float(used)
                rem_pct = float(remaining) if isinstance(remaining, (int, float)) else 100.0 - used_pct
            elif isinstance(remaining, (int, float)):
                rem_pct = float(remaining)
                used_pct = 100.0 - rem_pct
            else:
                continue
            used_pct = max(0.0, min(100.0, used_pct))
            rem_pct = max(0.0, min(100.0, rem_pct))
            resets_at = parse_iso_ms(win.get("resetsAt"))
            grouped.setdefault(label, []).append((acct_name, used_pct, rem_pct, resets_at))

    order_rank = {"5h": 0, "1d": 1, "7d": 2}
    limits: list[RateLimitWindow] = []
    for label in sorted(grouped.keys(), key=lambda k: (order_rank.get(k, 99), k)):
        entries = grouped[label]
        mean_used = sum(item[1] for item in entries) / len(entries)
        active_resets = [item[3] for item in entries if item[1] > 0 and item[3] is not None]
        all_resets = [item[3] for item in entries if item[3] is not None]
        resets_at = min(active_resets) if active_resets else (min(all_resets) if all_resets else None)
        detail = None
        if len(entries) > 1:
            detail = " · ".join(f"{name}: {round(rem):.0f}%" for name, _, rem, _ in entries)
        limits.append(
            RateLimitWindow(
                label=label,
                used_percent=mean_used,
                resets_at=resets_at,
                detail=detail,
            )
        )

    if not limits:
        raise ProviderError("No rate limit windows found for Codex in magpie quota")

    count = len(accounts)
    source = f"Magpie · {count} account" if count == 1 else f"Magpie · {count} accounts"
    return AgentQuota(
        agent_id="codex",
        updated_at=observed_at if observed_at is not None else now_ms(),
        limits=limits,
        source=source,
        override=True,
    )


def _magpie_gateway_addr() -> str | None:
    env_addr = os.environ.get("MAGPIE_GATEWAY_ADDR")
    if env_addr and env_addr.strip():
        return env_addr.strip()
    config_root = os.environ.get("MAGPIE_CONFIG_DIR")
    gw_path = (
        Path(config_root) / "gateway.json"
        if config_root
        else Path.home() / ".config" / "magpie" / "gateway.json"
    )
    if gw_path.is_file():
        try:
            data = json.loads(gw_path.read_text(encoding="utf-8"))
            addr = data.get("addr") if isinstance(data, dict) else None
            if isinstance(addr, str) and addr.strip():
                return addr.strip()
        except (OSError, json.JSONDecodeError):
            pass
    return None


def _collect_from_gateway(addr: str) -> Any | None:
    url = addr if addr.startswith(("http://", "https://")) else f"http://{addr}"
    url = url.rstrip("/") + "/v1/magpie/quotas"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None


def collect() -> AgentQuota:
    addr = _magpie_gateway_addr()
    if addr:
        payload = _collect_from_gateway(addr)
        if payload is not None:
            return parse_magpie_codex(payload)

    binary = find_magpie_binary()
    if not binary:
        raise ProviderError("magpie binary not found and local gateway unavailable")
    payload = run_json_cmd([binary, "quota", "--json"], timeout=20.0)
    return parse_magpie_codex(payload)
