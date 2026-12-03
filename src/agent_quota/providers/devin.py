from __future__ import annotations

import json
import os
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from ..cache import now_ms
from ..model import AgentQuota, RateLimitWindow
from .common import ProviderError, parse_unix_ms


def credentials_path() -> Path | None:
    candidates: list[Path] = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.append(Path(appdata) / "Devin" / "credentials.toml")
    candidates.append(Path.home() / "Library" / "Application Support" / "Devin" / "credentials.toml")
    candidates.append(Path.home() / ".config" / "devin" / "credentials.toml")
    for path in candidates:
        if path.is_file():
            return path
    return None


def _read_devin_credentials() -> tuple[str, str]:
    path = credentials_path()
    if not path:
        raise ProviderError("Devin credentials.toml not found")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ProviderError("Unable to read Devin credentials.toml") from exc
    api_key = data.get("windsurf_api_key")
    if not isinstance(api_key, str) or not api_key.strip():
        raise ProviderError("Devin windsurf_api_key missing in credentials.toml")
    server = str(data.get("api_server_url") or "https://server.codeium.com").rstrip("/")
    return api_key.strip(), server


def parse_devin_status(payload: Any, observed_at: int | None = None) -> AgentQuota:
    if not isinstance(payload, dict):
        raise ProviderError("Unexpected Devin GetUserStatus payload")
    user_status = payload.get("userStatus")
    if not isinstance(user_status, dict):
        raise ProviderError("Devin GetUserStatus missing userStatus")
    plan_status = user_status.get("planStatus")
    if not isinstance(plan_status, dict):
        raise ProviderError("Devin GetUserStatus missing planStatus")

    plan_info = plan_status.get("planInfo") if isinstance(plan_status.get("planInfo"), dict) else {}
    teams_tier = str(plan_info.get("teamsTier") or user_status.get("teamsTier") or "")
    raw_plan = str(plan_info.get("planName") or "").strip()
    if raw_plan:
        source = raw_plan if raw_plan.lower().startswith("devin") else f"Devin {raw_plan}"
    else:
        source = "Devin"

    limits: list[RateLimitWindow] = []
    daily_rem = plan_status.get("dailyQuotaRemainingPercent")
    weekly_rem = plan_status.get("weeklyQuotaRemainingPercent")

    is_max = teams_tier == "TEAMS_TIER_DEVIN_MAX"
    if isinstance(daily_rem, (int, float)):
        daily_rem_f = max(0.0, min(100.0, float(daily_rem)))
        # Devin Max has no daily cap; include daily window only if capped or partially consumed.
        if not is_max or daily_rem_f < 100.0:
            limits.append(
                RateLimitWindow(
                    label="1d",
                    used_percent=100.0 - daily_rem_f,
                    resets_at=parse_unix_ms(plan_status.get("dailyQuotaResetAtUnix")),
                )
            )

    if isinstance(weekly_rem, (int, float)):
        weekly_rem_f = max(0.0, min(100.0, float(weekly_rem)))
        limits.append(
            RateLimitWindow(
                label="7d",
                used_percent=100.0 - weekly_rem_f,
                resets_at=parse_unix_ms(plan_status.get("weeklyQuotaResetAtUnix")),
            )
        )

    if not limits:
        raise ProviderError("Devin planStatus contained no quota percentages")

    return AgentQuota(
        agent_id="devin",
        updated_at=observed_at if observed_at is not None else now_ms(),
        limits=limits,
        source=source,
        override=True,
    )


def collect() -> AgentQuota:
    api_key, server = _read_devin_credentials()
    url = f"{server}/exa.seat_management_pb.SeatManagementService/GetUserStatus"
    body = json.dumps(
        {
            "metadata": {
                "api_key": api_key,
                "ide_name": "devin",
                "ide_version": "1.0.0",
                "extension_name": "devin",
                "extension_version": "1.0.0",
            }
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Connect-Protocol-Version": "1",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=12.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise ProviderError(f"Devin GetUserStatus returned HTTP {exc.code}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise ProviderError(f"Devin GetUserStatus request failed: {exc}") from exc

    return parse_devin_status(payload)
