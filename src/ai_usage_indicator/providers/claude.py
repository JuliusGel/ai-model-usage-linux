"""Claude plan-usage provider.

Reads the OAuth access token that Claude Code already stores locally and calls the same
account usage endpoint the official client uses. This adapter never writes credentials: when
the access token has expired (they last ~8 hours, so typically after a night powered off) it
starts Claude Code headlessly on ``/usage``, a local command that makes no model call, and
Claude Code renews its own token. Only an expired *login* needs the user.

The endpoint is rate limited per token, and the budget is shared with every other reader
of that token (Claude Code itself polls it). A second request within roughly a minute of
any other gets ``429`` with a useless ``Retry-After: 0``. So the last good payload is kept
on disk: a very recent one is reused instead of calling again, and on a 429 it is replayed
as stale rather than turning the row into an error.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from ai_usage_indicator.net import HttpError, get_json
from ai_usage_indicator.providers.base import Provider, ProviderError
from ai_usage_indicator.providers.codex import _candidate_dirs, _child_path
from ai_usage_indicator.telemetry import Confidence, Source, Telemetry
from ai_usage_indicator.telemetry_parsers import snapshot_from_claude_usage

DEFAULT_CREDENTIALS = Path.home() / ".claude" / ".credentials.json"
USAGE_URL = "https://api.anthropic.com/api/oauth/usage"

#: Reuse a payload younger than this instead of calling again (service + `plans` refresh
#: + `--once` can otherwise hit the endpoint seconds apart).
MIN_FETCH_GAP_SECONDS = 60.0
#: On a 429, replay the last good payload if it is no older than this.
MAX_STALE_SECONDS = 30 * 60.0
DEFAULT_CLI_TIMEOUT = 45.0
#: ``claude auth status`` is cheaper but does not renew an expired token. The flags keep the
#: user's hooks, MCP servers and session history out of this background run.
_REFRESH_ARGS = (
    "-p",
    "/usage",
    "--no-session-persistence",
    "--strict-mcp-config",
    "--setting-sources",
    "",
    "--tools",
    "",
)
#: Omarchy's `claude` wrapper runs whichever account is selected there, which may not be the
#: one whose credentials file we read.
_OMARCHY_WRAPPER_DIR = "/omarchy/agent-accounts/bin"


def _cache_dir() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "ai-usage-indicator"


def resolve_claude_command(command: str) -> str | None:
    """Find the Claude CLI: absolute path, then PATH, then the known install locations."""
    if os.path.isabs(command):
        return command if os.access(command, os.X_OK) else None
    inherited = [
        p
        for p in os.environ.get("PATH", "").split(os.pathsep)
        if p and not p.rstrip("/").endswith(_OMARCHY_WRAPPER_DIR)
    ]
    dirs = inherited + [str(p) for p in _candidate_dirs()]
    return shutil.which(command, path=os.pathsep.join(dirs))


def _invoke_claude_refresh(executable: str, config_dir: Path, timeout: float) -> None:
    """Start Claude Code headlessly so it performs its normal silent token refresh."""
    # Inherited overrides (API keys, base URLs, another account's config dir) would make the
    # CLI authenticate as something other than the credentials file we read.
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC_"))
    }
    env["PATH"] = _child_path(executable, env.get("PATH", ""))
    # Only for non-default accounts: setting it to ~/.claude is not a no-op, it moves
    # ~/.claude.json to ~/.claude/.claude.json.
    if config_dir != DEFAULT_CREDENTIALS.parent:
        env["CLAUDE_CONFIG_DIR"] = str(config_dir)
    subprocess.run(
        [executable, *_REFRESH_ARGS],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=timeout,
        env=env,
        cwd=config_dir,
        check=False,
    )


class ClaudeProvider(Provider):
    id = "claude"
    display_name = "Claude"

    def __init__(self, provider_id: str = "claude", config: dict | None = None) -> None:
        super().__init__(config)
        self.id = provider_id
        self.display_name = self.config.get("display_name", "Claude")
        self._cred_path = Path(
            self.config.get("credentials_path", DEFAULT_CREDENTIALS)
        ).expanduser()
        self._command = str(self.config.get("command", "claude"))
        self._cli_timeout = float(self.config.get("timeout_seconds", DEFAULT_CLI_TIMEOUT))
        self._token: str | None = None
        self._expires_at: float = 0.0
        self._login_expires_at: float = 0.0
        self._cache_path = _cache_dir() / f"claude-usage-{self.id}.json"

    def _read_cache(self) -> tuple[float, dict] | None:
        """Return ``(fetched_at, payload)`` from the last successful call, if usable."""
        try:
            cached = json.loads(self._cache_path.read_text(encoding="utf-8"))
            fetched_at = float(cached["fetched_at"])
            payload = cached["payload"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if not isinstance(payload, dict) or fetched_at > time.time():
            return None
        return fetched_at, payload

    def _write_cache(self, payload: dict) -> None:
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._cache_path.with_name(f".{self._cache_path.name}.{os.getpid()}.tmp")
            tmp.write_text(
                json.dumps({"fetched_at": time.time(), "payload": payload}), encoding="utf-8"
            )
            tmp.replace(self._cache_path)
        except OSError:
            pass  # the cache is an optimisation; never fail a good fetch over it

    def _from_cache(self, fetched_at: float, payload: dict, confidence: Confidence) -> Telemetry:
        telemetry = snapshot_from_claude_usage(
            payload,
            observed_at=datetime.fromtimestamp(fetched_at, timezone.utc),
            source=Source.CACHE,
            provider=self.id,
        )
        telemetry.confidence = confidence
        return telemetry

    def authenticate(self) -> None:
        data = json.loads(self._cred_path.read_text())["claudeAiOauth"]
        self._token = data["accessToken"]
        self._expires_at = (data.get("expiresAt") or 0) / 1000.0
        self._login_expires_at = (data.get("refreshTokenExpiresAt") or 0) / 1000.0

    def _token_is_expired(self) -> bool:
        return bool(self._expires_at) and self._expires_at < time.time()

    def _refresh_access_token(self) -> None:
        """Have Claude Code renew its token, then re-read it. Raises if that didn't work."""
        if self._login_expires_at and self._login_expires_at < time.time():
            raise ProviderError("login expired — run `claude` and sign in again")
        executable = resolve_claude_command(self._command)
        if executable is None:
            raise ProviderError("token expired and `claude` not found — set `command`")
        rejected = self._token
        try:
            _invoke_claude_refresh(executable, self._cred_path.parent, self._cli_timeout)
        except subprocess.TimeoutExpired:
            pass  # it may have renewed the token before hanging; the check below decides
        except OSError as exc:
            raise ProviderError(f"could not start `claude`: {exc}") from exc
        self.authenticate()
        if self._token == rejected or self._token_is_expired():
            raise ProviderError("could not refresh token — will retry")

    def fetch_telemetry(self) -> Telemetry:
        # Re-read the file each cycle so a background `claude` token refresh is picked up.
        self.authenticate()
        if self._token_is_expired():
            self._refresh_access_token()

        cached = self._read_cache()
        if cached and time.time() - cached[0] < MIN_FETCH_GAP_SECONDS:
            return self._from_cache(*cached, Confidence.AUTHORITATIVE)

        headers = {
            "Authorization": f"Bearer {self._token}",
            "anthropic-beta": "oauth-2025-04-20",
            "anthropic-version": "2023-06-01",
            "User-Agent": "ai-usage-indicator/0.1",
        }
        try:
            data = get_json(USAGE_URL, headers)
        except HttpError as exc:
            if exc.status == 401:
                raise ProviderError("unauthorized — run `claude` to re-auth") from exc
            if exc.status == 429:
                if cached and time.time() - cached[0] < MAX_STALE_SECONDS:
                    return self._from_cache(*cached, Confidence.STALE)
                raise ProviderError("rate limited by Anthropic — will retry") from exc
            raise ProviderError(f"HTTP {exc.status}") from exc

        telemetry = snapshot_from_claude_usage(
            data,
            observed_at=datetime.now(timezone.utc),
            provider=self.id,
        )
        self._write_cache(data)  # only after it parsed: never replay a bad payload
        return telemetry
