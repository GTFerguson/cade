"""Main entry point for CADE backend."""

from __future__ import annotations

import sys

# The packaged binary launches one file-watch worker per open project as
# `cade-backend watch <dir>`. Dispatching before the server imports keeps each
# worker a few megabytes instead of loading FastAPI and the whole backend.
if len(sys.argv) > 1 and sys.argv[1] == "watch":
    from backend.watch_worker import main as _watch_main

    sys.exit(_watch_main(sys.argv[2:]))

import argparse
import logging
import os
import secrets
import subprocess
from pathlib import Path as _Path

# Load .env before anything else reads os.environ, so API keys referenced by
# ~/.cade/providers.toml (e.g. ${MINIMAX_API_KEY}) resolve without manually
# exporting them. The file lives in different places depending on how CADE runs:
# the packaged desktop app is a PyInstaller bundle whose __file__ points into a
# temp extraction dir, leaving the repo-root .env unreachable — it reads
# ~/.cade/.env (sibling of providers.toml). Running from source, the repo .env
# takes priority so a developer's working copy wins.
try:
    import sys as _sys

    from dotenv import load_dotenv as _load_dotenv

    _repo_env = _Path(__file__).resolve().parent.parent / ".env"
    _user_env = _Path.home() / ".cade" / ".env"
    _frozen = getattr(_sys, "frozen", False)
    for _env_file in ([_user_env, _repo_env] if _frozen else [_repo_env, _user_env]):
        if _env_file.exists():
            _load_dotenv(_env_file, override=True)
            break
except ImportError:
    pass

from backend.subprocess_utils import run_silent
import sys
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import uvicorn
from fastapi import Cookie, FastAPI, Header, Request, WebSocket
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from pydantic import BaseModel

from backend.auth import create_session_value, validate_session_cookie
from backend.config import Config, get_config, set_config
from backend.login_page import get_login_page_html
from backend.terminal.connections import get_connection_manager
from backend.terminal.reply import QueuedQuestion
from backend.connection_registry import get_connection_registry
from backend.errors import FileError
from backend.files.tree import build_file_payload, read_file_payload
from backend.protocol import MessageType
from backend.terminal.sessions import get_registry
from backend import upgrade as upgrade_mod
from core.backend.chat.session import get_chat_registry
from backend.websocket import websocket_handler
from backend.cc_session_resolver import resolve_slug_to_project
from backend.claude_profiles import is_plan_file
from backend.wsl.health import ensure_wsl_ready
from backend.wsl.paths import wsl_to_windows_path
from backend.wsl.session_unifier import unify_sessions
from backend.middleware import setup_cors

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

logger = logging.getLogger(__name__)

# Paths
# When running as PyInstaller bundle, __file__ points to the executable
# and bundled files are in sys._MEIPASS
BACKEND_DIR = Path(__file__).parent
PROJECT_ROOT = BACKEND_DIR.parent

FRONTEND_DIST = upgrade_mod.frontend_dist()

# When launched by the Tauri desktop app, CADE_RESOURCE_DIR points to the
# directory where Tauri placed bundled assets (ms-playwright, usage-rule.md).
# Set PLAYWRIGHT_BROWSERS_PATH so patchright (used by scout-browse) can find
# the bundled Chromium without needing it installed system-wide.
_resource_dir = os.environ.get("CADE_RESOURCE_DIR")
if _resource_dir:
    _ms_playwright = Path(_resource_dir) / "ms-playwright"
    if _ms_playwright.is_dir():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_ms_playwright))
        # Bundled Chromium system libs (libatk, libgtk, libnss, libgbm, etc.)
        # collected at build time so the bundle works on minimal Linux installs.
        _chromium_libs = _ms_playwright / "chromium-libs"
        if _chromium_libs.is_dir():
            _existing = os.environ.get("LD_LIBRARY_PATH", "")
            os.environ["LD_LIBRARY_PATH"] = (
                str(_chromium_libs) + (":" + _existing if _existing else "")
            )

    # If claude is not installed on the machine, inject the bundled Claude CLI
    # so the terminal shell can find it.
    import shutil as _shutil
    if not _shutil.which("claude"):
        _claude_bundle = Path(_resource_dir) / "claude-bundle"
        if _claude_bundle.is_dir():
            _sep = ";" if os.name == "nt" else ":"
            _existing_path = os.environ.get("PATH", "")
            os.environ["PATH"] = _sep.join([
                str(_claude_bundle),                              # node binary
                str(_claude_bundle / "node_modules" / ".bin"),   # claude script
                *([_existing_path] if _existing_path else []),
            ])


async def _check_wsl_health_async() -> None:
    """Run WSL health check in a thread to avoid blocking."""
    import asyncio

    config = get_config()

    # Skip WSL check in dummy mode or if not using WSL
    if config.dummy_mode:
        return
    if "wsl" not in config.shell_command.lower():
        return

    logger.info("Checking WSL health...")
    ready, msg = await asyncio.to_thread(ensure_wsl_ready)
    if ready:
        logger.info("WSL ready")
    else:
        logger.warning("WSL not ready: %s", msg)


def _write_discovery_files(config: Config) -> list[Path]:
    """Write port and host files so hook scripts can find the server.

    Returns list of files written (for cleanup on shutdown).
    """
    from backend.hooks.wsl_path import get_wsl_cade_dir

    cade_dir = get_wsl_cade_dir()
    written: list[Path] = []

    try:
        cade_dir.mkdir(parents=True, exist_ok=True)

        port_file = cade_dir / "port"
        port_file.write_text(str(config.port), encoding="utf-8")
        written.append(port_file)
        logger.info("Wrote %s", port_file)

        host_file = cade_dir / "host"
        host_value = _resolve_host_for_hooks()
        host_file.write_text(host_value, encoding="utf-8")
        written.append(host_file)
        logger.info("Wrote %s (host=%s)", host_file, host_value)

    except Exception as e:
        logger.warning("Failed to write discovery files: %s", e)

    return written


def _serve_on_tailnet(config: Config) -> None:
    """Repoint Tailscale Serve at this port when `[phone] tailscale-serve` is on."""
    from backend.config import load_user_config
    from backend.tailscale_serve import serve_if_enabled

    try:
        enabled = load_user_config().behavior.phone.tailscale_serve
    except Exception as e:  # noqa: BLE001 — a bad config file must not stop startup
        logger.warning("Could not read the tailscale-serve setting: %s", e)
        return
    serve_if_enabled(config.port, enabled)


