from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .cache import QuotaCache, default_verre_feed_path, now_ms
from .collector import sync_to_verre
from .model import AgentQuota, QuotaFeed
from .providers import PROVIDERS

DISPLAY_NAMES = {spec.agent_id: spec.display_name for spec in PROVIDERS}
DISPLAY_ORDER = [spec.agent_id for spec in PROVIDERS]


def _ensure_utf8_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except OSError:
                pass


def _format_span(ms: int) -> str:
    minutes = max(1, round(ms / 60_000))
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    rem_min = minutes % 60
    if hours < 24:
        return f"{hours}h {rem_min}m" if rem_min else f"{hours}h"
    days = hours // 24
    rem_hours = hours % 24
    return f"{days}d {rem_hours}h" if rem_hours else f"{days}d"


def _format_reset(resets_at: int | None, now: int) -> str:
    if resets_at is None:
        return "—"
    diff = resets_at - now
    if diff <= 0:
        return "reset"
    return f"in {_format_span(diff)}"


def _bar(remaining_pct: float, width: int = 12) -> str:
    filled = max(0, min(width, round(remaining_pct / 100.0 * width)))
    return "█" * filled + "░" * (width - filled)


def render_table(feed: QuotaFeed) -> str:
    now = now_ms()
    lines: list[str] = []
    ordered_ids = [aid for aid in DISPLAY_ORDER if aid in feed.agents] + sorted(
        aid for aid in feed.agents if aid not in DISPLAY_ORDER
    )
    if not ordered_ids:
        return "No quota data cached yet. Run `agent-quota sync`."

    for agent_id in ordered_ids:
        quota: AgentQuota = feed.agents[agent_id]
        title = DISPLAY_NAMES.get(agent_id, agent_id)
        header = f"{title}"
        if quota.source:
            header += f"  ({quota.source})"
        if quota.updated_at:
            age_ms = max(0, now - quota.updated_at)
            age_label = "just now" if age_ms < 60_000 else f"{_format_span(age_ms)} ago"
            header += f"  · {age_label}"
        lines.append(header)

        if not quota.limits:
            lines.append(f"  [unavailable] {quota.error or 'no data'}")
        else:
            for win in quota.limits:
                rem = win.remaining_percent
                reset_str = _format_reset(win.resets_at, now)
                label_col = win.label[:26].ljust(26)
                line = f"  {label_col}  {_bar(rem)}  {rem:5.1f}% left   resets {reset_str:<10}"
                if win.detail:
                    line += f"  ({win.detail})"
                lines.append(line)
            if quota.error:
                lines.append(f"  [note] {quota.error}")
        lines.append("")

    return "\n".join(lines).rstrip()


def _load_cached_feed(cache: QuotaCache) -> QuotaFeed:
    agents: dict[str, AgentQuota] = {}
    for aid in DISPLAY_ORDER:
        item = cache.get_agent(aid)
        if item:
            agents[aid] = item
    return QuotaFeed(updated_at=now_ms(), agents=agents)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-quota",
        description="Collect coding agent quotas locally and publish to ~/.verre/rate-limits.json",
    )
    sub = parser.add_subparsers(dest="command")

    p_sync = sub.add_parser("sync", help="Collect quotas and update ~/.verre/rate-limits.json")
    p_sync.add_argument("--force", action="store_true", help="Ignore local cache TTL and refresh now")
    p_sync.add_argument("--only", nargs="+", help="Limit sync to specific agent IDs")
    p_sync.add_argument("--output", type=Path, help="Override output JSON path")
    p_sync.add_argument("--quiet", action="store_true", help="Do not print the summary table")

    p_show = sub.add_parser("show", help="Print cached quotas without network requests")
    p_show.add_argument("--json", action="store_true", help="Print raw feed JSON")

    p_json = sub.add_parser("json", help="Sync (respecting TTL) and print Verre feed JSON")
    p_json.add_argument("--force", action="store_true", help="Ignore local cache TTL")
    p_json.add_argument("--only", nargs="+", help="Limit sync to specific agent IDs")

    p_watch = sub.add_parser("watch", help="Continuously refresh quotas on an interval")
    p_watch.add_argument("--interval", type=int, default=300, help="Refresh interval in seconds (default: 300)")
    p_watch.add_argument("--output", type=Path, help="Override output JSON path")
    p_watch.add_argument("--quiet", action="store_true", help="Suppress periodic output")

    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    cmd = args.command or "sync"

    if cmd == "show":
        feed = _load_cached_feed(QuotaCache())
        if getattr(args, "json", False):
            print(json.dumps(feed.to_verre_dict(), indent=2, ensure_ascii=False))
        else:
            print(render_table(feed))
        return 0

    if cmd == "json":
        feed, _ = sync_to_verre(force=args.force, only=args.only)
        print(json.dumps(feed.to_verre_dict(), indent=2, ensure_ascii=False))
        return 0

    if cmd == "watch":
        interval = max(60, int(args.interval))
        try:
            while True:
                feed, target = sync_to_verre(force=False, output_path=args.output)
                if not args.quiet:
                    print(render_table(feed))
                    print(f"\nUpdated {target} (next refresh in {interval}s)\n", flush=True)
                time.sleep(interval)
        except KeyboardInterrupt:
            return 0

    # Default / `sync`
    force = getattr(args, "force", False)
    only = getattr(args, "only", None)
    output = getattr(args, "output", None)
    quiet = getattr(args, "quiet", False)
    feed, target = sync_to_verre(force=force, only=only, output_path=output)
    if not quiet:
        print(render_table(feed))
        print(f"\nWrote {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
