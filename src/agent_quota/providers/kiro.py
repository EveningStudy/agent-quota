from __future__ import annotations

import json
import os
import shutil
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from ..cache import now_ms
from ..model import AgentQuota, RateLimitWindow
from .common import ProviderError, format_number, parse_iso_ms, parse_unix_ms, run_json_cmd


def kiro_db_path() -> Path | None:
    candidates: list[Path] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "kiro-cli" / "data.sqlite3")
        candidates.append(Path(local) / "Kiro-Cli" / "data.sqlite3")
    candidates.append(Path.home() / "Library" / "Application Support" / "kiro-cli" / "data.sqlite3")
    candidates.append(Path.home() / ".local" / "share" / "kiro-cli" / "data.sqlite3")
    for path in candidates:
        if path.is_file():
            return path
    return None


def find_kiro_binary() -> str | None:
    found = shutil.which("kiro-cli")
    if found:
        return found
    local = os.environ.get("LOCALAPPDATA")
    if local:
        cand = Path(local) / "Kiro-Cli" / "kiro-cli.exe"
        if cand.is_file():
            return str(cand)
    return None


def _read_kiro_auth() -> tuple[str, str, str, int | None]:
    db_path = kiro_db_path()
    if not db_path:
        raise ProviderError("kiro-cli data.sqlite3 not found")
    uri = f"file:{urllib.parse.quote(str(db_path))}?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error as exc:
        raise ProviderError(f"Unable to open kiro-cli database: {exc}") from exc

    try:
        token_row = con.execute(
            "SELECT value FROM auth_kv WHERE key = 'kirocli:social:token'"
        ).fetchone()
        if not token_row:
            token_row = con.execute(
                "SELECT value FROM auth_kv WHERE key LIKE 'kirocli:%:token' LIMIT 1"
            ).fetchone()
        profile_row = con.execute(
            "SELECT value FROM state WHERE key = 'api.codewhisperer.profile'"
        ).fetchone()
    finally:
        con.close()

    if not token_row:
        raise ProviderError("Kiro auth token not found in data.sqlite3")

    try:
        tok_obj = json.loads(token_row[0])
    except json.JSONDecodeError as exc:
        raise ProviderError("Invalid Kiro token JSON in data.sqlite3") from exc

    token = tok_obj.get("access_token")
    if not isinstance(token, str) or not token.strip():
        raise ProviderError("Kiro access_token missing")

    arn = tok_obj.get("profile_arn")
    if profile_row:
        try:
            prof_obj = json.loads(profile_row[0])
            if isinstance(prof_obj, dict) and isinstance(prof_obj.get("arn"), str):
                arn = prof_obj["arn"]
        except json.JSONDecodeError:
            pass
    if not isinstance(arn, str) or not arn.strip():
        raise ProviderError("Kiro profile ARN missing")

    region = "us-east-1"
    parts = arn.split(":")
    if len(parts) >= 4 and parts[3]:
        region = parts[3]

    expires_at = parse_iso_ms(tok_obj.get("expires_at"))
    return token.strip(), arn.strip(), region, expires_at


def _refresh_kiro_token() -> None:
    binary = find_kiro_binary()
    if not binary:
        return
    try:
        run_json_cmd([binary, "whoami", "-f", "json"], timeout=15.0)
    except ProviderError:
        pass


