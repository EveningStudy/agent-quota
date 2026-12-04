from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agent_quota.cache import QuotaCache
from agent_quota.collector import collect_all, sync_to_verre
from agent_quota.model import AgentQuota, RateLimitWindow
from agent_quota.providers import ProviderSpec, antigravity
from agent_quota.providers.claude import parse_claude_oauth_usage
from agent_quota.providers.codex_magpie import parse_magpie_codex
from agent_quota.providers.common import ProviderError, ProviderRateLimitedError
from agent_quota.providers.devin import parse_devin_status
from agent_quota.providers.kiro import parse_kiro_usage


class TestCodexMagpie(unittest.TestCase):
    def test_aggregates_two_accounts_mean_and_details(self) -> None:
        payload = [
            {
                "provider": "codex",
                "kind": "subscription",
                "alias": "Plus 1",
                "windows": [
                    {"name": "5 hours", "used": 6, "remaining": 94, "resetsAt": "2026-12-03T01:08:06Z"},
                    {"name": "7 days", "used": 7, "remaining": 93, "resetsAt": "2026-12-09T13:53:35Z"},
                    {"name": "Image generation", "used": 0, "remaining": 100, "text": True, "lane": "images"},
                ],
            },
            {
                "provider": "codex",
                "kind": "subscription",
                "alias": "Plus 2",
                "windows": [
                    {"name": "5 hours", "used": 11, "remaining": 89, "resetsAt": "2026-12-02T23:45:30Z"},
                    {"name": "7 days", "used": 4, "remaining": 96, "resetsAt": "2026-12-09T08:01:36Z"},
                ],
            },
            {
                "provider": "claude",
                "kind": "subscription",
                "alias": "Ignored",
                "windows": [{"name": "5 hours", "used": 99, "remaining": 1}],
            },
        ]
        quota = parse_magpie_codex(payload, observed_at=1000)
        self.assertEqual(quota.agent_id, "codex")
        self.assertTrue(quota.override)
        self.assertEqual(quota.source, "Magpie · 2 accounts")
        self.assertEqual([w.label for w in quota.limits], ["5h", "7d"])
        self.assertAlmostEqual(quota.limits[0].used_percent, 8.5)
        self.assertAlmostEqual(quota.limits[1].used_percent, 5.5)
        self.assertEqual(quota.limits[0].detail, "Plus 1: 94% · Plus 2: 89%")
        self.assertEqual(quota.limits[1].detail, "Plus 1: 93% · Plus 2: 96%")
        # Earliest reset across active accounts
        self.assertEqual(quota.limits[0].resets_at, 1796255130000)

    def test_single_account_omits_breakdown_detail(self) -> None:
        payload = [
            {
                "provider": "codex",
                "kind": "subscription",
                "user": "alice@example.com",
                "windows": [{"name": "5 hours", "used": 20, "remaining": 80}],
            }
        ]
        quota = parse_magpie_codex(payload, observed_at=2000)
        self.assertEqual(quota.source, "Magpie · 1 account")
        self.assertIsNone(quota.limits[0].detail)
        self.assertAlmostEqual(quota.limits[0].used_percent, 20.0)

    def test_parses_gateway_list_envelope(self) -> None:
        payload = {
            "object": "list",
            "data": [
                {
                    "provider": "codex",
                    "kind": "subscription",
                    "alias": "Plus 1",
                    "windows": [
                        {"name": "5 hours", "used": 18, "remaining": 82},
                        {"name": "7 days", "used": 10, "remaining": 90},
                        {"name": "Image generation", "lane": "images", "used": 0, "remaining": 100},
                    ],
                }
            ],
        }
        quota = parse_magpie_codex(payload, observed_at=3000)
        self.assertEqual(quota.source, "Magpie · 1 account")
        self.assertEqual([w.label for w in quota.limits], ["5h", "7d"])
        self.assertAlmostEqual(quota.limits[0].used_percent, 18.0)
        self.assertAlmostEqual(quota.limits[1].used_percent, 10.0)