def _resolve_host_for_hooks() -> str:
    """Determine the host value that hook scripts should use to reach us.

    On Windows (where CADE server runs), the hook runs in WSL and needs
    the gateway IP. On Linux, both server and hook are local.
    """
    if sys.platform == "win32":
        try:
            result = run_silent(
                ["wsl", "ip", "route", "show", "default"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            # Output: "default via 172.x.x.x dev eth0"
            parts = result.stdout.strip().split()
            if len(parts) >= 3 and parts[0] == "default":
                return parts[2]
        except Exception as e:
            logger.warning("Failed to get WSL gateway IP: %s", e)

    return "localhost"


def _cleanup_discovery_files(files: list[Path]) -> None:
    """Remove discovery files written at startup."""
    for f in files:
        try:
            f.unlink(missing_ok=True)
        except Exception:
            pass


def _read_existing_filter_mode() -> bool:
    """Read the filter mode from an existing hook script.

    Preserves user customization (e.g. --all-files) across restarts.

    Returns:
        True if the existing script uses all_files mode, False otherwise.
    """
    from backend.hooks.installer import SCRIPT_FILENAME
    from backend.hooks.wsl_path import get_wsl_cade_dir

    try:
        script = get_wsl_cade_dir() / "hooks" / SCRIPT_FILENAME
        content = script.read_text(encoding="utf-8")
        return 'FILTER_MODE = "all_files"' in content
    except Exception:
        return False


def _auto_setup_hook(config: Config) -> None:
    """Ensure the CADE hook is installed and up to date.

    Runs every startup. Idempotent — safe to call repeatedly:
    - Writes/refreshes the hook script (preserving existing filter mode)
    - Upgrades old one-liner hooks in settings.json to script-based
    - Adds the hook if missing entirely
    """
    from backend.hooks import CADEHookOptions, setup_cade_hooks
    from backend.terminal.cli_agent_adapters import adapter_from_descriptor

    try:
        adapter = adapter_from_descriptor(config.cli_agent)
        if not adapter.capabilities.hooks:
            logger.info(
                "Skipping hook setup: %s does not support hooks",
                adapter.display_name,
            )
            return

        all_files = _read_existing_filter_mode()
        options = CADEHookOptions(all_files=all_files)

        result = setup_cade_hooks(options, dry_run=False)
        if result.success:
            logger.info("Hook setup: %s", result.message)
        else:
            logger.warning("Hook setup failed: %s", result.message)

    except Exception as e:
        logger.debug("Auto hook setup skipped: %s", e)


def _install_codex_notify() -> None:
    """Make sure Codex reports finished turns, whichever agent CADE launches.

    Runs every startup, separately from the Claude Code hook setup, which is
    skipped when the configured agent has no hooks.
    """
    from backend.terminal.cli_agent_adapters import ensure_codex_notify

    try:
        ensure_codex_notify()
    except OSError as e:
        logger.warning("Could not set Codex's notify command: %s", e)


def _install_resume_script(config: Config) -> None:
    """Write the CLI-agent handoff resume wrapper to ~/.cade/shell/.

    Idempotent; runs every startup so an agent/config change is picked up.
    """
    from backend.terminal.agent_launch import install_resume_script

    try:
        path = install_resume_script(config.cli_agent)
        logger.info("Resume wrapper installed: %s", path)
    except Exception as e:
        logger.debug("Resume wrapper install skipped: %s", e)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Application lifespan handler."""
    config = get_config()
    config.validate_shell_command()

    try:
        unify_sessions(config.working_dir)
    except Exception as e:
        logger.debug("Session unification skipped: %s", e)

    registry = get_registry()
    await registry.start()

    # An in-place upgrade (backend.upgrade) started this image with the
    # previous one's sessions described in a manifest and their PTYs open
    # on inherited descriptors. Adopt them before any tab reconnects.
    handoff = upgrade_mod.take_pending_manifest()
    if handoff is not None:
        try:
            adopted = upgrade_mod.import_sessions(handoff, registry)
            get_chat_registry().adopt(handoff.chat)
            logger.info("Resumed %d session(s) from the previous build", adopted)
        except Exception:
            logger.exception("Could not adopt sessions from the upgrade handoff")
        upgrade_mod.remove_old_extraction(handoff)
        upgrade_mod.discard_manifest_file()

    # Run WSL-dependent startup tasks in the background so the HTTP server
    # starts accepting connections immediately. These tasks involve multiple
    # subprocess calls (wsl -l, wsl whoami, wsl ip route) that can each
    # block for up to 5 seconds if WSL is slow or unresponsive.
    import asyncio

    async def _deferred_wsl_setup() -> list[Path]:
        """Write discovery files and install hooks in a background thread."""
        loop = asyncio.get_running_loop()
        files = await loop.run_in_executor(None, _write_discovery_files, config)
        await loop.run_in_executor(None, _serve_on_tailnet, config)
        await loop.run_in_executor(None, _auto_setup_hook, config)
        await loop.run_in_executor(None, _install_codex_notify)
        await loop.run_in_executor(None, _install_resume_script, config)
        return files

    deferred_setup_task = asyncio.create_task(_deferred_wsl_setup())

    from backend.pull_requests import get_pull_request_monitor

    pull_requests = get_pull_request_monitor()
    pull_requests.start()

    from backend.session_context import get_session_context_monitor

    session_contexts = get_session_context_monitor()
    session_contexts.start()

    wsl_task = asyncio.create_task(_check_wsl_health_async())

    if config.auto_open_browser:
        webbrowser.open(config.server_url)

    logger.info("CADE started at %s", config.server_url)
    logger.info("Working directory: %s", config.working_dir)
    logger.info(
        "Platform: %s, frozen: %s, shell: %s",
        sys.platform,
        getattr(sys, "frozen", False),
        config.shell_command,
    )

    yield

    logger.info("CADE shutting down")
    # First, while every shell is still up: whoever stops the backend may not
    # wait for the rest of this to finish.
    registry.save_sessions(final=True)
    await pull_requests.stop()
    await session_contexts.stop()

    # Retrieve discovery files from the deferred setup task
    discovery_files: list[Path] = []
    if deferred_setup_task.done() and not deferred_setup_task.cancelled():
        try:
            discovery_files = deferred_setup_task.result()
        except Exception:
            pass
    else:
        deferred_setup_task.cancel()

    _cleanup_discovery_files(discovery_files)

    wsl_task.cancel()
    try:
        await wsl_task
    except asyncio.CancelledError:
        pass

    # Shut down Neovim instances
    from backend.neovim.manager import get_neovim_manager
    await get_neovim_manager().stop()

    await registry.stop()


class ViewFileRequest(BaseModel):
    """Request body for /api/view endpoint."""

    path: str
    session_id: str | None = None
    cwd: str | None = None


class LoginRequest(BaseModel):
    """Request body for /api/auth/login endpoint."""

    token: str


class SpawnAgentRequest(BaseModel):
    name: str
    task: str
    mode: str = "code"


class AgentMessageRequest(BaseModel):
    message: str


class MemorySearchRequest(BaseModel):
    project: str
    query: str
    uri: str | None = None
    limit: int = 10
    direct: bool = True  # Skip LLM retrieval — agent does its own ranking.


class MemoryGraphRequest(BaseModel):
    project: str


class MemoryArchiveRequest(BaseModel):
    project: str
    uri: str  # mem: URI of the entry to archive


class MemoryRetargetRequest(BaseModel):
    project: str
    uri: str           # mem: URI of the orphan memory
    target_name: str   # symbol name to retarget to (e.g. "AuthServiceV2")


class AcceptEditsRequest(BaseModel):
    enabled: bool


class SetPermissionRequest(BaseModel):
    name: str
    value: bool


class MCPOAuthStartRequest(BaseModel):
    server: str
    serverUrl: str


class ProjectFiltersResponse(BaseModel):
    include: list[str] = []
    exclude: list[str] = []


class ProjectFiltersRequest(BaseModel):
    project: str
    include: list[str] = []
    exclude: list[str] = []


class ShowHtmlRequest(BaseModel):
    html: str
    name: str = "canvas"
    cwd: str | None = None


class PushPanelRequest(BaseModel):
    id: str
    title: str
    component: str
    data: list[dict] = []


class StreamEventRequest(BaseModel):
    channel: str
    event: dict


class NotifyRequest(BaseModel):
    message: str
    style: str = "info"


class TabGroupsRequest(BaseModel):
    """The whole list of tab group definitions (see backend/terminal/tab_groups.py)."""

    groups: list[dict]


class AttentionRequest(BaseModel):
    """Posted by the agent hooks (see backend/hooks/attention_hook.py)."""

    session_id: str | None = None
    cwd: str | None = None
    event: str
    notification_type: str | None = None
    message: str | None = None
    # PermissionRequest only: the tool the dialog asks about, and its input.
    tool_name: str | None = None
    tool_input: dict | None = None
    # Where the agent keeps its conversation (see backend/terminal/transcript.py).
    transcript_path: str | None = None
    thread_id: str | None = None


class ReplyRequest(BaseModel):
    """A reply from the phone's queue to a session's finished turn."""

    text: str
    question: QueuedQuestion | None = None


class AnswerRequest(BaseModel):
    """A dialog option picked on the phone's queue: its key, and its words as shown."""

    key: str
    label: str


class PushSubscribeRequest(BaseModel):
    subscription: dict
    device: str | None = None


class PushUnsubscribeRequest(BaseModel):
    endpoint: str


_NO_TAB_ERROR = "No connected CADE tab matches this session, so there is no viewer to show it in"


def _caller_project_root(connection_id: str, cwd: str | None) -> Path | None:
    """Project root of the tab a UI-tool call came from.

    The connection id is tried first. A CLI agent's MCP server keeps the id it
    was launched with, which stops matching once its tab reconnects, so the
    caller's working directory is the fallback: the open project containing it.
    """
    from backend.orchestrator.manager import get_orchestrator_manager

    if connection_id:
        root = get_orchestrator_manager().working_dir_for(connection_id)
        if root is not None:
            return root
    if cwd:
        registry = get_connection_registry()
        for ws in registry.get_connections_for_file(cwd):
            return registry.project_path_of(ws)
    return None


async def _send_to_caller_tabs(connection_id: str, cwd: str | None, message: dict) -> int:
    """Deliver ``message`` to the tab a UI-tool call came from.

    Resolves the caller the same way as ``_caller_project_root``. Returns the
    number of tabs reached.
    """
    from backend.orchestrator.manager import get_orchestrator_manager

    if connection_id and await get_orchestrator_manager().send_to_owner(connection_id, message):
        return 1
    if cwd:
        return await _send_to_connections(
            get_connection_registry().get_connections_for_file(cwd), message,
        )
    return 0


async def _send_to_connections(connections: list, message: dict) -> int:
    """Send a message to a list of WebSocket connections.

    Args:
        connections: List of WebSocket connections.
        message: The message to send.

    Returns:
        Number of successful sends.
    """
    sent_count = 0
    for ws in connections:
        try:
            await ws.send_json(message)
            sent_count += 1
        except Exception as e:
            logger.warning("Failed to send to client: %s", e)
    return sent_count


def create_app(config: Config | None = None) -> FastAPI:
    """Create and configure the FastAPI application."""
    if config is not None:
        set_config(config)

    cfg = config or get_config()

    app = FastAPI(
        title="CADE",
        description="Unified terminal environment",
        version="0.1.0",
        lifespan=lifespan,
        root_path=cfg.root_path,
    )

    # Setup CORS middleware for remote access
    setup_cors(app)

    # Wire MCP OAuth callback → refreshed status broadcast to all WS clients.
    # Lives here so mcp_oauth doesn't need to know about WebSocket internals.
    from backend import mcp_oauth as _oauth
    from core.backend.providers.http_mcp_tools import get_mcp_oauth_status

    async def _broadcast_mcp_status(server_name: str) -> None:
        # Keep this payload shape in sync with the handshake path in
        # websocket.py — the frontend needs serverUrl to know where to
        # point a fresh OAuth flow if the user re-auths later.
        from backend.mcp_servers import get_known_server_url
        status = get_mcp_oauth_status(server_name)
        payload = {
            "type": "mcp-status",
            "mcpStatus": [
                {
                    "name": server_name,
                    "serverUrl": get_known_server_url(server_name) or "",
                    "authenticated": status["authenticated"],
                    "reason": status.get("reason", ""),
                }
            ],
        }
        for ws in get_connection_registry().get_all_connections():
            try:
                await ws.send_json(payload)
            except Exception:  # noqa: BLE001 — dead/closed sockets
                pass

    _oauth.register_status_broadcaster(_broadcast_mcp_status)

    @app.websocket("/ws")
    async def ws_endpoint(websocket: WebSocket) -> None:
        """WebSocket endpoint for terminal and file operations."""
        await websocket_handler(websocket, get_config())

    @app.post("/api/view")
    async def view_file(request: ViewFileRequest) -> dict:
        """Broadcast a file to all connected clients for viewing.

        This endpoint is called by external tools (like Claude Code hooks)
        to display a file in the markdown viewer.
        """
        logger.info("API /api/view called with path: %s", request.path)

        # Translate WSL paths to Windows UNC paths
        path_str = wsl_to_windows_path(request.path)
        if path_str != request.path:
            logger.info("Translated to Windows path: %s", path_str)

        file_path = Path(path_str).expanduser().resolve()

        if not file_path.exists():
            return {"error": "File not found", "path": str(file_path)}

        if not file_path.is_file():
            return {"error": "Not a file", "path": str(file_path)}

        try:
            payload = build_file_payload(file_path, str(file_path))
        except Exception as e:
            return {"error": f"Failed to read file: {e}", "path": str(file_path)}

        message = {"type": MessageType.VIEW_FILE, **payload}

        # Use targeted routing: only send to connections whose project contains this file
        registry = get_connection_registry()
        target_connections = registry.get_connections_for_file(file_path)

        if target_connections:
            # Send to matching project connections
            sent_count = await _send_to_connections(target_connections, message)
            logger.info(
                "Sent VIEW_FILE to %d connection(s) for project containing: %s",
                sent_count,
                file_path,
            )
            return {
                "success": True,
                "path": str(file_path),
                "connections": sent_count,
            }

        # Try slug-based routing for plan files (outside project directories).
        # Plans can sit in any Claude profile's directory, not just ~/.claude.
        if is_plan_file(file_path):
            slug = file_path.stem  # e.g., "jazzy-crunching-moonbeam"
            message["isPlan"] = True  # Mark as plan for overlay behavior

            # First try direct slug-based routing (connection has associated itself with this slug)
            target_ws = registry.get_connection_for_slug(slug)
            if target_ws:
                sent_count = await _send_to_connections([target_ws], message)
                logger.info(
                    "Sent VIEW_FILE to connection via slug match '%s'",
                    slug,
                )
                return {
                    "success": True,
                    "path": str(file_path),
                    "connections": sent_count,
                }

            # Fall back to project-based routing (for first-time associations)
            project_path = resolve_slug_to_project(slug)
            if project_path:
                target_connections = registry.get_connections_for_project(project_path)
                if target_connections:
                    sent_count = await _send_to_connections(target_connections, message)
                    logger.info(
                        "Sent VIEW_FILE to %d connection(s) via slug '%s' for project: %s",
                        sent_count,
                        slug,
                        project_path,
                    )
                    return {
                        "success": True,
                        "path": str(file_path),
                        "connections": sent_count,
                    }

        # Fallback: use cwd from hook context to route to the right project
        if request.cwd:
            cwd_connections = registry.get_connections_for_project(request.cwd)
            if cwd_connections:
                sent_count = await _send_to_connections(cwd_connections, message)
                logger.info(
                    "Sent VIEW_FILE to %d connection(s) via cwd '%s': %s",
                    sent_count,
                    request.cwd,
                    file_path,
                )
                return {
                    "success": True,
                    "path": str(file_path),
                    "connections": sent_count,
                }

        # No routing match - don't broadcast to avoid cross-project leakage
        logger.warning(
            "No routing match for %s - not broadcasting",
            file_path,
        )
        return {
            "success": True,
            "path": str(file_path),
            "connections": 0,
        }

    # --- Auth routes (must be registered before StaticFiles catch-all) ---

    @app.get("/login")
    async def login_page(
        cade_session: str | None = Cookie(default=None),
    ) -> Response:
        """Serve the login page, or redirect to app if already authenticated."""
        cfg = get_config()
        if not cfg.auth_enabled or validate_session_cookie(cade_session or "", cfg):
            return RedirectResponse(url=f"{cfg.root_path}/", status_code=302)
        return HTMLResponse(content=get_login_page_html(cfg.root_path))

    @app.post("/api/auth/login")
    async def login(request: LoginRequest) -> JSONResponse:
        """Validate token, set session cookie, return result."""
        cfg = get_config()

        if not cfg.auth_enabled:
            return JSONResponse({"success": True})

        if not cfg.auth_token or not secrets.compare_digest(request.token, cfg.auth_token):
            return JSONResponse(
                {"success": False, "error": "Invalid token"},
                status_code=401,
            )

        cookie_path = f"{cfg.root_path}/" if cfg.root_path else "/"
        response = JSONResponse({"success": True})
        response.set_cookie(
            key="cade_session",
            value=create_session_value(cfg.auth_token),
            httponly=True,
            samesite="strict",
            max_age=86400,
            path=cookie_path,
        )
        return response

    @app.get("/api/auth/check")
    async def auth_check(
        cade_session: str | None = Cookie(default=None),
    ) -> JSONResponse:
        """Check if the current session is authenticated."""
        cfg = get_config()
        if not cfg.auth_enabled or validate_session_cookie(cade_session or "", cfg):
            return JSONResponse({"authenticated": True})
        return JSONResponse({"authenticated": False}, status_code=401)

    @app.get("/api/browse")
    async def browse_directory(
        path: str = "~",
        cade_session: str | None = Cookie(default=None),
    ) -> JSONResponse:
        """List directory children for the local project browser."""
        cfg = get_config()
        if cfg.auth_enabled and not validate_session_cookie(cade_session or "", cfg):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)

        target = Path(path).expanduser().resolve()
        if not target.is_dir():
            return JSONResponse({"path": path, "resolved": str(target), "children": []})

        entries = []
        try:
            for child in sorted(target.iterdir(), key=lambda p: p.name.lower()):
                if child.name.startswith("."):
                    continue
                entries.append({
                    "name": child.name,
                    "path": str(child),
                    "type": "directory" if child.is_dir() else "file",
                })
        except PermissionError:
            pass

        return JSONResponse({"path": str(target), "resolved": str(target), "children": entries})

    @app.post("/api/sessions/attention")
    async def session_attention(body: AttentionRequest) -> JSONResponse:
        """Agent hook: the agent is waiting, finished, or working again.

        Local-only like the other hook endpoints. Updates the session,
        tells its attached clients, and pushes to subscribed phones when
        the agent needs someone.
        """
        import asyncio

        from backend.terminal.attention import (
            AttentionEvent,
            announce_attention,
            attention_from_event,
            attention_kind,
            attention_text,
            bind_codex_thread,
            is_late_reminder,
            next_attention,
            push_attention,
            resolve_session,
        )
        from backend.terminal.sessions import get_registry

        event = AttentionEvent(
            session_id=body.session_id,
            cwd=body.cwd,
            event=body.event,
            notification_type=body.notification_type,
            message=body.message,
            tool_name=body.tool_name,
            tool_input=body.tool_input,
        )
        relevant = attention_from_event(event) is not False
        if not relevant and not (body.transcript_path or body.thread_id):
            return JSONResponse({"status": "ignored"})
        sessions = get_registry().sessions()
        thread_name = None
        if body.thread_id:
            from backend.terminal.transcript import codex_thread_name

            thread_name = await asyncio.to_thread(codex_thread_name, body.thread_id)
        session = resolve_session(sessions, body.session_id, body.cwd, body.thread_id, thread_name)
        if session is None:
            logger.info(
                "Attention hook %s matched no session (cwd %s, thread %s)",
                body.event, body.cwd, body.thread_id,
            )
            return JSONResponse({"status": "no-session"}, status_code=404)
        # Any hook can say where the transcript is, whether or not it changes
        # the session's state.
        known = (session.transcript_path, session.codex_thread_id, session.conversation_agent)
        if body.transcript_path:
            session.transcript_path = body.transcript_path
            session.conversation_agent = "claude-code"
        if body.thread_id:
            bind_codex_thread(sessions, session, body.thread_id)
            session.conversation_agent = "codex"
        if known != (session.transcript_path, session.codex_thread_id, session.conversation_agent):
            # A conversation the session can be reopened on: saved now, since
            # a backend that is killed gets no chance to save it later.
            get_registry().save_sessions()
        if not relevant:
            return JSONResponse({"status": "ignored"})
        if is_late_reminder(session, event):
            # The dialog is still unanswered after Claude Code's delay; the
            # state and its details came with PermissionRequest. Only the
            # phone has yet to hear of it.
            await push_attention(session)
            return JSONResponse({"status": "ok", "attention": session.attention})
        state = next_attention(session.attention, event)
        if state is False:
            return JSONResponse({"status": "ignored"})

        await announce_attention(
            session,
            state,
            attention_text(event),
            kind=attention_kind(event),
            # Pushing at once would buzz the phone for every dialog answered
            # at the desk; the Notification that follows a still-open dialog
            # pushes instead.
            push=event.event != "PermissionRequest",
        )
        return JSONResponse({"status": "ok", "attention": session.attention})

    @app.get("/api/push/status")
    async def push_status(
        cade_session: str | None = Cookie(default=None),
    ) -> JSONResponse:
        from backend.push import get_push_service, push_available

        cfg = get_config()
        if cfg.auth_enabled and not validate_session_cookie(cade_session or "", cfg):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        svc = get_push_service()
        return JSONResponse({
            "available": push_available(),
            "publicKey": svc.public_key() if push_available() else None,
            "subscriptions": svc.subscription_count(),
        })

    @app.post("/api/push/subscribe")
    async def push_subscribe(
        body: PushSubscribeRequest,
        cade_session: str | None = Cookie(default=None),
    ) -> JSONResponse:
        from backend.push import get_push_service

        cfg = get_config()
        if cfg.auth_enabled and not validate_session_cookie(cade_session or "", cfg):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        try:
            count = get_push_service().subscribe(body.subscription, body.device)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse({"status": "ok", "subscriptions": count})

    @app.post("/api/push/unsubscribe")
    async def push_unsubscribe(
        body: PushUnsubscribeRequest,
        cade_session: str | None = Cookie(default=None),
    ) -> JSONResponse:
        from backend.push import get_push_service

        cfg = get_config()
        if cfg.auth_enabled and not validate_session_cookie(cade_session or "", cfg):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        count = get_push_service().unsubscribe(body.endpoint)
        return JSONResponse({"status": "ok", "subscriptions": count})

    @app.get("/api/sessions")
    async def list_sessions(
        screens: bool = False,
        cade_session: str | None = Cookie(default=None),
    ) -> JSONResponse:
        """Live PTY sessions on this backend, newest activity first.

        With `screens`, each session waiting on input carries its agent's
        screen, for the phone's queue (see backend/terminal/screen.py).
        `saved` lists the sessions that can be reopened and are not running.
        """
        from backend.terminal.screen import attach_screens
        from backend.terminal.session_listing import describe_saved, describe_sessions
        from backend.terminal.sessions import get_registry

        cfg = get_config()
        if cfg.auth_enabled and not validate_session_cookie(cade_session or "", cfg):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        registry = get_registry()
        sessions = describe_sessions(registry, cfg.cli_agent.adapter_id)
        if screens:
            await attach_screens(registry, sessions)
        import asyncio

        saved = await asyncio.to_thread(describe_saved, registry)
        return JSONResponse({"sessions": sessions, "saved": saved})

    # The phone's queue answers and replies over HTTP rather than its
    # sockets: a phone's sockets die while it sleeps and take seconds to come
    # back once it wakes, and a request made then would wait on them.

    @app.get("/api/sessions/{session_id}/file")
    async def session_file(
        session_id: str, path: str, cade_session: str | None = Cookie(default=None),
    ) -> JSONResponse:
        """Preview a conversation link even when the phone has no tab on its project."""
        import asyncio

        cfg = get_config()
        if cfg.auth_enabled and not validate_session_cookie(cade_session or "", cfg):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        session = get_registry().get(session_id)
        if session is None:
            return JSONResponse({"error": "No such session"}, status_code=404)
        try:
            payload = await asyncio.to_thread(read_file_payload, session.project_path, path)
        except (FileError, OSError, ValueError):
            return JSONResponse({"error": "File unavailable in this project"}, status_code=404)
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @app.get("/api/sessions/{session_id}/messages")
    async def session_messages(
        session_id: str,
        before: int | None = None,
        limit: int | None = None,
        cade_session: str | None = Cookie(default=None),
    ) -> JSONResponse:
        """A page of a session's conversation from its agent's transcript, oldest first.

        Ends just before index `before`, or at the latest message.
        """
        import asyncio

        from backend.terminal.sessions import get_registry
        from backend.terminal.transcript import (
            DEFAULT_PAGE,
            page,
            pending_questions,
            read_messages,
            session_transcript,
        )

        cfg = get_config()
        if cfg.auth_enabled and not validate_session_cookie(cade_session or "", cfg):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        session = get_registry().get(session_id)
        if session is None:
            return JSONResponse({"error": "No such session"}, status_code=404)
        # The agent may have left the conversation the session last recorded
        # (/clear, /resume) without a hook to say so.
        await asyncio.to_thread(get_registry().note_conversation, session)
        where = await asyncio.to_thread(session_transcript, session, get_registry().sessions())
        # Reading a long transcript is file work; keep it off the event loop.
        messages = await asyncio.to_thread(read_messages, *where) if where else []
        start, chunk = page(
            messages,
            before,
            limit if limit is not None and 0 < limit <= 200 else DEFAULT_PAGE,
        )
        extra = {}
        if before is None and where and where[1] == "codex":
            from backend.protocol import SessionKey

            # A transcript can outlive the actual queue. Check the live terminal
            # even when its title says working and the listing omits its screen.
            terminal = session.get_terminal(SessionKey.CLAUDE)
            queued = []
            if terminal and not terminal.exited and any(m.questions for m in reversed(messages)):
                queued = pending_questions(messages, await terminal.screen.lines(terminal))
            extra["queuedQuestions"] = queued
        return JSONResponse({
            "sessionId": session.id,
            "messages": [m.to_dict() for m in chunk],
            **extra,
            "start": start,
            "total": len(messages),
            "attentionAt": session.attention_at,
        })

    @app.post("/api/sessions/{session_id}/reply")
    async def reply_session(
        session_id: str,
        body: ReplyRequest,
        cade_session: str | None = Cookie(default=None),
    ) -> JSONResponse:
        """Type a reply into any session's agent, whether or not a tab is on it."""
        from backend.terminal.reply import reply_to_session
        from backend.terminal.sessions import get_registry

        cfg = get_config()
        if cfg.auth_enabled and not validate_session_cookie(cade_session or "", cfg):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        reason = await reply_to_session(get_registry().get(session_id), body.text, body.question)
        logger.info(
            "Reply to session %s (%d chars): %s", session_id, len(body.text), reason or "typed in"
        )
        return JSONResponse({"ok": reason is None, "reason": reason})

    @app.post("/api/sessions/{session_id}/answer")
    async def answer_session_dialog(
        session_id: str,
        body: AnswerRequest,
        cade_session: str | None = Cookie(default=None),
    ) -> JSONResponse:
        """Pick an option of the dialog a session's agent waits on, by its key."""
        from backend.terminal.reply import answer_session
        from backend.terminal.sessions import get_registry

        cfg = get_config()
        if cfg.auth_enabled and not validate_session_cookie(cade_session or "", cfg):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        reason = await answer_session(get_registry().get(session_id), body.key, body.label)
        logger.info(
            "Answer to session %s (%s. %s): %s",
            session_id, body.key, body.label, reason or "typed in",
        )
        return JSONResponse({"ok": reason is None, "reason": reason})

    @app.delete("/api/sessions/{session_id}")
    async def end_session(
        session_id: str,
        cade_session: str | None = Cookie(default=None),
    ) -> JSONResponse:
        """End a session, whether or not tabs are open on it.

        The phone ends sessions the desktop has open. Every attached tab is
        told the session has ended so it closes: left open, it would make the
        session again under the same id on its next reconnect.
        """
        cfg = get_config()
        if cfg.auth_enabled and not validate_session_cookie(cade_session or "", cfg):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        registry = get_registry()
        session = registry.get(session_id)
        if session is None:
            return JSONResponse({"error": "No such session"}, status_code=404)
        frame = {"type": MessageType.SESSION_ENDED, "sessionId": session_id}
        for ws in list(session.connected_clients):
            try:
                await ws.send_json(frame)
            except Exception:  # noqa: BLE001 — a dead tab has nothing left to close
                pass
        logger.info("Session %s ended by request (%d tabs told to close)", session_id, len(session.connected_clients))
        await registry.remove(session_id)
        return JSONResponse({"status": "ended"})

    @app.get("/api/projects")
    async def get_projects(
        cade_session: str | None = Cookie(default=None),
    ) -> JSONResponse:
        """Projects under the main working folder, most recently worked on
        first, and the agents a new tab can run."""
        from backend.projects import list_projects
        from backend.terminal.session_agents import selectable_agents

        cfg = get_config()
        if cfg.auth_enabled and not validate_session_cookie(cade_session or "", cfg):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return JSONResponse({
            "root": str(cfg.projects_root),
            "projects": list_projects(cfg.projects_root),
            "agents": selectable_agents(cfg.cli_agent),
        })

    @app.get("/api/projects/handoffs")
    async def get_project_handoffs(
        path: str,
        cade_session: str | None = Cookie(default=None),
    ) -> JSONResponse:
        """A project's handoff briefs, most recently edited first."""
        from backend.projects import list_handoffs

        cfg = get_config()
        if cfg.auth_enabled and not validate_session_cookie(cade_session or "", cfg):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        project = Path(path).expanduser().resolve()
        return JSONResponse({"path": str(project), "handoffs": list_handoffs(project)})

    @app.get("/api/board")
    async def get_board(
        path: str,
        fresh: bool = False,
        quick: bool = False,
        cade_session: str | None = Cookie(default=None),
    ) -> JSONResponse:
        """A project's streams of work: tickets from its board file joined to
        handoffs, worktrees and pull requests. Read-only (see backend/board.py).

        `quick` answers at once with what is to hand; the caller then asks
        again without it for the full board."""
        from backend.board import board
        from backend.board import quick as quick_board

        cfg = get_config()
        if cfg.auth_enabled and not validate_session_cookie(cade_session or "", cfg):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        project = Path(path).expanduser().resolve()
        if not project.is_dir():
            return JSONResponse({"error": "No such folder"}, status_code=404)
        if quick:
            return JSONResponse(await quick_board(project))
        return JSONResponse(await board(project, fresh=fresh))

    @app.get("/api/tab-groups")
    async def get_tab_groups(
        cade_session: str | None = Cookie(default=None),
    ) -> JSONResponse:
        """Tab group definitions: name, colour and auto-add folders."""
        from backend.terminal.tab_groups import get_tab_group_store

        cfg = get_config()
        if cfg.auth_enabled and not validate_session_cookie(cade_session or "", cfg):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        groups = get_tab_group_store().load()
        return JSONResponse({"groups": [g.to_dict() for g in groups]})

    @app.put("/api/tab-groups")
    async def put_tab_groups(
        body: TabGroupsRequest,
        cade_session: str | None = Cookie(default=None),
    ) -> JSONResponse:
        """Replace the tab group definitions with the list given."""
        from backend.terminal.tab_groups import get_tab_group_store, parse_groups

        cfg = get_config()
        if cfg.auth_enabled and not validate_session_cookie(cade_session or "", cfg):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        groups = parse_groups(body.groups)
        get_tab_group_store().save(groups)
        return JSONResponse({"groups": [g.to_dict() for g in groups]})

    # --- In-place upgrade (backend.upgrade) ---

    def _upgrade_authorised(cade_session: str | None, authorization: str | None) -> bool:
        cfg = get_config()
        if not cfg.auth_enabled:
            return True
        if validate_session_cookie(cade_session or "", cfg):
            return True
        bearer = (authorization or "").removeprefix("Bearer ").strip()
        return validate_token(bearer, cfg)

    @app.get("/api/upgrade")
    async def upgrade_status(
        cade_session: str | None = Cookie(default=None),
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        """Whether an upgrade is pending, and the running build's id."""
        if not _upgrade_authorised(cade_session, authorization):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return JSONResponse(upgrade_mod.get_coordinator().status.to_dict())

    @app.post("/api/upgrade")
    async def upgrade_request(
        request: Request,
        cade_session: str | None = Cookie(default=None),
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        """Queue an in-place upgrade to the installed binary.

        Body (optional JSON): ``executable`` to exec instead of our own
        path, ``now`` to skip waiting for idle. Sessions survive: the
        process execs the new build with its PTYs inherited.
        """
        if not _upgrade_authorised(cade_session, authorization):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        try:
            status = await upgrade_mod.get_coordinator().request(
                body.get("executable"), now=bool(body.get("now", False)),
            )
        except upgrade_mod.UpgradeError as e:
            return JSONResponse({"error": str(e)}, status_code=409)
        return JSONResponse(status.to_dict())

    @app.delete("/api/upgrade")
    async def upgrade_cancel(
        cade_session: str | None = Cookie(default=None),
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        if not _upgrade_authorised(cade_session, authorization):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return JSONResponse(upgrade_mod.get_coordinator().cancel().to_dict())

    # --- Orchestrator API ---

    @app.post("/api/orchestrator/spawn")
    async def orchestrator_spawn(request: Request, body: SpawnAgentRequest) -> JSONResponse:
        """Spawn an orchestrator agent."""
        from backend.orchestrator.manager import get_orchestrator_manager
        from backend.orchestrator.models import AgentSpec

        connection_id = request.headers.get("X-Connection-Id", "")
        manager = get_orchestrator_manager()
        spec = AgentSpec(name=body.name, task=body.task, mode=body.mode)
        record = await manager.spawn_agent(spec, connection_id=connection_id)
        return JSONResponse({
            "agent_id": record.agent_id,
            "name": record.name,
            "state": record.state.value,
        })

    @app.get("/api/orchestrator/status/{agent_id}")
    async def orchestrator_status(agent_id: str) -> JSONResponse:
        """Get agent status."""
        from backend.orchestrator.manager import get_orchestrator_manager

        manager = get_orchestrator_manager()
        status = manager.get_status(agent_id)
        if status is None:
            return JSONResponse({"error": "Agent not found"}, status_code=404)
        return JSONResponse(status)

    @app.get("/api/orchestrator/report/{agent_id}")
    async def orchestrator_report(agent_id: str) -> JSONResponse:
        """Get agent report."""
        from backend.orchestrator.manager import get_orchestrator_manager

        manager = get_orchestrator_manager()
        report = manager.get_report(agent_id)
        if report is None:
            return JSONResponse({"error": "Agent not found"}, status_code=404)
        return JSONResponse(report)

    @app.get("/api/orchestrator/agents")
    async def orchestrator_list() -> JSONResponse:
        """List all agents."""
        from backend.orchestrator.manager import get_orchestrator_manager

        manager = get_orchestrator_manager()
        return JSONResponse(manager.list_agents())

    @app.post("/api/orchestrator/approve/{agent_id}")
    async def orchestrator_approve(agent_id: str) -> JSONResponse:
        """Approve a pending agent to start execution."""
        from backend.orchestrator.manager import get_orchestrator_manager

        manager = get_orchestrator_manager()
        ok = await manager.approve_agent(agent_id)
        if not ok:
            return JSONResponse({"error": "Agent not found or not pending"}, status_code=400)
        return JSONResponse({"status": "approved"})

    @app.post("/api/orchestrator/reject/{agent_id}")
    async def orchestrator_reject(agent_id: str) -> JSONResponse:
        """Reject a pending agent."""
        from backend.orchestrator.manager import get_orchestrator_manager

        manager = get_orchestrator_manager()
        ok = await manager.reject_agent(agent_id)
        if not ok:
            return JSONResponse({"error": "Agent not found or not pending"}, status_code=400)
        return JSONResponse({"status": "rejected"})

    @app.post("/api/orchestrator/spawn-and-wait")
    async def orchestrator_spawn_and_wait(request: Request, body: SpawnAgentRequest) -> JSONResponse:
        """Spawn an agent and block until its full lifecycle completes."""
        from backend.orchestrator.manager import get_orchestrator_manager
        from backend.orchestrator.models import AgentSpec
        from backend.permissions.manager import get_permission_manager

        connection_id = request.headers.get("X-Connection-Id", "")
        manager = get_orchestrator_manager()
        spec = AgentSpec(name=body.name, task=body.task, mode=body.mode)
        record = await manager.spawn_agent(spec, connection_id=connection_id)
        pm = get_permission_manager()
        if pm.get_cli_autonomous(connection_id) or pm.get_allow_subagents(connection_id):
            await manager.approve_agent(record.agent_id)
        result = await manager.await_completion(record.agent_id, timeout=3600.0)
        return JSONResponse(result)

    @app.post("/api/orchestrator/approve-report/{agent_id}")
    async def orchestrator_approve_report(agent_id: str) -> JSONResponse:
        """Approve an agent's report."""
        from backend.orchestrator.manager import get_orchestrator_manager

        manager = get_orchestrator_manager()
        ok = await manager.approve_report(agent_id)
        if not ok:
            return JSONResponse({"error": "Agent not found or not in review"}, status_code=400)
        return JSONResponse({"status": "approved"})

    @app.post("/api/orchestrator/reject-report/{agent_id}")
    async def orchestrator_reject_report(agent_id: str) -> JSONResponse:
        """Reject an agent's report."""
        from backend.orchestrator.manager import get_orchestrator_manager

        manager = get_orchestrator_manager()
        ok = await manager.reject_report(agent_id)
        if not ok:
            return JSONResponse({"error": "Agent not found or not in review"}, status_code=400)
        return JSONResponse({"status": "rejected"})

    @app.post("/api/orchestrator/message/{agent_id}")
    async def orchestrator_message_agent(agent_id: str, body: AgentMessageRequest) -> JSONResponse:
        """Send a steering message to a running worker agent."""
        from backend.orchestrator.manager import get_orchestrator_manager

        manager = get_orchestrator_manager()
        ok = await manager.send_message_to_agent(agent_id, body.message)
        if not ok:
            return JSONResponse({"error": "Agent not running or not available"}, status_code=400)
        return JSONResponse({"status": "ok"})

    @app.post("/api/permissions/approve/{request_id}")
    async def permission_approve(request_id: str) -> JSONResponse:
        """Approve a pending permission request."""
        from backend.permissions.manager import get_permission_manager
        ok = await get_permission_manager().approve(request_id)
        if not ok:
            return JSONResponse({"error": "Request not found"}, status_code=400)
        return JSONResponse({"status": "approved"})

    @app.post("/api/permissions/deny/{request_id}")
    async def permission_deny(request_id: str) -> JSONResponse:
        """Deny a pending permission request."""
        from backend.permissions.manager import get_permission_manager
        ok = await get_permission_manager().deny(request_id)
        if not ok:
            return JSONResponse({"error": "Request not found"}, status_code=400)
        return JSONResponse({"status": "denied"})

    @app.post("/api/permissions/accept-edits")
    async def set_accept_edits(request: Request, body: AcceptEditsRequest) -> JSONResponse:
        """Toggle accept-edits (alias for allow_write)."""
        from backend.permissions.manager import get_permission_manager
        connection_id = request.headers.get("X-Connection-Id", "")
        get_permission_manager().set_accept_edits(body.enabled, connection_id=connection_id)
        return JSONResponse({"acceptEdits": body.enabled})

    @app.post("/api/permissions/set")
    async def set_permission(request: Request, body: SetPermissionRequest) -> JSONResponse:
        """Set a named permission toggle."""
        from backend.permissions.manager import get_permission_manager
        connection_id = request.headers.get("X-Connection-Id", "")
        pm = get_permission_manager()
        ok = pm.set_permission(body.name, body.value, connection_id=connection_id)
        if not ok:
            return JSONResponse({"error": f"Unknown permission: {body.name}"}, status_code=400)
        return JSONResponse(pm.get_permissions(connection_id=connection_id))

    @app.get("/api/permissions/state")
    async def get_permissions_state(request: Request) -> JSONResponse:
        """Return current permission state."""
        from backend.permissions.manager import get_permission_manager
        connection_id = request.headers.get("X-Connection-Id", "")
        perms = get_permission_manager()
        return JSONResponse({
            "mode": perms.get_mode(connection_id),
            **perms.get_permissions(connection_id),
        })

    # --- MCP OAuth API ---

    @app.post("/api/mcp/oauth/start")
    async def mcp_oauth_start(
        body: MCPOAuthStartRequest,
        request: Request,
        cade_session: str | None = Cookie(default=None),
    ) -> JSONResponse:
        """Begin an OAuth flow for a named MCP server. Returns the authorize URL."""
        from backend import mcp_oauth as _oauth
        cfg = get_config()
        if cfg.auth_enabled and not validate_session_cookie(cade_session or "", cfg):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        # Browser-reachable backend origin. Use the request's scheme+host so it
        # works whether CADE is local, remote with reverse proxy, or in dev.
        scheme = request.headers.get("x-forwarded-proto", "http")
        host = request.headers.get("x-forwarded-host") or request.headers.get("host") or f"{cfg.host}:{cfg.port}"
        backend_origin = f"{scheme}://{host}{cfg.root_path}"
        try:
            auth_url, request_id = await _oauth.start_flow(
                body.server, body.serverUrl, backend_origin,
            )
        except Exception as e:
            logger.exception("MCP OAuth start failed")
            return JSONResponse({"error": str(e)}, status_code=500)
        return JSONResponse({"authUrl": auth_url, "requestId": request_id})

    @app.get("/api/mcp/oauth/callback")
    async def mcp_oauth_callback(state: str = "", code: str = "", error: str = "") -> HTMLResponse:
        """Receive the OAuth redirect, exchange code for tokens, persist them."""
        from backend import mcp_oauth as _oauth
        if error:
            body = (
                f"<h1>Authentication failed</h1>"
                f"<p>{error}</p>"
                f"<p>You can close this window.</p>"
            )
            return HTMLResponse(content=body, status_code=400)
        if not state or not code:
            return HTMLResponse(
                content="<h1>Missing state/code</h1><p>Bad callback URL.</p>",
                status_code=400,
            )
        try:
            entry = await _oauth.complete_flow(state, code)
        except Exception as e:
            logger.exception("MCP OAuth callback failed")
            return HTMLResponse(
                content=f"<h1>Authentication failed</h1><pre>{e}</pre>",
                status_code=500,
            )
        await _oauth.broadcast_status_change(entry["serverName"])
        body = (
            "<!DOCTYPE html><html><body style='font-family:monospace;padding:32px'>"
            f"<h1>{entry['serverName']} authenticated ✓</h1>"
            "<p>You can close this window and return to CADE — tools are now live.</p>"
            "<script>setTimeout(()=>window.close(),2000)</script>"
            "</body></html>"
        )
        return HTMLResponse(content=body)

    # --- Project config API ---

    @app.get("/api/project/filters")
    async def get_project_filters(project: str) -> JSONResponse:
        """Read .cade/hook-filters.json for the given project directory."""
        import json as _json
        project_path = Path(project).expanduser().resolve()
        filters_file = project_path / ".cade" / "hook-filters.json"
        if not filters_file.exists():
            return JSONResponse({"include": [], "exclude": []})
        try:
            data = _json.loads(filters_file.read_text(encoding="utf-8"))
            return JSONResponse({
                "include": data.get("include", []),
                "exclude": data.get("exclude", []),
            })
        except Exception as e:
            return JSONResponse({"error": str(e), "include": [], "exclude": []}, status_code=500)

    @app.post("/api/project/filters")
    async def set_project_filters(body: ProjectFiltersRequest) -> JSONResponse:
        """Write .cade/hook-filters.json for the given project directory."""
        import json as _json
        project_path = Path(body.project).expanduser().resolve()
        cade_dir = project_path / ".cade"
        filters_file = cade_dir / "hook-filters.json"
        try:
            cade_dir.mkdir(parents=True, exist_ok=True)
            data: dict = {}
            if body.include:
                data["include"] = body.include
            if body.exclude:
                data["exclude"] = body.exclude
            filters_file.write_text(_json.dumps(data, indent=2), encoding="utf-8")
            return JSONResponse({"success": True})
        except Exception as e:
            return JSONResponse({"error": str(e)}, status_code=500)

    # --- Memory API (proxies `nkrdn memory search`) ---

    @app.post("/api/memory/search")
    async def memory_search(body: MemorySearchRequest) -> JSONResponse:
        """Run `nkrdn memory search` against a project's graph and return results.

        Defaults to --direct so we don't fork a nested LLM call inside an
        already-LLM-driven session. Agents that want the iterative retriever
        pass direct=false.
        """
        import asyncio as _asyncio
        import json as _json

        from backend.nkrdn_service import _NKRDN_BIN

        if _NKRDN_BIN is None:
            return JSONResponse(
                {"error": "nkrdn CLI not available on PATH"},
                status_code=503,
            )

        project_path = Path(body.project).expanduser().resolve()
        if not project_path.is_dir():
            return JSONResponse(
                {"error": f"project path is not a directory: {project_path}"},
                status_code=400,
            )

        cmd = [_NKRDN_BIN, "memory", "search", body.query, "--json",
               "--limit", str(body.limit)]
        if body.uri:
            cmd += ["--uri", body.uri]
        if body.direct:
            cmd.append("--direct")

        try:
            proc = await _asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(project_path),
                stdout=_asyncio.subprocess.PIPE,
                stderr=_asyncio.subprocess.PIPE,
            )
            stdout_b, stderr_b = await _asyncio.wait_for(proc.communicate(), timeout=30.0)
        except _asyncio.TimeoutError:
            return JSONResponse({"error": "nkrdn memory search timed out"}, status_code=504)

        if proc.returncode != 0:
            return JSONResponse(
                {
                    "error": "nkrdn memory search failed",
                    "exit_code": proc.returncode,
                    "stderr": stderr_b.decode("utf-8", errors="replace").strip(),
                },
                status_code=502,
            )

        try:
            payload = _json.loads(stdout_b.decode("utf-8"))
        except _json.JSONDecodeError as exc:
            return JSONResponse(
                {"error": f"could not parse nkrdn output: {exc}",
                 "raw": stdout_b.decode("utf-8", errors="replace")[:500]},
                status_code=502,
            )

        return JSONResponse(payload)

    @app.post("/api/memory/graph")
    async def memory_graph(body: MemoryGraphRequest) -> JSONResponse:
        """Build and return the NkrdnGraphMessage for a project.

        Reads .nkrdn/graph.ttl and .nkrdn/knowledge_base.db directly — no CLI
        subprocess needed. Returns an empty-but-valid message if graph data
        doesn't exist yet.
        """
        import asyncio as _asyncio

        project_path = Path(body.project).expanduser().resolve()
        if not project_path.is_dir():
            return JSONResponse(
                {"error": f"project path is not a directory: {project_path}"},
                status_code=400,
            )

        try:
            from backend.memory.api import build_graph_message
            payload = await _asyncio.to_thread(build_graph_message, project_path)
        except Exception as exc:
            import traceback
            return JSONResponse(
                {"error": str(exc), "traceback": traceback.format_exc()},
                status_code=500,
            )

        return JSONResponse(payload)

    @app.post("/api/memory/archive")
    async def memory_archive(body: MemoryArchiveRequest) -> JSONResponse:
        """Archive a memory entry via `nkrdn memory retire <uri>`."""
        import asyncio as _asyncio

        from backend.nkrdn_service import _NKRDN_BIN

        if _NKRDN_BIN is None:
            return JSONResponse({"error": "nkrdn CLI not available"}, status_code=503)

        project_path = Path(body.project).expanduser().resolve()
        if not project_path.is_dir():
            return JSONResponse({"error": f"not a directory: {project_path}"}, status_code=400)

        try:
            proc = await _asyncio.create_subprocess_exec(
                _NKRDN_BIN, "memory", "retire", body.uri,
                cwd=str(project_path),
                stdout=_asyncio.subprocess.PIPE,
                stderr=_asyncio.subprocess.PIPE,
            )
            _, stderr_b = await _asyncio.wait_for(proc.communicate(), timeout=10.0)
        except _asyncio.TimeoutError:
            return JSONResponse({"error": "nkrdn retire timed out"}, status_code=504)

        if proc.returncode != 0:
            return JSONResponse(
                {"error": "retire failed", "stderr": stderr_b.decode(errors="replace").strip()},
                status_code=502,
            )
        return JSONResponse({"ok": True})

    @app.post("/api/memory/retarget")
    async def memory_retarget(body: MemoryRetargetRequest) -> JSONResponse:
        """Update a memory's applies_to to point at a new symbol name."""
        import asyncio as _asyncio

        project_path = Path(body.project).expanduser().resolve()
        if not project_path.is_dir():
            return JSONResponse({"error": f"not a directory: {project_path}"}, status_code=400)

        try:
            from backend.memory.api import retarget_memory
            await _asyncio.to_thread(retarget_memory, project_path, body.uri, body.target_name)
        except FileNotFoundError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)

        return JSONResponse({"ok": True})

    # --- UI Tools API (called by MCP tools) ---

    @app.post("/api/ui/view-file")
    async def ui_view_file(request: Request, body: ViewFileRequest) -> JSONResponse:
        """Open a project-relative file in the calling session's viewer."""
        message = {"type": MessageType.VIEW_FILE, "path": body.path}
        connection_id = request.headers.get("X-Connection-Id", "")
        if not connection_id and not body.cwd:
            # A caller that identifies neither its tab nor its project (a
            # script hitting the API directly) cannot be routed.
            await _send_to_connections(get_connection_registry().get_all_connections(), message)
        elif not await _send_to_caller_tabs(connection_id, body.cwd, message):
            return JSONResponse({"error": _NO_TAB_ERROR}, status_code=409)
        return JSONResponse({"status": "ok", "path": body.path})

    @app.post("/api/ui/show-html")
    async def ui_show_html(request: Request, body: ShowHtmlRequest) -> JSONResponse:
        """Save an agent-drawn page into the project and open it in the viewer."""
        from backend.ui_canvas import CanvasError, write_canvas

        connection_id = request.headers.get("X-Connection-Id", "")
        project_root = _caller_project_root(connection_id, body.cwd)
        if project_root is None:
            return JSONResponse({"error": _NO_TAB_ERROR}, status_code=409)
        try:
            relative_path = write_canvas(project_root, body.name, body.html)
        except CanvasError as e:
            return JSONResponse({"error": str(e)}, status_code=400)

        await _send_to_caller_tabs(
            connection_id, body.cwd, {"type": MessageType.VIEW_FILE, "path": relative_path},
        )
        return JSONResponse({"status": "ok", "path": relative_path})

    @app.post("/api/ui/push-panel")
    async def ui_push_panel(body: PushPanelRequest) -> JSONResponse:
        """Push a dashboard panel to all connected clients."""
        from backend.connection_registry import get_connection_registry
        registry = get_connection_registry()
        for ws_conn in registry.get_all_connections():
            try:
                await ws_conn.send_json({
                    "type": "dashboard-push-panel",
                    "panel": {
                        "id": body.id,
                        "title": body.title,
                        "component": body.component,
                    },
                    "data": body.data,
                })
            except Exception:
                pass
        return JSONResponse({"status": "ok", "panelId": body.id})

    @app.post("/api/ui/stream-event")
    async def ui_stream_event(body: StreamEventRequest) -> JSONResponse:
        """Append an event to a stream-typed dashboard data source.

        The dashboard config declares a source with ``type: stream`` and
        a ``channel:`` name. Anything POSTed here with a matching channel
        becomes a new row appended to that source's data on the client.
        Components see new rows the same way they'd see polled data.
        """
        from backend.connection_registry import get_connection_registry
        registry = get_connection_registry()
        for ws_conn in registry.get_all_connections():
            try:
                await ws_conn.send_json({
                    "type": "dashboard-stream-event",
                    "channel": body.channel,
                    "event": body.event,
                })
            except Exception:
                pass
        return JSONResponse({"status": "ok", "channel": body.channel})

    class FixDiagramRequest(BaseModel):
        code: str
        format: str
        error: str

    @app.post("/api/fix-diagram")
    async def fix_diagram(body: FixDiagramRequest) -> JSONResponse:
        """Use the configured adaptive provider to fix a broken diagram."""
        from core.backend.providers.config import get_providers_config
        from core.backend.providers.types import ChatMessage
        from backend.providers.registry import ProviderRegistry

        prompt = (
            f"Fix the following broken {body.format} diagram. "
            f"Return ONLY the corrected diagram code with no explanation, "
            f"no markdown fences, no preamble.\n\n"
            f"Error: {body.error}\n\n"
            f"Broken code:\n{body.code}"
        )
        try:
            providers_config = get_providers_config()
            registry = ProviderRegistry.from_config(providers_config)
            provider = registry.get_default()
            if provider is None:
                return JSONResponse({"error": "No provider configured"}, status_code=503)

            from core.backend.providers.types import TextDelta
            text_chunks: list[str] = []
            async for event in provider.stream_chat([ChatMessage(role="user", content=prompt)]):
                if isinstance(event, TextDelta):
                    text_chunks.append(event.content)

            fixed = "".join(text_chunks).strip()
            # Strip markdown fences if the model added them anyway
            if fixed.startswith("```"):
                lines = fixed.split("\n")
                fixed = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])
            return JSONResponse({"code": fixed})
        except Exception as e:
            logger.error("fix-diagram failed: %s", e)
            return JSONResponse({"error": str(e)}, status_code=500)

    @app.post("/api/ui/notify")
    async def ui_notify(body: NotifyRequest) -> JSONResponse:
        """Send a notification to all connected clients."""
        from backend.connection_registry import get_connection_registry
        registry = get_connection_registry()
        for ws_conn in registry.get_all_connections():
            try:
                await ws_conn.send_json({
                    "type": "notification",
                    "message": body.message,
                    "style": body.style,
                })
            except Exception:
                pass
        return JSONResponse({"status": "ok"})

    # --- Frontend serving ---

    @app.middleware("http")
    async def frontend_cache_headers(request: Request, call_next):
        """Keep the entry points fresh and the hashed assets cacheable.

        Without a Cache-Control header a browser keeps index.html by
        heuristic (a tenth of its age), so a phone can show a build from
        weeks ago long after a reinstall. Assets carry a content hash in
        their name, so those are safe to cache for good.
        """
        response = await call_next(request)
        path = request.url.path
        if "Cache-Control" in response.headers:
            return response
        if "/assets/" in path:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif (
            path.endswith(("/", "/index.html", "/sw.js", "/manifest.webmanifest"))
            or path.startswith(f"{get_config().root_path}/api/")
        ):
            response.headers["Cache-Control"] = "no-cache"
        return response

    if FRONTEND_DIST.exists():
        @app.get("/")
        async def serve_index(
            cade_session: str | None = Cookie(default=None),
        ) -> Response:
            """Serve index.html, or redirect to login if auth required."""
            cfg = get_config()
            if cfg.auth_enabled and not validate_session_cookie(cade_session or "", cfg):
                return RedirectResponse(url=f"{cfg.root_path}/login", status_code=302)
            return FileResponse(FRONTEND_DIST / "index.html")

        app.mount(
            "/",
            StaticFiles(directory=FRONTEND_DIST, html=True),
            name="static",
        )
    else:
        @app.get("/")
        async def no_frontend() -> dict:
            """Return message when frontend is not built."""
            return {
                "message": "Frontend not built. Run 'npm run build' in the frontend directory.",
                "status": "ok",
            }

    return app


