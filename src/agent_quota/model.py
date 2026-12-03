from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

SCHEMA_VERSION = 1


@dataclass(frozen=True)
class RateLimitWindow:
    label: str
    used_percent: float
    resets_at: int | None = None
    detail: str | None = None

    @property
    def remaining_percent(self) -> float:
        return max(0.0, min(100.0, 100.0 - self.used_percent))

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "label": self.label,
            "usedPercent": round(max(0.0, min(100.0, self.used_percent)), 2),
            "resetsAt": self.resets_at,
        }
        if self.detail:
            out["detail"] = self.detail
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RateLimitWindow:
        return cls(
            label=str(data["label"]),
            used_percent=float(data["usedPercent"]),
            resets_at=int(data["resetsAt"]) if data.get("resetsAt") is not None else None,
            detail=str(data["detail"]) if data.get("detail") else None,
        )


@dataclass
class AgentQuota:
    agent_id: str
    updated_at: int
    limits: list[RateLimitWindow] = field(default_factory=list)
    source: str | None = None
    override: bool = False
    error: str | None = None

    def to_feed_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "updatedAt": self.updated_at,
            "limits": [w.to_dict() for w in self.limits],
        }
        if self.source:
            out["source"] = self.source
        if self.override:
            out["override"] = True
        return out

    def to_cache_dict(self) -> dict[str, Any]:
        out = self.to_feed_dict()
        out["agentId"] = self.agent_id
        if self.error:
            out["error"] = self.error
        return out

    @classmethod
    def from_cache_dict(cls, agent_id: str, data: dict[str, Any]) -> AgentQuota:
        limits = [
            RateLimitWindow.from_dict(item)
            for item in data.get("limits", [])
            if isinstance(item, dict) and "label" in item and "usedPercent" in item
        ]
        return cls(
            agent_id=agent_id,
            updated_at=int(data.get("updatedAt", 0)),
            limits=limits,
            source=str(data["source"]) if data.get("source") else None,
            override=bool(data.get("override", False)),
            error=str(data["error"]) if data.get("error") else None,
        )


@dataclass
class QuotaFeed:
    updated_at: int
    agents: dict[str, AgentQuota] = field(default_factory=dict)

    def to_verre_dict(self) -> dict[str, Any]:
        return {
            "version": SCHEMA_VERSION,
            "updatedAt": self.updated_at,
            "agents": {
                agent_id: quota.to_feed_dict()
                for agent_id, quota in sorted(self.agents.items())
                if quota.limits
            },
        }
