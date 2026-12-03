from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from ..model import AgentQuota
from . import antigravity, claude, codex_magpie, devin, kiro


@dataclass(frozen=True)
class ProviderSpec:
    agent_id: str
    display_name: str
    collect: Callable[[], AgentQuota]
    min_interval_sec: int = 120


PROVIDERS: tuple[ProviderSpec, ...] = (
    ProviderSpec("codex", "Codex", codex_magpie.collect, min_interval_sec=120),
    ProviderSpec("claude", "Claude Code", claude.collect, min_interval_sec=300),
    ProviderSpec("antigravity", "Antigravity", antigravity.collect, min_interval_sec=120),
    ProviderSpec("kiro", "Kiro", kiro.collect, min_interval_sec=180),
    ProviderSpec("devin", "Devin", devin.collect, min_interval_sec=180),
)