def _title_case_plan(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return "Kiro"
    text = raw.strip()
    if text.isupper():
        return " ".join(part.capitalize() for part in text.split())
    return text


def parse_kiro_usage(payload: Any, observed_at: int | None = None) -> AgentQuota:
    if not isinstance(payload, dict):
        raise ProviderError("Unexpected Kiro GetUsageLimits payload")

    sub_info = payload.get("subscriptionInfo")
    plan_title = _title_case_plan(
        sub_info.get("subscriptionTitle") if isinstance(sub_info, dict) else None
    )
    breakdowns = payload.get("usageBreakdownList")
    if not isinstance(breakdowns, list) or not breakdowns:
        raise ProviderError("Kiro GetUsageLimits returned no usageBreakdownList")

    top_reset = parse_unix_ms(payload.get("nextDateReset"))
    limits: list[RateLimitWindow] = []
    for item in breakdowns:
        if not isinstance(item, dict):
            continue
        limit_val = item.get("usageLimitWithPrecision")
        if not isinstance(limit_val, (int, float)):
            limit_val = item.get("usageLimit")
        used_val = item.get("currentUsageWithPrecision")
        if not isinstance(used_val, (int, float)):
            used_val = item.get("currentUsage")
        if isinstance(limit_val, (int, float)) and float(limit_val) > 0 and isinstance(used_val, (int, float)):
            limit_f = float(limit_val)
            used_f = max(0.0, float(used_val))
            rem_f = max(0.0, limit_f - used_f)
            used_pct = max(0.0, min(100.0, (used_f / limit_f) * 100.0))
            resets_at = parse_unix_ms(item.get("nextDateReset")) or top_reset
            limits.append(
                RateLimitWindow(
                    label="Monthly",
                    used_percent=used_pct,
                    resets_at=resets_at,
                    detail=f"{format_number(rem_f)} / {format_number(limit_f)} credits left",
                )
            )

        bonuses = item.get("bonuses")
        if isinstance(bonuses, list):
            active = [
                b
                for b in bonuses
                if isinstance(b, dict)
                and str(b.get("status", "")).upper() == "ACTIVE"
                and isinstance(b.get("usageLimit"), (int, float))
                and float(b["usageLimit"]) > 0
            ]
            if active:
                total_limit = sum(float(b["usageLimit"]) for b in active)
                total_used = sum(max(0.0, float(b.get("currentUsage") or 0.0)) for b in active)
                total_rem = max(0.0, total_limit - total_used)
                expiries = [parse_unix_ms(b.get("expiresAt")) for b in active]
                valid_expiries = [e for e in expiries if e is not None]
                limits.append(
                    RateLimitWindow(
                        label="Bonus",
                        used_percent=max(0.0, min(100.0, (total_used / total_limit) * 100.0)),
                        resets_at=min(valid_expiries) if valid_expiries else None,
                        detail=f"{format_number(total_rem)} / {format_number(total_limit)} credits left",
                    )
                )

    if not limits:
        raise ProviderError("Kiro usageBreakdownList had no usable credit limits")

    return AgentQuota(
        agent_id="kiro",
        updated_at=observed_at if observed_at is not None else now_ms(),
        limits=limits,
        source=plan_title,
        override=True,
    )


def _fetch_kiro(token: str, arn: str, region: str) -> Any:
    url = (
        f"https://q.{region}.amazonaws.com/getUsageLimits"
        f"?origin=AI_EDITOR&profileArn={urllib.parse.quote(arn, safe='')}&resourceType=AGENTIC_REQUEST"
    )
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=12.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def collect() -> AgentQuota:
    token, arn, region, expires_at = _read_kiro_auth()
    if expires_at is not None and expires_at <= now_ms() + 60_000:
        _refresh_kiro_token()
        token, arn, region, _ = _read_kiro_auth()

    try:
        payload = _fetch_kiro(token, arn, region)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            _refresh_kiro_token()
            token, arn, region, _ = _read_kiro_auth()
            try:
                payload = _fetch_kiro(token, arn, region)
            except urllib.error.HTTPError as retry_exc:
                raise ProviderError(f"Kiro GetUsageLimits returned HTTP {retry_exc.code}") from retry_exc
            except (OSError, json.JSONDecodeError) as retry_exc:
                raise ProviderError(f"Kiro GetUsageLimits failed: {retry_exc}") from retry_exc
        else:
            raise ProviderError(f"Kiro GetUsageLimits returned HTTP {exc.code}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise ProviderError(f"Kiro GetUsageLimits failed: {exc}") from exc

    return parse_kiro_usage(payload)
