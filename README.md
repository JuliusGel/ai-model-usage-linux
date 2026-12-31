# AI Usage Indicator

Shows how much of your AI subscription **plan usage** you've consumed across multiple
providers, inline in the **GNOME top bar** or the **Omarchy bar** — a "battery indicator for
your AI plans."

- **Glanceable:** each provider appears as `[initial] [bar] [percent]`, colored by pressure
  (green → amber → red). All providers visible at once, no clicking required.
- **Details on click:** a popup lists each provider's usage windows, reset times, last
  update, and a Refresh action.
- **Multiple providers** behind a plugin interface. Ships with **Claude**, **Codex**, **Grok**, and **Antigravity**.

## Architecture (hybrid)

Two cooperating pieces:

1. **Telemetry core** (`src/ai_usage_indicator/`, pure-stdlib Python) — one read-only,
   UI-agnostic provider layer with a versioned full-window schema. It exposes both the
   `ai-model-usage --json` command and importable `ai_model_usage` Python API. The desktop
   service projects those snapshots into its existing
   `~/.cache/ai-usage-indicator/state.json` format.
2. **A front end** — pure presentation. It reads `state.json` and renders the panel widget +
   popup. It never calls any API itself. Two ship:
   - **GNOME Shell extension** (`gnome-extension/`) for Ubuntu / GNOME.
   - **Omarchy shell plugin** (`omarchy-plugin/matom.ai-usage/`) for Omarchy (Hyprland +
     Quickshell). It follows the active Omarchy theme: icons and meters are drawn in the
     bar foreground, and only warning / near-limit plans shift toward the theme's `urgent`
     color. Set `brandColors` to `true` for the original brand-colored icons.

This keeps the tested provider layer in Python (adding a provider is a Python change) while
getting a native-looking panel widget that a tray/AppIndicator icon can't provide.

Why an extension instead of a tray icon: the AppIndicator/StatusNotifierItem protocol is
limited to one icon + one short label. Rich inline widgets (bars, multiple values, styled
popups) require a GNOME Shell extension — the same mechanism Vitals/TopHat use.

## Requirements

- Ubuntu with GNOME Shell 48–50, **or** Omarchy (omarchy-shell); Python 3.11+.
- No third-party Python packages (backend is stdlib-only).

## Install

```bash
./install.sh
```

This creates a venv, installs the backend, enables the `systemd --user` service, and copies
the extension into `~/.local/share/gnome-shell/extensions/`. Then:

```bash
# Wayland can't load a newly-installed extension without a fresh session:
#   log out and back in, then:
gnome-extensions enable ai-usage-indicator@matom.ai
```

### Omarchy

The same `./install.sh` detects Omarchy (`omarchy-shell` on PATH) and, in place of the GNOME
extension, copies the plugin to `~/.config/omarchy/plugins/matom.ai-usage/` and enables it at
the left of the bar's right section. No relogin needed. Afterwards:

```bash
omarchy bar move matom.ai-usage --section center     # place it elsewhere
omarchy bar set matom.ai-usage showMeters false       # icon + percent only
omarchy bar set matom.ai-usage brandColors true --json
omarchy bar set matom.ai-usage hiddenPlans grok       # hide a plan in this bar only
omarchy-shell matom.ai-usage refresh                  # IPC: open | close | toggle | manage | refresh
```

Left-click opens the details panel (use **Manage plans** or press `m` to add/remove plans
and change the refresh interval); right/middle-click refreshes. The widget dims when
`state.json` is older than `staleAfterSec` (default 900). Omarchy hot-reloads a plugin when
its files change, but the QML engine can keep serving cached components; if an edited
`Panel.qml` doesn't show up, run `omarchy restart shell`.

## Providers & data sources

Every provider but one reuses the token its official CLI already stores — nothing new to
authenticate. The exception is a Grok **team** account, which needs a key of its own.

| Provider | Authentication owner | Telemetry source | Windows |
|----------|----------------------|------------------|---------|
| Claude | Claude Code | `api.anthropic.com/api/oauth/usage` | 5-hour + weekly + model-specific weekly |
| Codex | Codex CLI | app-server `account/rateLimits/read` | primary/secondary |
| Grok | Grok CLI | `cli-chat-proxy.grok.com/v1/billing?format=credits` | weekly SuperGrok pool |
| Grok (team) | your xAI management key | `management-api.x.ai/v1/billing/teams/{id}` | weekly spend vs credit total |
| Antigravity | Antigravity CLI (`agy`, keyring) | `daily-cloudcode-pa.googleapis.com/v1internal:fetchAvailableModels` + `aicode.googleapis.com/v1alpha/remote:getUserQuotaSummary` | 5-hour + weekly for Gemini and Claude |