class TestAntigravity(unittest.TestCase):
    def test_windows_quota_command_disables_the_updater_for_its_child_only(self) -> None:
        parent_env = {"PATH": r"C:\Tools", "AGY_CLI_DISABLE_AUTO_UPDATE": "1"}
        windows = SimpleNamespace(name="nt", environ=parent_env)
        payload = {
            "command": {
                "data": {
                    "groups": [{"buckets": [{"window": "5h", "remaining_fraction": 0.5}]}],
                }
            }
        }
        with (
            patch.object(antigravity, "os", windows),
            patch.object(antigravity, "find_agy_binary", return_value="agy.exe"),
            patch.object(antigravity, "run_json_cmd", return_value=payload) as run,
        ):
            quota = antigravity.collect()

        run.assert_called_once_with(
            ["agy.exe", "usage", "--json"],
            timeout=15.0,
            env={"PATH": r"C:\Tools", "AGY_CLI_DISABLE_AUTO_UPDATE": "true"},
        )
        self.assertEqual(parent_env["AGY_CLI_DISABLE_AUTO_UPDATE"], "1")
        self.assertEqual(quota.agent_id, "antigravity")

    def test_parses_groups_and_orders_5h_before_7d(self) -> None:
        payload = {
            "status": "SUCCESS",
            "command": {
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"window": "weekly", "remaining_fraction": 0.75, "reset_time": "2026-12-08T18:35:50Z"},
                                {"window": "5h", "remaining_fraction": 0.4, "reset_time": "2026-12-02T22:42:10Z"},
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {"window": "5h", "remaining_fraction": 1.0, "reset_time": "1970-01-01T00:00:00Z"},
                            ],
                        },
                    ]
                }
            },
        }
        quota = antigravity.parse_antigravity_usage(payload, observed_at=1000)
        self.assertFalse(quota.override)
        self.assertEqual(
            [w.label for w in quota.limits],
            ["Gemini Models (5h)", "Gemini Models (7d)", "Claude and GPT models (5h)"],
        )
        self.assertAlmostEqual(quota.limits[0].used_percent, 60.0)
        self.assertAlmostEqual(quota.limits[1].used_percent, 25.0)
        self.assertIsNone(quota.limits[2].resets_at)


class TestClaude(unittest.TestCase):
    def test_parses_oauth_usage(self) -> None:
        payload = {
            "five_hour": {"utilization": 0.0, "utilization_precise": 0.0, "resets_at": None},
            "seven_day": {
                "utilization": 36.0,
                "utilization_precise": 35.7,
                "resets_at": "2026-12-03T12:59:59+00:00",
            },
            "seven_day_opus": None,
        }
        quota = parse_claude_oauth_usage(payload, observed_at=1000)
        self.assertTrue(quota.override)
        self.assertEqual([w.label for w in quota.limits], ["5h", "7d"])
        self.assertAlmostEqual(quota.limits[0].used_percent, 0.0)
        self.assertAlmostEqual(quota.limits[1].used_percent, 35.7)
        self.assertEqual(quota.limits[1].resets_at, 1796302799000)


class TestKiro(unittest.TestCase):
    def test_parses_monthly_and_active_bonuses(self) -> None:
        payload = {
            "nextDateReset": 1798761600.0,
            "subscriptionInfo": {"subscriptionTitle": "KIRO PRO"},
            "usageBreakdownList": [
                {
                    "currentUsageWithPrecision": 874.58,
                    "usageLimitWithPrecision": 1000.0,
                    "nextDateReset": 1798761600.0,
                    "bonuses": [
                        {"status": "ACTIVE", "currentUsage": 0.0, "usageLimit": 10000.0, "expiresAt": 1801440000.0},
                        {"status": "ACTIVE", "currentUsage": 9.89, "usageLimit": 500.0, "expiresAt": 1827065927.953},
                        {"status": "EXPIRED", "currentUsage": 50.0, "usageLimit": 50.0, "expiresAt": 1700000000.0},
                    ],
                }
            ],
        }
        quota = parse_kiro_usage(payload, observed_at=1000)
        self.assertEqual(quota.source, "Kiro Pro")
        self.assertEqual([w.label for w in quota.limits], ["Monthly", "Bonus"])
        self.assertAlmostEqual(quota.limits[0].used_percent, 87.458)
        self.assertEqual(quota.limits[0].detail, "125.4 / 1,000 credits left")
        self.assertAlmostEqual(quota.limits[1].used_percent, (9.89 / 10500.0) * 100.0)
        self.assertEqual(quota.limits[1].detail, "10,490.1 / 10,500 credits left")
        self.assertEqual(quota.limits[1].resets_at, 1801440000000)


