from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Iterable

from .cache import QuotaCache, atomic_write_json, default_verre_feed_path, now_ms
from .model import AgentQuota, QuotaFeed
from .providers import PROVIDERS, ProviderSpec
from .providers.claude import fallback_from_verre_state
from .providers.common import ProviderError, ProviderRateLimitedError


def _collect_one(
    spec: ProviderSpec,
    cached: AgentQuota | None,
    backoff_until: int,
    force: bool,
    now: int,
) -> tuple[AgentQuota, str]:
    if not force:
        if backoff_until > now:
            if cached and cached.limits:
                return (
                    AgentQuota(
                        agent_id=spec.agent_id,
                        updated_at=cached.updated_at,
                        limits=cached.limits,
                        source=cached.source,
                        override=cached.override,
                        error=cached.error or "rate-limited (backoff)",
                    ),
                    "backoff",
                )
        if cached and cached.limits and not cached.error:
            age_sec = (now - cached.updated_at) / 1000.0
            if 0 <= age_sec < spec.min_interval_sec:
                return cached, "cached"

    try:
        fresh = spec.collect()
        return fresh, "fresh"
    except ProviderRateLimitedError as exc:
        fallback = cached
        if (not fallback or not fallback.limits) and spec.agent_id == "claude":
            fallback = fallback_from_verre_state()
        if fallback and fallback.limits:
            return (
                AgentQuota(
                    agent_id=spec.agent_id,
                    updated_at=fallback.updated_at,
                    limits=fallback.limits,
                    source=fallback.source,
                    override=fallback.override,
                    error=str(exc),
                ),
                f"rate_limited:{exc.retry_after_sec or ''}",
            )
        return (
            AgentQuota(
                agent_id=spec.agent_id,
                updated_at=now,
                limits=[],
                error=str(exc),
            ),
            f"rate_limited:{exc.retry_after_sec or ''}",
        )
    except ProviderError as exc:
        fallback = cached
        if (not fallback or not fallback.limits) and spec.agent_id == "claude":
            fallback = fallback_from_verre_state()
        if fallback and fallback.limits:
            return (
                AgentQuota(
                    agent_id=spec.agent_id,
                    updated_at=fallback.updated_at,
                    limits=fallback.limits,
                    source=fallback.source,
                    override=fallback.override,
                    error=str(exc),
                ),
                "stale",
            )
        return (
            AgentQuota(
                agent_id=spec.agent_id,
                updated_at=now,
                limits=[],
                error=str(exc),
            ),
            "error",
        )


def collect_all(
    *,
    force: bool = False,
    only: Iterable[str] | None = None,
    cache: QuotaCache | None = None,
    providers: tuple[ProviderSpec, ...] = PROVIDERS,
) -> QuotaFeed:
    cache = cache or QuotaCache()
    selected_ids = {item.lower() for item in only} if only else None
    active_specs = [
        spec for spec in providers if selected_ids is None or spec.agent_id in selected_ids
    ]
    now = now_ms()

    results: dict[str, AgentQuota] = {}
    with ThreadPoolExecutor(max_workers=max(1, len(active_specs))) as pool:
        futures = {
            pool.submit(
                _collect_one,
                spec,
                cache.get_agent(spec.agent_id),
                cache.backoff_until(spec.agent_id),
                force,
                now,
            ): spec
            for spec in active_specs
        }
        for future in as_completed(futures):
            spec = futures[future]
            try:
                quota, outcome = future.result()
            except Exception as exc:  # pragma: no cover - defensive boundary
                quota = AgentQuota(
                    agent_id=spec.agent_id,
                    updated_at=now,
                    limits=[],
                    error=f"Unexpected error: {exc}",
                )
                outcome = "error"

            if outcome == "fresh":
                cache.clear_backoff(spec.agent_id)
                cache.set_agent(quota)
            elif outcome.startswith("rate_limited:"):
                raw_retry = outcome.split(":", 1)[1]
                retry_sec = int(raw_retry) if raw_retry.isdigit() else None
                cache.record_rate_limit(spec.agent_id, retry_sec)
                if quota.limits:
                    cache.set_agent(quota)
            elif outcome == "stale" and quota.limits:
                cache.set_agent(quota)

            results[spec.agent_id] = quota

    # Preserve other cached agents when running with --only.
    if selected_ids is not None:
        for spec in providers:
            if spec.agent_id not in results:
                cached = cache.get_agent(spec.agent_id)
                if cached:
                    results[spec.agent_id] = cached

    cache.save()
    return QuotaFeed(updated_at=now, agents=results)


def sync_to_verre(
    *,
    force: bool = False,
    only: Iterable[str] | None = None,
    output_path: Path | None = None,
    cache: QuotaCache | None = None,
) -> tuple[QuotaFeed, Path]:
    feed = collect_all(force=force, only=only, cache=cache)
    target = output_path or default_verre_feed_path()
    atomic_write_json(target, feed.to_verre_dict())
    return feed, target