def parse_args() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="CADE - Unified terminal environment",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )

    parser.add_argument(
        "--version",
        action="store_true",
        help="Print the version and build id, then exit",
    )

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # Serve command (default)
    serve_parser = subparsers.add_parser(
        "serve",
        help="Start the CADE server (default)",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    serve_parser.add_argument(
        "-p", "--port",
        type=int,
        default=None,
        help="Server port (default: 3000, or CADE_PORT env var)",
    )
    serve_parser.add_argument(
        "-H", "--host",
        type=str,
        default=None,
        help="Server host (default: localhost, or CADE_HOST env var)",
    )
    serve_parser.add_argument(
        "-d", "--dir",
        type=str,
        default=None,
        dest="working_dir",
        help="Working directory (default: current directory)",
    )
    serve_parser.add_argument(
        "-c", "--command",
        type=str,
        default=None,
        dest="shell_command",
        help="Shell command to run (default: claude)",
    )
    serve_parser.add_argument(
        "--no-claude",
        action="store_true",
        help="Don't auto-start claude in shell",
    )
    serve_parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Don't open browser automatically",
    )
    serve_parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug mode",
    )
    serve_parser.add_argument(
        "--dummy",
        action="store_true",
        help="Show fake Claude UI for development",
    )
    # Set by backend.upgrade when this image replaces the previous one.
    serve_parser.add_argument(
        upgrade_mod.RESUME_FLAG,
        dest="resume_handoff",
        type=str,
        default=None,
        help=argparse.SUPPRESS,
    )

    # Upgrade command: ask the running backend to exec the installed build
    upgrade_parser = subparsers.add_parser(
        "upgrade",
        help="Switch the running backend to the installed build without ending its sessions",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    upgrade_parser.add_argument(
        "--exe",
        type=str,
        default=None,
        help="Binary to switch to (default: the running backend's own path)",
    )
    upgrade_parser.add_argument(
        "--now",
        action="store_true",
        help="Do not wait for chat responses to finish",
    )
    upgrade_parser.add_argument(
        "--status",
        action="store_true",
        help="Show the upgrade state and exit",
    )
    upgrade_parser.add_argument("--port", type=int, default=None, help="Backend port (default: ~/.cade/port)")
    upgrade_parser.add_argument("--host", type=str, default=None, help="Backend host (default: ~/.cade/host)")

    # View command
    view_parser = subparsers.add_parser(
        "view",
        help="Send a file to the viewer",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    view_parser.add_argument(
        "path",
        type=str,
        help="Path to the file to view",
    )
    view_parser.add_argument(
        "-p", "--port",
        type=int,
        default=None,
        help="Server port (default: 3000, or CADE_PORT env var)",
    )
    view_parser.add_argument(
        "-H", "--host",
        type=str,
        default=None,
        help="Server host (default: localhost, or CADE_HOST env var)",
    )

    # Setup-hook command
    setup_hook_parser = subparsers.add_parser(
        "setup-hook",
        help="Configure Claude Code hook for plan file viewing",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    setup_hook_parser.add_argument(
        "--all-files",
        action="store_true",
        help="View all file edits, not just plan files",
    )
    setup_hook_parser.add_argument(
        "-p", "--port",
        type=int,
        default=3001,
        help="CADE server port for the hook",
    )
    setup_hook_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be changed without modifying settings",
    )

    # mcp-server command
    mcp_server_parser = subparsers.add_parser(
        "mcp-server",
        help="Run a CADE MCP server over stdio (used by Claude Code)",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    mcp_server_parser.add_argument(
        "--type",
        choices=["orchestrator"],
        default="orchestrator",
        help="Which MCP server to run",
    )

    return parser.parse_args()


def setup_logging(debug: bool = False) -> None:
    """Configure logging to console and rotating log file.

    Log file: ~/.cade/logs/cade.log (5 MB max, 3 backups).
    """
    from logging.handlers import RotatingFileHandler

    level = logging.DEBUG if debug else logging.INFO
    fmt = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"

    handlers: list[logging.Handler] = [logging.StreamHandler()]

    log_dir = Path.home() / ".cade" / "logs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_dir / "cade.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setFormatter(logging.Formatter(fmt))
        handlers.append(file_handler)
    except OSError:
        pass  # Fall back to console-only if directory creation fails

    logging.basicConfig(level=level, format=fmt, handlers=handlers)

    # watchfiles logs a DEBUG line per watcher every few seconds while
    # nothing changes. The desktop app always runs with --debug, and that
    # chatter filled the 5 MB log in hours, rotating real history away.
    logging.getLogger("watchfiles").setLevel(logging.WARNING)
    if not debug:
        logging.getLogger("uvicorn").setLevel(logging.WARNING)


def run_serve(args: argparse.Namespace) -> None:
    """Run the server."""
    config = Config.from_env()
    config = config.update_from_args(
        port=getattr(args, "port", None),
        host=getattr(args, "host", None),
        working_dir=getattr(args, "working_dir", None),
        shell_command=getattr(args, "shell_command", None),
        auto_start_claude=not args.no_claude if getattr(args, "no_claude", False) else None,
        auto_open_browser=not args.no_browser if getattr(args, "no_browser", False) else None,
        debug=args.debug if getattr(args, "debug", False) else None,
        dummy_mode=args.dummy if getattr(args, "dummy", False) else None,
    )
    set_config(config)

    setup_logging(config.debug)

    # The listening socket is ours, not uvicorn's, so an in-place upgrade can
    # hand it to the next image and tabs reconnect to the same port.
    upgrade_mod.set_serve_argv(sys.argv[1:])
    listener = None
    resume_path = getattr(args, "resume_handoff", None)
    if resume_path:
        try:
            manifest = upgrade_mod.read_manifest(Path(resume_path))
        except upgrade_mod.UpgradeError as e:
            logger.error("Ignoring upgrade handoff: %s", e)
        else:
            upgrade_mod.set_pending_manifest(manifest)
            listener = upgrade_mod.adopt_listener(manifest)
    if listener is None:
        listener = upgrade_mod.bind_listener(config.host, config.port)
    upgrade_mod.set_listener(listener)

    app = create_app(config)

    server = uvicorn.Server(uvicorn.Config(
        app,
        host=config.host,
        port=config.port,
        log_level="debug" if config.debug else "warning",
        ws_ping_interval=30,
        ws_ping_timeout=60,
    ))
    try:
        server.run(sockets=[listener])
    except KeyboardInterrupt:
        logger.info("Interrupted by user")
        sys.exit(0)


def run_upgrade(args: argparse.Namespace) -> None:
    """Ask the running backend to upgrade itself in place."""
    import json
    import urllib.error
    import urllib.request

    cade_dir = Path.home() / ".cade"

    def _discovered(name: str, default: str) -> str:
        try:
            return (cade_dir / name).read_text(encoding="utf-8").strip() or default
        except OSError:
            return default

    host = args.host or _discovered("host", "localhost")
    port = args.port or int(_discovered("port", str(Config.from_env().port)))
    url = f"http://{host}:{port}/api/upgrade"
    headers = {"Content-Type": "application/json"}
    token = os.environ.get("CADE_AUTH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"

    if args.status:
        req = urllib.request.Request(url, headers=headers, method="GET")
    else:
        payload: dict = {"now": bool(args.now)}
        if args.exe:
            payload["executable"] = os.path.abspath(args.exe)
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST",
        )
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            result = json.loads(response.read())
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read()).get("error", "")
        except Exception:
            detail = ""
        print(f"Upgrade refused ({e.code}): {detail}", file=sys.stderr)
        sys.exit(1)
    except urllib.error.URLError as e:
        print(f"No CADE backend at {url}: {e.reason}", file=sys.stderr)
        sys.exit(1)

    state = result.get("state")
    if state == "pending":
        waiting = f" (waiting: {result['busyReason']})" if result.get("busyReason") else ""
        print(f"Upgrade queued to {result.get('executable')} [{result.get('version')}]{waiting}")
    elif state == "upgrading":
        print("Upgrade in progress")
    elif state == "unsupported":
        print("In-place upgrade is not supported on this platform", file=sys.stderr)
        sys.exit(2)
    else:
        suffix = f": {result['error']}" if result.get("error") else ""
        print(f"Backend build {result.get('buildVersion')}, no upgrade pending{suffix}")


def run_view(args: argparse.Namespace) -> None:
    """Send a file to the viewer via HTTP API."""
    import json
    import os
    import urllib.error
    import urllib.request

    config = Config.from_env()
    host = args.host if args.host is not None else config.host
    port = args.port if args.port is not None else config.port

    file_path = os.path.abspath(os.path.expanduser(args.path))
    url = f"http://{host}:{port}/api/view"

    data = json.dumps({"path": file_path}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            result = json.loads(response.read())
            if "error" in result:
                print(f"Error: {result['error']}", file=sys.stderr)
                sys.exit(1)
            elif result.get("success"):
                connections = result.get("connections", 0)
                if connections > 0:
                    print(f"Sent to {connections} client(s): {file_path}")
                else:
                    print(f"No clients connected. File: {file_path}")
    except urllib.error.URLError as e:
        print(f"Failed to connect to server at {url}: {e}", file=sys.stderr)
        sys.exit(1)


def run_setup_hook(args: argparse.Namespace) -> None:
    """Configure Claude Code hook for plan file viewing."""
    import json

    from backend.hooks import CADEHookOptions, setup_cade_hooks
    from backend.hooks.settings import ClaudeSettings
    from backend.hooks.wsl_path import get_wsl_settings_path

    options = CADEHookOptions(port=args.port, all_files=args.all_files)

    if args.dry_run:
        # For dry run, show what would be written
        settings_path, is_wsl = get_wsl_settings_path()
        settings = ClaudeSettings(settings_path)

        try:
            settings.load()
        except json.JSONDecodeError as e:
            print(f"Error: Invalid JSON in {settings_path}: {e}", file=sys.stderr)
            sys.exit(1)

        from backend.hooks.commands import build_hook_config
        from backend.hooks.config import HookType
        from backend.hooks.installer import install_hook_script

        script_path = install_hook_script(options, dry_run=True)
        hook_config = build_hook_config(options)
        hook_updated = settings.add_hook(HookType.POST_TOOL_USE, hook_config)

        action = "Would update existing" if hook_updated else "Would add new"
        print(f"{action} PostToolUse hook")
        print(f"\nHook script: {script_path}")
        print(f"Settings path: {settings_path}")
        if is_wsl:
            print("(Writing to WSL home directory from Windows)")
        print("\nSettings that would be written:")
        print(json.dumps(settings.data, indent=2))
        return

    try:
        result = setup_cade_hooks(options, dry_run=False)
    except json.JSONDecodeError as e:
        print(f"Error: Invalid JSON in settings: {e}", file=sys.stderr)
        sys.exit(1)

    if not result.success:
        print(f"Error: {result.message}", file=sys.stderr)
        sys.exit(1)

    print(result.message)

    if result.script_path:
        print(f"Hook script installed: {result.script_path}")

    if result.backup_created:
        backup_path = result.settings_path.parent / "settings.json.backup"
        print(f"Backed up existing settings to {backup_path}")

    file_filter = "all file edits" if options.all_files else "plan files (plans/*.md)"
    print(f"Hook configured to POST {file_filter} to CADE server")
    print(f"Settings: {result.settings_path}")

    if result.is_wsl:
        print("(Written to WSL home directory from Windows)")


def run_mcp_server(args: argparse.Namespace) -> None:
    """Run a CADE MCP server over stdio."""
    from backend.orchestrator.mcp_server import build_server
    build_server().run(transport="stdio")


def main() -> None:
    """Main entry point."""
    # Legacy: old packaged configs call `cade-backend /path/to/mcp_server.py`.
    # The .py file doesn't exist in the PyInstaller extraction dir, but the
    # path suffix tells us which server to run.
    import sys as _sys
    if len(_sys.argv) == 2 and _sys.argv[1].endswith("mcp_server.py"):
        if "permissions" in _sys.argv[1]:
            # The permission server was removed. Exit rather than serve the
            # orchestrator's tools under the permission server's name.
            _sys.exit("cade-backend: the permission MCP server no longer exists")
        from backend.orchestrator.mcp_server import build_server
        build_server().run(transport="stdio")
        return

    args = parse_args()

    if getattr(args, "version", False):
        from backend import __version__
        print(f"cade-backend {__version__} build {upgrade_mod.build_id()}")
        return

    if args.command == "view":
        run_view(args)
    elif args.command == "upgrade":
        run_upgrade(args)
    elif args.command == "setup-hook":
        run_setup_hook(args)
    elif args.command == "mcp-server":
        run_mcp_server(args)
    else:
        # Default to serve (either explicit "serve" or no command)
        run_serve(args)


if __name__ == "__main__":
    main()
