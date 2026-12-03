from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from .model import AgentQuota


def now_ms() -> int:
    return int(time.time() * 1000)


def state_dir() -> Path:
    override = os.environ.get("AGENT_QUOTA_HOME")
    if override:
        return Path(override)
    return Path.home() / ".agent-quota"


def default_verre_feed_path() -> Path:
    verre_home = os.environ.get("VERRE_HOME")
    root = Path(verre_home) if verre_home else Path.home() / ".verre"
    return root / "rate-limits.json"


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    encoded = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    try:
        tmp.write_text(encoded, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


class QuotaCache:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (state_dir() / "cache.json")
        self.data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"agents": {}, "backoff": {}}
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                loaded.setdefault("agents", {})
                loaded.setdefault("backoff", {})
                return loaded
        except (OSError, json.JSONDecodeError):
            pass
        return {"agents": {}, "backoff": {}}

    def save(self) -> None:
        atomic_write_json(self.path, self.data)

    def get_agent(self, agent_id: str) -> AgentQuota | None:
        raw = self.data.get("agents", {}).get(agent_id)
        if not isinstance(raw, dict):
            return None
        try:
            return AgentQuota.from_cache_dict(agent_id, raw)
        except (KeyError, TypeError, ValueError):
            return None

    def set_agent(self, quota: AgentQuota) -> None:
        self.data.setdefault("agents", {})[quota.agent_id] = quota.to_cache_dict()

    def backoff_until(self, agent_id: str) -> int:
        entry = self.data.get("backoff", {}).get(agent_id)
        if isinstance(entry, dict):
            return int(entry.get("until", 0))
        return 0

    def clear_backoff(self, agent_id: str) -> None:
        self.data.setdefault("backoff", {}).pop(agent_id, None)

    def record_rate_limit(self, agent_id: str, retry_after_sec: int | None = None) -> int:
        backoff = self.data.setdefault("backoff", {})
        prev = backoff.get(agent_id) if isinstance(backoff.get(agent_id), dict) else {}
        strikes = int(prev.get("strikes", 0)) + 1
        delay_sec = retry_after_sec if retry_after_sec and retry_after_sec > 0 else min(3600, 300 * (2 ** (strikes - 1)))
        until = now_ms() + delay_sec * 1000
        backoff[agent_id] = {"strikes": strikes, "until": until}
        return until
