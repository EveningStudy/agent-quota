# agent-quota

A lightweight, zero-dependency local quota collector for coding agents, built as an optional companion to [Verre](https://github.com/EveningStudy/verre).

`agent-quota` reads remaining rate-limit / credit windows from coding agents already signed in on your machine and atomically writes a single JSON feed (`~/.verre/rate-limits.json`) that Verre watches read-only.

## Why It Is Separate from Verre

[Verre](https://github.com/EveningStudy/verre) stays strictly *transparent like glass*: it launches native agent CLIs untouched and **never reads third-party credentials or polls vendor quota endpoints itself**. Instead, Verre exposes a simple, read-only local file contract at `<VERRE_HOME>/rate-limits.json`.

Keeping quota collection in a separate tool gives you:
- **Strict credential boundaries** — Verre never touches `~/.claude`, Kiro's SQLite database, or Devin's `credentials.toml`.
- **Multi-account aggregation** — Combine multiple Codex subscriptions (via Magpie) into one unified reading while keeping Verre generic.
- **Zero runtime overhead** — Pure Python 3.11+ standard library with local caching, per-provider minimum intervals, and HTTP `429` exponential backoff.

## Supported Agents

Uninstalled or unauthenticated agents are skipped gracefully — you only need whichever tools you actually use.

| Agent ID | Tool | How Quota Is Collected | Default TTL | `override` |
|---|---|---|---|---|
| `claude` | **Claude Code** | Reads `~/.claude/.credentials.json` OAuth token (read-only) and queries `api.anthropic.com/api/oauth/usage`; falls back to cache or `~/.verre/state.json` on failure | 300 s | `true` |
| `codex` | **Codex (via Magpie)** | Queries Magpie's local HTTP gateway (`GET /v1/magpie/quotas` from `~/.config/magpie/gateway.json`, zero subprocesses; falls back to `magpie quota --json`), averages `provider == "codex"` subscription windows (`5h`, `7d`), and lists per-account remaining percentages in `detail` | 120 s | `true` |
| `antigravity` | **Antigravity** | Runs `agy usage --json` | 180 s | `false` |
| `kiro` | **Kiro** | Opens `kiro-cli`'s `data.sqlite3` read-only (`?mode=ro`) to query AWS `getUsageLimits` (refreshes expired token via `kiro-cli whoami -f json`), reporting Monthly plan and active Bonus credits | 180 s | `true` |
| `devin` | **Devin** | Reads `credentials.toml` (`windsurf_api_key`) and calls `GetUserStatus`, reporting `7d` (plus `1d` when capped or consumed) | 180 s | `true` |

## Requirements

- **Python 3.11+** (uses only the Python standard library — no `pip` dependencies required)
- One or more supported coding agents already installed and signed in on your machine

## Quick Start

```sh
git clone https://github.com/EveningStudy/agent-quota.git
cd agent-quota
```

Run directly with [`uv`](https://docs.astral.sh/uv/):

```sh
# Sync all providers (respecting per-provider TTL) and write ~/.verre/rate-limits.json
uv run agent-quota

# Force refresh all providers now, ignoring TTL
uv run agent-quota sync --force

# Sync only specific agents
uv run agent-quota sync --only claude kiro

# Show cached quotas in the terminal with no network requests
uv run agent-quota show

# Output raw Verre feed JSON
uv run agent-quota json

# Keep refreshing in the foreground (every 5 minutes)
uv run agent-quota watch --interval 300
```

Or install in editable mode with plain Python:

```sh
pip install -e .
agent-quota sync
```

Or run without installing at all:

```sh
PYTHONPATH=src python3 -m agent_quota.cli sync
```

## Working with Verre

No configuration or plugin installation is needed on Verre's side.

### 1. Where the feed is written

By default, `agent-quota sync` atomically writes (via temporary file + `os.replace`) to:

- **Default:** `~/.verre/rate-limits.json`
- **Custom Verre home:** `$VERRE_HOME/rate-limits.json` when the `VERRE_HOME` environment variable is set
- **One-off path:** `agent-quota sync --output /path/to/rate-limits.json`

### 2. How Verre reads and merges it

Verre's core (`crates/verre-core/src/rate_limits.rs`) automatically monitors `<VERRE_HOME>/rate-limits.json`:

- **Live reload:** Uses an OS filesystem watcher with a 250 ms debounce plus a 60 s fallback poll. Updates appear in Verre almost immediately without restarting.
- **Fault isolation:** Parses up to 512 KiB. Missing or invalid files are safely ignored, and a malformed entry for one agent never discards the other agents.
- **Precedence rule:**
  - If an agent entry sets `"override": true`, Verre always displays the feed entry in place of that agent's native rate-limit reading (for example, showing aggregated multi-account Codex usage from Magpie).
  - If `"override"` is `false` or omitted, Verre compares `updatedAt` (Unix milliseconds) against the agent's native reading and displays whichever is fresher — or fills in whichever side is present.
- **Where quotas appear in Verre:**
  - Sidebar footer **Usage Overview** button (all installed agents in one popover)
  - Active thread **composer usage chip**
  - **Settings → Agents**
  - Verre's remote web UI (e.g., over Tailscale Serve or LAN)

## Background Sync

To keep Verre's quota readout continuously fresh without manual commands, schedule `agent-quota sync --quiet` every 5 minutes.

### Windows (Task Scheduler, zero console flash)

Run the bundled installer script:

```powershell
pwsh -File scripts/install-task.ps1
```

This registers a user-level scheduled task named `AgentQuotaSync` that runs every 5 minutes (and 30 seconds after logon) using `pythonw.exe` + `scripts/run-sync.pyw` — a native GUI-subsystem Python entrypoint, so no terminal or PowerShell window ever flashes.

Useful flags:

```powershell
# Custom interval or explicit pythonw.exe path
pwsh -File scripts/install-task.ps1 -IntervalMinutes 10 -PythonW "C:\Path\To\pythonw.exe"

# Remove the scheduled task
pwsh -File scripts/install-task.ps1 -Uninstall
```

### macOS (`launchd`)

Save as `~/Library/LaunchAgents/com.eveningstudy.agent-quota.plist` (adjust paths to match your clone and Python 3.11+ binary):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.eveningstudy.agent-quota</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/env</string>
    <string>PYTHONPATH=/path/to/agent-quota/src</string>
    <string>python3</string>
    <string>-m</string>
    <string>agent_quota.cli</string>
    <string>sync</string>
    <string>--quiet</string>
  </array>
  <key>StartInterval</key>
  <integer>300</integer>
  <key>RunAtLoad</key>
  <true/>
</dict>
</plist>
```

Load it with:

```sh
launchctl load -w ~/Library/LaunchAgents/com.eveningstudy.agent-quota.plist
```

### Linux (`cron` or `systemd --user`)

Example `crontab -e` entry (every 5 minutes):

```cron
*/5 * * * * PYTHONPATH=/path/to/agent-quota/src python3 -m agent_quota.cli sync --quiet
```

## Feed Contract (`rate-limits.json`)

If you want to extend `agent-quota` or write your own provider for Verre, the JSON schema read by Verre is:

```json
{
  "version": 1,
  "updatedAt": 1764709000000,
  "agents": {
    "codex": {
      "updatedAt": 1764709000000,
      "source": "Magpie · 2 accounts",
      "override": true,
      "limits": [
        {
          "label": "5h",
          "usedPercent": 8.5,
          "resetsAt": 1796255130000,
          "detail": "Account 1: 94% · Account 2: 89%"
        },
        {
          "label": "7d",
          "usedPercent": 5.5,
          "resetsAt": 1796889658000,
          "detail": "Account 1: 93% · Account 2: 96%"
        }
      ]
    },
    "claude": {
      "updatedAt": 1764709000000,
      "source": "Claude OAuth",
      "override": true,
      "limits": [
        {
          "label": "5h",
          "usedPercent": 24.0,
          "resetsAt": 1796318399000
        },
        {
          "label": "7d",
          "usedPercent": 12.5,
          "resetsAt": 1796907599000
        }
      ]
    }
  }
}
```

Validation limits enforced by Verre:
- `version`: must be `1`
- `updatedAt` / `resetsAt`: Unix timestamps in **milliseconds** (`null` when not applicable)
- `usedPercent`: finite number clamped to `0.0..=100.0`
- Up to `16` limits per agent; `label` ≤ 64 chars; `source` and `detail` ≤ 160 chars; total file size ≤ 512 KiB

## Environment Variables

| Variable | Purpose | Default |
|---|---|---|
| `VERRE_HOME` | Directory where `rate-limits.json` is written | `~/.verre` |
| `AGENT_QUOTA_HOME` | Directory for local TTL cache and `429` backoff (`cache.json`) | `~/.agent-quota` |
| `CLAUDE_CONFIG_DIR` | Override Claude Code config directory | `~/.claude` |
| `DEVIN_CONFIG_DIR` | Override Devin config directory | Platform default (`%APPDATA%\Devin` / `~/.config/devin`) |
| `MAGPIE_GATEWAY_ADDR` | Override Magpie local HTTP gateway address (e.g. `127.0.0.1:3425`) | Auto-read from `~/.config/magpie/gateway.json` |
| `MAGPIE_CONFIG_DIR` | Override Magpie config directory | `~/.config/magpie` |
| `AGENT_QUOTA_PYTHON` | Override Python binary used by `scripts/run-sync.ps1` | Auto-detected |
| `AGENT_QUOTA_PYTHONW` | Override `pythonw.exe` used by `scripts/install-task.ps1` | Auto-detected |

## Privacy & Security

- All local credential files and SQLite databases are opened **read-only**.
- Tokens, API keys, and cookies are **never** printed to stdout/stderr or written into `rate-limits.json` or `cache.json`.
- Claude OAuth polling enforces a minimum 5-minute interval and exponential backoff on HTTP `429` to avoid hitting rate limits.

## Development & Tests

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