class TestDevin(unittest.TestCase):
    def test_devin_max_omits_uncapped_daily(self) -> None:
        payload = {
            "userStatus": {
                "planStatus": {
                    "planInfo": {"teamsTier": "TEAMS_TIER_DEVIN_MAX", "planName": "Max"},
                    "dailyQuotaRemainingPercent": 100,
                    "weeklyQuotaRemainingPercent": 33,
                    "dailyQuotaResetAtUnix": "1796284800",
                    "weeklyQuotaResetAtUnix": "1796544000",
                }
            }
        }
        quota = parse_devin_status(payload, observed_at=1000)
        self.assertEqual(quota.source, "Devin Max")
        self.assertEqual([w.label for w in quota.limits], ["7d"])
        self.assertAlmostEqual(quota.limits[0].used_percent, 67.0)
        self.assertEqual(quota.limits[0].resets_at, 1796544000000)

    def test_devin_pro_includes_daily_and_weekly(self) -> None:
        payload = {
            "userStatus": {
                "planStatus": {
                    "planInfo": {"teamsTier": "TEAMS_TIER_DEVIN_PRO", "planName": "Pro"},
                    "dailyQuotaRemainingPercent": 80,
                    "weeklyQuotaRemainingPercent": 50,
                    "dailyQuotaResetAtUnix": "1796284800",
                    "weeklyQuotaResetAtUnix": "1796544000",
                }
            }
        }
        quota = parse_devin_status(payload, observed_at=1000)
        self.assertEqual(quota.source, "Devin Pro")
        self.assertEqual([w.label for w in quota.limits], ["1d", "7d"])
        self.assertAlmostEqual(quota.limits[0].used_percent, 20.0)
        self.assertAlmostEqual(quota.limits[1].used_percent, 50.0)


class TestCollectorAndCache(unittest.TestCase):
    def test_rate_limit_backoff_keeps_cached_data_and_writes_verre_feed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.json"
            feed_path = Path(tmp) / "rate-limits.json"
            cache = QuotaCache(cache_path)

            calls = {"n": 0}

            def flaky() -> AgentQuota:
                calls["n"] += 1
                if calls["n"] == 1:
                    return AgentQuota(
                        agent_id="claude",
                        updated_at=1_700_000_000_000,
                        limits=[RateLimitWindow("5h", 12.0, None)],
                        source="Claude OAuth",
                        override=True,
                    )
                raise ProviderRateLimitedError("HTTP 429", retry_after_sec=600)

            providers = (ProviderSpec("claude", "Claude Code", flaky, min_interval_sec=0),)
            first = collect_all(force=True, cache=cache, providers=providers)
            self.assertEqual(len(first.agents["claude"].limits), 1)

            second = collect_all(force=True, cache=cache, providers=providers)
            self.assertEqual(len(second.agents["claude"].limits), 1)
            self.assertIn("429", second.agents["claude"].error or "")
            self.assertGreater(cache.backoff_until("claude"), 0)

            # Subsequent non-forced call respects backoff and does not invoke provider.
            calls_before = calls["n"]
            third = collect_all(force=False, cache=cache, providers=providers)
            self.assertEqual(calls["n"], calls_before)
            self.assertEqual(len(third.agents["claude"].limits), 1)

            # Verify feed serialization format.
            feed_dict = third.to_verre_dict()
            feed_path.write_text(json.dumps(feed_dict), encoding="utf-8")
            loaded = json.loads(feed_path.read_text(encoding="utf-8"))
            self.assertEqual(loaded["version"], 1)
            self.assertIn("claude", loaded["agents"])
            self.assertTrue(loaded["agents"]["claude"]["override"])


if __name__ == "__main__":
    unittest.main()
