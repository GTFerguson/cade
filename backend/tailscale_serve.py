"""Point Tailscale Serve at this backend, so a phone on the tailnet can reach it.

The backend picks a free port each time the desktop app launches, and Serve
proxies to a fixed port, so Serve went stale on every relaunch and had to be
repointed by hand. With `[phone] tailscale-serve = true` in behavior.toml the
backend repoints it itself at startup. An in-place upgrade keeps the port,
which `ensure_served` notices and leaves alone.

It is off by default: Serve makes the backend reachable from every device on
the tailnet, which should be the user's choice.
"""

from __future__ import annotations

import json
import logging
import shutil
from typing import Callable

from backend.subprocess_utils import run_silent

logger = logging.getLogger(__name__)

# The tailscale CLI answers in well under a second; a daemon that is down or
# wedged must not hold up startup for long.
TAILSCALE_TIMEOUT_SECONDS = 10


def served_target(status: dict) -> str | None:
    """The address Serve proxies the root of its HTTPS site to, or None.

    `status` is `tailscale serve status --json`: a "Web" map from host:443 to
    handlers by path.
    """
    for host, site in (status.get("Web") or {}).items():
        if not host.endswith(":443"):
            continue
        proxy = ((site or {}).get("Handlers") or {}).get("/", {}).get("Proxy")
        if proxy:
            return proxy
    return None


def local_target(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def ensure_served(port: int, run: Callable = run_silent) -> str:
    """Make Serve proxy to `port`; returns what happened, for the log.

    "already" when it pointed here, "served" when it was repointed,
    "unavailable" without a tailscale CLI, "failed: ..." otherwise.
    """
    if shutil.which("tailscale") is None:
        return "unavailable"
    try:
        status = run(
            ["tailscale", "serve", "status", "--json"],
            capture_output=True, text=True, timeout=TAILSCALE_TIMEOUT_SECONDS,
        )
        current = served_target(json.loads(status.stdout or "{}")) if status.returncode == 0 else None
        if current == local_target(port):
            return "already"
        result = run(
            ["tailscale", "serve", "--bg", str(port)],
            capture_output=True, text=True, timeout=TAILSCALE_TIMEOUT_SECONDS,
        )
    except Exception as e:  # noqa: BLE001 — any failure here is reported, never fatal
        return f"failed: {e}"
    if result.returncode != 0:
        return f"failed: {(result.stderr or result.stdout or '').strip()[:200]}"
    return "served"


def serve_if_enabled(port: int, enabled: bool) -> None:
    """Startup hook: repoint Serve when the setting is on, and log the outcome."""
    if not enabled:
        return
    outcome = ensure_served(port)
    if outcome.startswith("failed") or outcome == "unavailable":
        logger.warning("Tailscale Serve not pointed at port %d: %s", port, outcome)
    else:
        logger.info("Tailscale Serve %s on port %d", outcome, port)