The Codex row spawns the `codex` binary. It is located without relying on PATH (PATH first,
then `~/.local/bin`, nvm/bun/volta bin dirs, then system dirs), so the service works even
when systemd starts it before your shell's PATH exists. Set `command` on the codex provider
block to override.

Claude Code and Codex remain responsible for authentication; this project only reads the
tokens those CLIs already store. When the Claude token has expired (typically after the
computer was off overnight), the service runs `claude -p "/usage"` in the background so Claude
Code renews it; that makes no model call and uses none of your plan. Set `command` on the
claude provider block if the CLI is somewhere unusual. Grok is the exception twice over: an expired access token
is refreshed the same way starting `grok` is (no re-login), and **team** accounts need an
xAI management key of their own (see [Grok team accounts](#grok-team-accounts)). Parsing is
defensive and any provider failure is isolated rather than crashing the collection.

## Read-only telemetry API

The JSON command emits all provider windows under the versioned schema:

```bash
ai-model-usage --json
python3 -m ai_model_usage --json
```

Python consumers receive the same typed `Telemetry` objects directly:

```python
from ai_model_usage import collect_telemetry

result = collect_telemetry()
for snapshot in result.telemetry:
    headline = snapshot.most_constrained()
```

`result.errors` contains isolated provider failures. No JSON serialization/parsing happens
inside the Python API.

## Configuration

First run writes `~/.config/ai-usage-indicator/config.toml` (perms `0600`). You can add or
remove plans in three ways — all edit `config.toml` and are picked up live by the running
service without restarting it:

- **Omarchy bar panel:** click the widget → **Manage plans** (or press `m`) to remove active
  plans, add built-in or custom plans, and set the refresh interval. Use the widget's
  `hiddenPlans` setting if you only want to hide a plan from one bar while keeping it polled.
- **GNOME top-bar extension:** open the popup → **Manage plans** to toggle built-in plans,
  or **Preferences…** (also in GNOME Extensions) to edit plan names, custom IDs, provider
  options (including Grok team management keys), and the refresh interval.
- **CLI or manual edit:** supported `type`s are `claude`, `codex`, `grok`, `antigravity`,
  `mock`:

```bash
ai-usage-indicator plans list
ai-usage-indicator plans remove grok
ai-usage-indicator plans add grok
ai-usage-indicator plans add claude --id claude-work --name "Claude Work" --option credentials_path=~/.claude-work/.credentials.json
ai-usage-indicator plans set-refresh 120
```

`refresh_seconds` defaults to `300`, with a floor of 30 so a mistyped value can't hammer the
provider endpoints. Each `[[providers]]` block needs an `id` (also the icon filename; custom
IDs fall back to their `type` icon) and a `type`; a failing provider shows an error row
rather than taking the others down.

### Grok team accounts

Grok's CLI billing endpoint reports **no usage at all** for Team principals — just a billing
period with zeroed counters. The real numbers live behind the xAI Management API, the same
source console.x.ai renders, which needs a management key; the Grok CLI's OAuth token cannot
reach it (its scopes stop at `grok-cli`/`api`/`conversations`/`workspaces`).

Create one at **console.x.ai → Settings → Management Keys**, then:

```toml
[[providers]]
id = "grok"
type = "grok"
display_name = "Grok"
management_key = "xai-..."   # or export XAI_MANAGEMENT_KEY
# team_id = "..."            # optional; defaults to the team in ~/.grok/auth.json
```

The bar then shows real spend for the current billing period against the team's credit
total, both read live — nothing hardcoded. This key is the **only** credential the project
stores itself; keep the config at `0600` (its default).

Without a key, a team account falls back to summing local `~/.grok/sessions/**/usage.json`
ledgers against `allowance_usd` (for example `150`). Treat that as a floor, not the truth:
it cannot see Grok web-app usage, other machines, or sessions the CLI never wrote a ledger
for — in practice it read ~25% low.

## Development

```bash
# run the backend once, without installing:
PYTHONPATH=src python3 -m ai_usage_indicator --once   # writes state.json and exits
PYTHONPATH=src python3 -m ai_usage_indicator          # run the refresh loop
PYTHONPATH=src python3 -m ai_model_usage --json       # read-only full telemetry

# tests (pyproject sets pythonpath/testpaths, so no PYTHONPATH needed):
pytest
```

Provider responses are captured as fixtures under `tests/fixtures/<provider>/`, so the
parsers are tested against recorded payloads without network access.
