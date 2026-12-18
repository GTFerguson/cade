"""WebSocket connection handling and message routing."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import WebSocket, WebSocketDisconnect

from backend.auth import extract_token_from_query, validate_token
from core.backend.chat.session import ChatSession, get_chat_registry
from backend.config import load_user_config
from backend.launch_preset import (
    extract_auth_config,
    extract_dashboard_chrome,
    extract_dashboard_filename,
    extract_frontend_preset,
    extract_provider_config,
    load_launch_preset,
)
from core.backend.providers.config import ProviderConfig
from core.backend.providers.subprocess_provider import SubprocessProvider
from core.backend.providers.websocket_provider import ProviderAuthError, WebsocketProvider
from backend.terminal.connections import get_connection_manager
from backend.terminal.sessions import OutputSubscriber
from backend.connection_registry import get_connection_registry
from backend.errors import CADEError, ProtocolError
from backend.files.operations import create_file, write_file_content
from backend.upgrade import build_id, frontend_id
from backend.files.tree import (
    build_directory_children,
    build_file_tree_cached,
    get_file_type,
    read_file_payload,
)
from backend.neovim.manager import get_neovim_manager
from backend.project_services import (
    ProjectListener,
    ProjectServices,
    acquire_project,
    release_project,
)
from backend.projects import doc_title
from backend.protocol import ErrorCode, MessageType, SessionKey
from core.backend.providers.config import (
    DEFAULT_CONTEXT_BUDGET_HARD_LIMIT,
    DEFAULT_CONTEXT_BUDGET_THRESHOLD,
    get_context_budget,
    get_providers_config,
    resolve_context_window,
)
from backend.providers.registry import ProviderRegistry
from backend.modes import MODE_SLASH_MAP, MODES
from backend.prompts import BUNDLED_SKILLS_DIR, build_slash_commands, compose_prompt
from core.backend.providers.types import ChatDone, ChatError, ChatMessage, SystemInfo, TextDelta, ThinkingDelta, ToolResult, ToolUseStart
from backend.session import load_session, save_session
from backend.terminal.pty import PTYManager
from backend.terminal.sessions import PTYSession, TerminalState, get_registry
from backend.terminal.session_agents import (
    agent_descriptor,
    agent_env,
    clean_agent_id,
)
from backend.terminal.tab_groups import (
    broadcast_group,
    clean_group_name,
    get_tab_group_store,
)
from backend.models import TerminalSize
from core.backend.models import FileChangeEvent

if TYPE_CHECKING:
    from backend.config import Config

logger = logging.getLogger(__name__)


# How long a connection that has not announced a handshake is given to name
# its project before it is set up on the default folder.
HANDSHAKE_DEFAULT_WAIT = 2.0
# A page that announced its handshake is waited for instead: when every tab
# reconnects at once, as after an upgrade, it can take seconds to send them.
HANDSHAKE_ANNOUNCED_WAIT = 30.0
# Tells the client its handshake was missed. Any close but an auth failure
# makes it reconnect, and a reconnect sends the handshake first.
HANDSHAKE_MISSED_CLOSE_CODE = 4002
HANDSHAKE_QUERY_FLAG = "handshake=1"


def _announces_handshake(query_string: str) -> bool:
    """Whether the client said, in its URL, that SET_PROJECT will follow."""
    return HANDSHAKE_QUERY_FLAG in query_string.split("&")


def _extract_google_token(query_string: str) -> str | None:
    """Extract the google_token parameter from a WebSocket query string."""
    if not query_string:
        return None
    for part in query_string.split("&"):
        if "=" in part:
            key, value = part.split("=", 1)
            if key == "google_token":
                from urllib.parse import unquote_plus
                return unquote_plus(value) or None
    return None


def _resolve_context_budget(provider, model: str) -> dict:
    """Resolve warn/danger thresholds and context window for a session.

    Falls back to defaults + a litellm catalog lookup when the provider has
    no `_config` (e.g. FailoverProvider).
    """
    cfg = getattr(provider, "_config", None)
    if cfg is not None:
        return get_context_budget(cfg)
    return {
        "warn": DEFAULT_CONTEXT_BUDGET_THRESHOLD,
        "danger": DEFAULT_CONTEXT_BUDGET_HARD_LIMIT,
        "window": resolve_context_window(model),
    }


def _done_frame(event: ChatDone) -> dict:
    """Build the `done` chat event.

    `usage` is the reply's billed total. `contextTokens` is how full the
    context window is, and is left out when the provider did not report it
    so the client can fall back to `usage.prompt_tokens`.
    """
    frame: dict = {
        "type": MessageType.CHAT_STREAM,
        "event": "done",
        "usage": event.usage,
        "cost": event.cost,
    }
    if event.context_tokens is not None:
        frame["contextTokens"] = event.context_tokens
    return frame


class ConnectionHandler:
    """Handles a single WebSocket connection."""

    def __init__(
        self,
        websocket: WebSocket,
        config: "Config",
    ) -> None:
        self._ws = websocket
        self._config = config
        self._working_dir: Path = config.working_dir
        self._connection_id: str = uuid.uuid4().hex
        self._tree_request_window_start = 0.0
        self._tree_request_count = 0
        self._session: PTYSession | None = None
        self._session_id: str | None = None
        # Whether the client asked, in SET_PROJECT, to be told the build id.
        self._reload_on_upgrade = False
        # Optional override for launch.yml's dashboard_file, sent by the
        # client in SET_PROJECT. Set when the user opens cade with a
        # ?dashboard=<path> URL param.
        self._dashboard_file_override: str | None = None
        # Optional override for launch.yml's `provider:` block. "none"
        # means skip the project-local provider registration entirely
        # (session uses CADE's default Claude Code chat). Set via
        # ?provider= URL param.
        self._provider_override: str | None = None
        # Optional prompt to feed to Claude Code on launch, sent by the client
        # in SET_PROJECT when a tab is primed from the Plans/Handoffs pane
        # (resumable handoff launch). None for an ordinary connection.
        self._initial_prompt: str | None = None
        # The tab was opened from the project picker, which is a request to
        # start the agent chosen there. Sent once, in SET_PROJECT.
        self._start_agent_requested = False
        # Conversation a session recreated after a restart should reopen,
        # worked out in _setup from what the old session left on disk.
        self._resume_plan = None
        # The handoff the tab says it was opened on, sent in SET_PROJECT.
        self._requested_handoff: str | None = None
        # Watching and indexing are shared with other connections on the same
        # directory; this connection only queues what it must forward.
        self._project: ProjectServices | None = None
        self._project_listener = ProjectListener(
            on_file_changes=self._queue_file_changes,
            on_graph_rebuilt=lambda: asyncio.create_task(self._emit_nkrdn_graph()),
        )
        self._file_changes: asyncio.Queue[list[FileChangeEvent]] = asyncio.Queue()
        self._closed = False
        self._suppress_output = False
        self._suppress_start_time: float | None = None
        self._suppress_buffer: list[str] = []
        self._suppress_timeout_task: asyncio.Task | None = None
        self._project_set = asyncio.Event()
        # The client's URL promised a SET_PROJECT (see _announces_handshake).
        self._handshake_announced = False
        self._is_new_session = True
        self._output_tasks: dict[str, asyncio.Task] = {}
        self._terminal_sizes: dict[str, TerminalSize] = {}
        # Last output sequence this client reported seeing per terminal, from
        # SET_PROJECT. Lets a reconnect replay only the missed chunks.
        self._client_seqs: dict[str, int] = {}
        self._subscribers: dict[str, OutputSubscriber] = {}
        # Display name the tab gave its session, for session listings.
        self._session_label: str | None = None
        # Whether the label is a name the user typed (True), the agent's
        # title as this client read it (False), or unsaid by an older client.
        self._session_label_custom: bool | None = None
        # Tab group the client asked for; only a new session takes it.
        self._requested_group: str | None = None
        # CLI agent the tab asked for, and the descriptor this connection's
        # session actually runs (the session's own choice wins once it exists).
        self._requested_agent: str | None = None
        self._cli_agent = self._config.cli_agent
        self._user_config = None
        self._chat_session: ChatSession | None = None
        self._chat_task: asyncio.Task | None = None
        self._compact_pending = False
        self._compact_task: asyncio.Task | None = None
        self._compact_preview_future: asyncio.Future | None = None
        self._provider_registry: ProviderRegistry | None = None
        self._dashboard: "DashboardHandler | None" = None
        self._extra_roots: dict[str, Path] = {}
        # Google id_token extracted from the WS query string; forwarded to the
        # game server in the hello frame via WebsocketProvider.set_auth_token().
        self._google_token: str | None = None
        self._launch_yaml: dict = {}
        self._kiosk_mode: bool = False
        self._current_mode: str = "code"
        self._orchestrator_on: bool = False
        self._cli_pty_env: dict[str, str] = {}

    async def _send_status(self, message: str) -> None:
        """Send a startup status message."""
        await self._send({
            "type": MessageType.STARTUP_STATUS,
            "message": message,
        })

    async def handle(self) -> None:
        """Main connection handler loop."""
        # Validate auth token before accepting WebSocket connection
        query_string = self._ws.scope.get("query_string", b"").decode("utf-8")
        token = extract_token_from_query(query_string)
        self._google_token = _extract_google_token(query_string)
        self._handshake_announced = _announces_handshake(query_string)

        if not validate_token(token, cfg=self._config):
            logger.warning("WebSocket connection rejected: invalid or missing auth token")
            # Accept first so the close frame (with code 1008) is actually
            # transmitted over the WebSocket — closing before accept causes
            # the HTTP upgrade to be rejected and the client only sees code 1006
            await self._ws.accept()
            await self._ws.close(code=1008, reason="Authentication failed")
            return

        await self._ws.accept()
        get_connection_manager().register(self._ws)

        try:
            await self._wait_for_project()

            # Project-level auth gate: if launch.yml declares Google auth
            # and no valid google_token arrived on the query string, abort
            # before any project state is touched. The auth-required frame
            # carries client_id so the frontend can render Sign-In without
            # baking the client_id into its build. Defense in depth — the
            # Padarax game server validates the id_token itself on hello.
            launch_yaml_for_auth = load_launch_preset(self._working_dir)
            auth_config = extract_auth_config(launch_yaml_for_auth)
            if auth_config and auth_config["provider"] == "google":
                if not self._google_token:
                    logger.info(
                        "Google auth required for %s but no google_token; closing WS",
                        self._working_dir,
                    )
                    await self._send({
                        "type": "auth-required",
                        "provider": "google",
                        "client_id": auth_config["client_id"],
                    })
                    await self._ws.close(code=1008, reason="google_auth_required")
                    return

            # Register with connection registry for project-aware routing
            get_connection_registry().register(
                self._ws,
                self._working_dir,
                session_id=self._session_id,
            )
            await self._send_status("Starting terminal...")

            try:
                await self._setup()
            except CADEError as e:
                logger.error("Terminal setup failed: %s", e)
                await self._send(e.to_message())
                return

            await self._send_status("Connected")
            await self._send_connected()

            # Emit memory graph for any graph data that already exists
            asyncio.create_task(self._emit_nkrdn_graph())

            # Register permission prompt broadcast
            from backend.permissions.manager import get_permission_manager
            get_permission_manager().register_broadcast(self._connection_id, self._send)

            # Register memory-write broadcast so the tool executor can emit WS events
            from backend.memory.tool_executor import register_write_broadcast
            register_write_broadcast(self._connection_id, self._send)

            watch_task = asyncio.create_task(self._forward_file_changes())

            # For WSL sessions, run the network check + Claude start as a
            # background task so the WebSocket stays responsive
            deferred_task: asyncio.Task | None = None
            if (
                self._is_new_session
                and self._auto_start_agent
                and not self._config.dummy_mode
                and "wsl" in self._config.shell_command.lower()
            ):
                deferred_task = asyncio.create_task(self._deferred_claude_start())

            # Receive loop controls connection lifetime
            # PTY output and watch loops run as long-lived background tasks
            try:
                await self._receive_loop()
            finally:
                # Cancel background tasks when receive ends
                self._cancel_suppress_timeout()
                for task in self._output_tasks.values():
                    task.cancel()
                watch_task.cancel()
                if deferred_task is not None:
                    deferred_task.cancel()
                await asyncio.gather(
                    *self._output_tasks.values(),
                    watch_task,
                    *([] if deferred_task is None else [deferred_task]),
                    return_exceptions=True,
                )

        except WebSocketDisconnect:
            logger.debug("WebSocket disconnected")
        except Exception as e:
            logger.exception("Connection handler error: %s", e)
        finally:
            await self._cleanup()

    async def _wait_for_project(self) -> None:
        """Wait for the client to name its project and session.

        A client that announced the handshake is waited for, and dropped if it
        never sends one: setting it up without a session would leave its tab
        showing a terminal attached to nothing. Any other client gets the
        configured working directory once the default wait runs out.
        """
        async def wait_for_set_project():
            while not self._project_set.is_set():
                try:
                    data = await asyncio.wait_for(self._ws.receive_json(), timeout=0.1)
                    if data.get("type") == MessageType.SET_PROJECT:
                        path = data.get("path")
                        if path:
                            # expanduser() needs HOME in env; fall back to
                            # pwd-based Path.home() when it isn't set
                            if path.startswith("~"):
                                home = str(Path.home())
                                path = home + path[1:]
                            project_path = Path(path).resolve()
                            logger.debug(
                                "Path validation: input=%s, resolved=%s, exists=%s, is_dir=%s",
                                path,
                                project_path,
                                project_path.exists(),
                                project_path.is_dir(),
                            )
                            if project_path.is_dir():
                                self._working_dir = project_path
                                logger.info("Project set to: %s", self._working_dir)
                            else:
                                logger.warning(
                                    "Invalid project path: %s (resolved: %s)",
                                    path,
                                    project_path,
                                )
                        self._session_id = data.get("sessionId")
                        self._reload_on_upgrade = data.get("reloadOnUpgrade") is True
                        if self._session_id:
                            logger.debug("Session ID: %s", self._session_id)
                        label = data.get("label")
                        if isinstance(label, str) and label.strip():
                            self._session_label = label.strip()
                            self._session_label_custom = data.get("labelCustom")
                        self._requested_group = clean_group_name(data.get("group"))
                        self._requested_agent = clean_agent_id(data.get("agent"))
                        self._start_agent_requested = data.get("startAgent") is True
                        handoff = data.get("handoff")
                        self._requested_handoff = handoff.strip() if isinstance(handoff, str) and handoff.strip() else None
                        last_seq = data.get("lastSeq")
                        if isinstance(last_seq, dict):
                            self._client_seqs = {
                                str(k): int(v)
                                for k, v in last_seq.items()
                                if isinstance(v, int) and v >= 0
                            }
                        dashboard_override = data.get("dashboardFile")
                        if isinstance(dashboard_override, str) and dashboard_override.strip():
                            self._dashboard_file_override = dashboard_override.strip()
                            logger.info(
                                "Dashboard override from client: %s",
                                self._dashboard_file_override,
                            )
                        provider_override = data.get("providerOverride")
                        if isinstance(provider_override, str) and provider_override.strip():
                            self._provider_override = provider_override.strip()
                            logger.info(
                                "Provider override from client: %s",
                                self._provider_override,
                            )
                        initial_prompt = data.get("initialPrompt")
                        if isinstance(initial_prompt, str) and initial_prompt.strip():
                            self._initial_prompt = initial_prompt
                        self._project_set.set()
                        return
                except asyncio.TimeoutError:
                    continue
                except WebSocketDisconnect:
                    self._project_set.set()
                    raise

        wait = HANDSHAKE_ANNOUNCED_WAIT if self._handshake_announced else HANDSHAKE_DEFAULT_WAIT
        try:
            await asyncio.wait_for(wait_for_set_project(), timeout=wait)
        except asyncio.TimeoutError:
            self._project_set.set()
            if self._handshake_announced:
                logger.warning("Announced handshake never arrived; closing so the client retries")
                await self._ws.close(
                    code=HANDSHAKE_MISSED_CLOSE_CODE, reason="handshake not received"
                )
                raise WebSocketDisconnect(code=HANDSHAKE_MISSED_CLOSE_CODE)
            logger.info("No SET_PROJECT received, using default working directory")

    async def _setup(self) -> None:
        """Initialize PTY session, file watcher, and provider registry."""
        # Load user config first so we can use network_timeout setting
        self._user_config = load_user_config(self._working_dir)

        from backend.orchestrator.manager import get_orchestrator_manager
        get_orchestrator_manager().register_connection(
            self._connection_id, self._send, self._working_dir,
        )

        # Initialize provider registry from global config (~/.cade/providers.toml)
        try:
            providers_config = get_providers_config()
            self._provider_registry = ProviderRegistry.from_config(providers_config, self._working_dir, connection_id=self._connection_id)
        except Exception as e:
            logger.warning("Failed to initialize provider registry: %s", e)
            self._provider_registry = ProviderRegistry()

        # Load project-local launch.yml and register any provider it declares.
        # The project-local provider is set as the session default (beats the
        # global ~/.cade/providers.toml default), so opening a project with a
        # launch.yml provider gets you that provider in ChatPane automatically.
        # Client-side ?provider=none URL param skips this entirely so the
        # session falls back to CADE's default Claude Code chat — useful for
        # opening an authoring/admin view of a game-mode project.
        self._launch_yaml: dict = load_launch_preset(self._working_dir)
        self._kiosk_mode: bool = bool(self._launch_yaml.get("kiosk_mode", False))
        self._current_mode: str = "code"
        if self._kiosk_mode:
            logger.info("Kiosk mode enabled — PTY, file watcher, and CC features disabled")
        from backend.claude_profiles import terminal_env as claude_profile_env

        # A session that already exists runs the agent it was started with;
        # only a session being created takes the agent this tab asked for.
        existing = get_registry().get(self._session_id) if self._session_id else None
        self._saved_record = None
        if (
            self._session_id
            and not self._kiosk_mode
            and not self._config.dummy_mode
            and (existing is None or not existing.is_alive())
        ):
            from backend.terminal.session_store import get_session_store, resume_plan

            record = get_session_store().get(self._session_id)
            # A record made on another project says nothing about this tab.
            if record is not None and Path(record.project_path) == self._working_dir:
                self._saved_record = record
            self._resume_plan = resume_plan(self._saved_record, self._working_dir)
        if self._resume_plan is not None:
            # The conversation belongs to the agent that wrote it, which is
            # not always the one the tab was opened with.
            self._requested_agent = self._resume_plan.agent
        self._cli_agent = agent_descriptor(
            existing.agent if existing is not None and self._resume_plan is None
            else self._requested_agent,
            self._config.cli_agent,
        )

        # The Claude profile applies whether or not the agent auto-starts: a
        # `claude` typed into the tab later must get the same account.
        self._cli_pty_env = {
            **claude_profile_env(self._working_dir),
            **self._prepare_cli_orchestrator_env(),
        }
        # Only when it differs from the configured agent: the resume wrapper
        # already defaults to that one, and leaving the environment alone
        # keeps an agent the user configured by hand in charge.
        if self._cli_agent is not self._config.cli_agent:
            self._cli_pty_env.update(agent_env(self._cli_agent))
        # The attention hook and the resume wrapper identify this tab by it.
        if self._session_id:
            self._cli_pty_env["CADE_SESSION_ID"] = self._session_id
        provider_config_dict = extract_provider_config(self._launch_yaml)
        if self._provider_override == "none":
            logger.info(
                "Provider override 'none' — skipping launch.yml provider registration",
            )
            provider_config_dict = None
        if provider_config_dict is not None:
            try:
                pc = ProviderConfig(**provider_config_dict)
                if pc.type == "subprocess":
                    provider = SubprocessProvider(pc, working_dir=self._working_dir)
                    self._provider_registry.register(pc.name, provider)
                    self._provider_registry._default = pc.name  # type: ignore[attr-defined]
                    logger.info(
                        "Registered project-local provider '%s' (type=%s) from %s",
                        pc.name, pc.type, self._working_dir / ".cade" / "launch.yml",
                    )
                elif pc.type == "websocket":
                    provider = WebsocketProvider(pc, working_dir=self._working_dir)
                    self._provider_registry.register(pc.name, provider)
                    self._provider_registry._default = pc.name  # type: ignore[attr-defined]
                    logger.info(
                        "Registered project-local provider '%s' (type=%s) from %s",
                        pc.name, pc.type, self._working_dir / ".cade" / "launch.yml",
                    )
                else:
                    logger.warning(
                        "launch.yml provider type '%s' not supported yet "
                        "(only 'subprocess'/'websocket' for now); ignoring",
                        pc.type,
                    )
            except Exception as e:  # noqa: BLE001
                logger.warning("Failed to register project-local provider: %s", e)

        # Tell PermissionManager which provider path is active so the frontend
        # can show the right permissions UI.
        if self._provider_registry is not None:
            from backend.permissions.manager import get_permission_manager
            get_permission_manager().set_provider_type(
                "api",
                connection_id=self._connection_id,
            )

        registry = get_registry()

        if self._kiosk_mode:
            # Player mode: no PTY, no shell. Create a minimal stub so the
            # rest of the handler doesn't need to guard every _session access.
            self._session = PTYSession(id=self._session_id or "", project_path=self._working_dir)
            self._is_new_session = True
        elif self._session_id:
            fresh_chat = await self._fresh_conversation(registry)
            self._session, self._is_new_session = await registry.get_or_create(
                self._session_id,
                self._working_dir,
                self._config.shell_command,
                TerminalSize(cols=80, rows=24),
                auto_start_claude=self._auto_start_agent,
                dummy_mode=self._config.dummy_mode,
                network_timeout=self._user_config.behavior.session.network_timeout,
                # A reopened conversation is not started over with a prompt.
                initial_prompt=None if self._resume_plan else self._initial_prompt,
                pty_env=self._cli_pty_env or None,
                resume_on_exit=self._auto_resume_handoff,
                cli_agent=self._cli_agent,
                resume_conversation=self._resume_conversation or fresh_chat,
                saved=self._saved_record,
                # An agent that is relaunched redraws its own conversation;
                # the old output is for a terminal that comes back as a shell.
                restore_scrollback=self._saved_record is not None and self._resume_plan is None,
            )
            if self._is_new_session and self._cli_agent is not self._config.cli_agent:
                self._session.agent = self._cli_agent.adapter_id
            if self._is_new_session and fresh_chat:
                self._session.cursor_chat_id = fresh_chat
                self._session.conversation_agent = self._cli_agent.adapter_id
            self._session.connected_clients.add(self._ws)
            self._apply_label()
            self._assign_initial_group()
            # On resume, restore the session's original working directory if the
            # incoming path differs (e.g. tab localStorage drifted to wrong project).
            if not self._is_new_session and self._session.project_path != self._working_dir:
                logger.warning(
                    "Working dir mismatch on resume: incoming=%s, session=%s — restoring session path",
                    self._working_dir,
                    self._session.project_path,
                )
                self._working_dir = self._session.project_path
        else:
            from backend.terminal.pty import PTYManager
            pty = PTYManager()
            await pty.spawn(
                self._config.shell_command,
                self._working_dir,
                TerminalSize(cols=80, rows=24),
                env=self._cli_pty_env or None,
            )
            self._session = PTYSession(
                id="",
                project_path=self._working_dir,
            )
            self._session.add_terminal(SessionKey.CLAUDE, pty).ensure_reader()
            self._is_new_session = True

        if self._is_new_session:
            if self._auto_start_agent and not self._config.dummy_mode:
                self._suppress_output = True
                self._suppress_start_time = time.monotonic()
                self._suppress_timeout_task = asyncio.create_task(
                    self._suppress_timeout(4.0)
                )

            if self._config.dummy_mode:
                await asyncio.sleep(0.5)
                dummy_output = (
                    "\x1b[H\x1b[2J"
                    "\x1b[38;5;75m ▐▛███▜▌\x1b[0m   Claude Code (dummy mode)\r\n"
                    "\x1b[38;5;75m▝▜█████▛▘\x1b[0m  Development UI Preview\r\n"
                    "\x1b[38;5;75m  ▘▘ ▝▝\x1b[0m\r\n"
                    "\r\n"
                    "─────────────────────────────────────────────────────────────────\r\n"
                    "\x1b[38;5;245m❯\x1b[0m Dummy mode - no actual Claude running\r\n"
                    "─────────────────────────────────────────────────────────────────\r\n"
                )
                # Captured only: the attach in _send_connected delivers it.
                self._session.capture_output(dummy_output)

        self._project = acquire_project(self._working_dir, self._project_listener)
        if not self._kiosk_mode:
            self._project.enable_indexing()

        # Dashboard handler — watches .cade/dashboard.yml separately
        # (main watcher ignores .cade/ directory). If launch.yml specifies
        # a `dashboard_file` override, point the handler at that instead
        # so projects can ship multiple dashboards (e.g. player vs GM).
        from core.backend.dashboard.handler import DashboardHandler
        # Client-side ?dashboard= URL param wins over launch.yml's
        # dashboard_file when present, so a project shipping multiple
        # dashboards can be opened on any of them via URL.
        dashboard_filename = (
            self._dashboard_file_override
            or extract_dashboard_filename(self._launch_yaml)
        )
        self._dashboard_filename = dashboard_filename
        # Dashboard chrome may override kiosk_mode (e.g. dashboard-player.yml
        # declares kiosk_mode: true even when launch.yml doesn't). Re-check now
        # that the dashboard filename is resolved. PTY is already created above,
        # so this only affects the frontend preset sent in the connected message.
        dashboard_chrome = extract_dashboard_chrome(self._working_dir, dashboard_filename)
        if not self._kiosk_mode and dashboard_chrome.get("kiosk_mode") is True:
            self._kiosk_mode = True
            logger.info("Kiosk mode enabled via dashboard chrome — terminal pane hidden")
        self._dashboard = DashboardHandler(
            self._working_dir,
            self._send,
            config_filename=dashboard_filename,
            provider=(
                self._provider_registry.get_default()
                if self._provider_registry
                else None
            ),
        )
        self._dashboard.start_watching()

    @property
    def _auto_start_agent(self) -> bool:
        """Whether to launch the CLI agent in a new terminal.

        The server config (``--no-claude`` / ``CADE_AUTO_START_CLAUDE``) can
        switch it off for everything. ``behavior.toml``'s ``auto-start-claude``
        asks for idle shells, but only for tabs that did not say what they
        want: a tab opened from the project picker named its agent, and one
        opened on a handoff has a prompt to start from, so both start it.
        """
        if not self._config.auto_start_claude:
            return False
        # A tab whose agent was running when the backend stopped gets it back,
        # whatever is asked of tabs that are new.
        if self._start_agent_requested or self._initial_prompt or self._resume_plan:
            return True
        session_behavior = (
            self._user_config.behavior.session if self._user_config else None
        )
        return session_behavior is None or session_behavior.auto_start_claude

    async def _fresh_conversation(self, registry) -> str | None:
        """A conversation made ahead of the agent's launch, for an agent that
        never says which one it has open (see CursorAdapter.new_conversation).

        Only for a session about to be created with its agent started and
        nothing to reopen.
        """
        if self._resume_plan is not None or not self._auto_start_agent or self._config.dummy_mode:
            return None
        existing = registry.get(self._session_id)
        if existing is not None and existing.is_alive():
            return None
        from backend.terminal.cli_agent_adapters import adapter_from_descriptor
        from backend.terminal.session_store import start_dir

        adapter = adapter_from_descriptor(self._cli_agent)
        where = start_dir(self._saved_record, SessionKey.CLAUDE, self._working_dir)
        return await adapter.new_conversation(where)

    @property
    def _resume_conversation(self) -> str | None:
        if self._resume_plan is None:
            return None
        from backend.terminal.session_store import PICK_CONVERSATION

        return self._resume_plan.conversation_id or PICK_CONVERSATION

    @property
    def _auto_resume_handoff(self) -> bool:
        if self._user_config is None:
            return True
        return self._user_config.behavior.session.auto_resume_handoff

    def _prepare_cli_orchestrator_env(self) -> dict[str, str]:
        """Wire the CLI coding agent to CADE orchestrator MCP.

        For every tab, whether or not CADE starts its agent: an agent typed
        into an idle shell is still an agent in a CADE tab, and gets the
        config through the `claude` function CADE's terminals define (see
        backend/terminal/agent_launch.py).
        """
        if self._kiosk_mode or self._config.dummy_mode:
            return {}

        from backend.orchestrator.mcp_config import (
            cli_orchestrator_enabled,
            prepare_cli_orchestrator_env,
        )

        if not cli_orchestrator_enabled():
            return {}

        env = prepare_cli_orchestrator_env(
            self._connection_id,
            backend_port=self._config.port,
            auth_token=self._config.auth_token,
            session_id=self._session_id,
            project_dir=self._config.working_dir,
            agent=self._cli_agent,
        )

        from backend.permissions.manager import get_permission_manager

        pm = get_permission_manager()
        pm.set_orchestrator(True, connection_id=self._connection_id)
        pm.set_cli_autonomous(True, connection_id=self._connection_id)
        pm.set_permission("allowSubagents", True, connection_id=self._connection_id)
        pm.set_permission("autoApproveReports", True, connection_id=self._connection_id)
        # The tab still gets the server for view_file and show_html; only the
        # delegation overlay depends on spawn_agent being available.
        from backend.orchestrator.mcp_config import orchestrator_available

        self._orchestrator_on = orchestrator_available()
        logger.info(
            "CLI orchestrator enabled (autonomous) for connection %s (session=%s, mcp=%s)",
            self._connection_id,
            self._session_id,
            env.get("CADE_CLI_MCP_CONFIG"),
        )
        return env

    async def _cleanup(self) -> None:
        """Clean up resources."""
        self._closed = True
        get_connection_manager().unregister(self._ws)
        get_connection_registry().unregister(self._ws)

        # Unregister this connection from the orchestrator
        from backend.orchestrator.manager import get_orchestrator_manager
        get_orchestrator_manager().unregister_connection(self._connection_id)

        # Unregister permission broadcast
        from backend.permissions.manager import get_permission_manager
        pm = get_permission_manager()
        pm.unregister_broadcast(self._connection_id)
        pm.drop_connection(self._connection_id)

        # Stop dashboard watcher
        if self._dashboard:
            self._dashboard.stop()

        # Cancel in-progress chat stream
        if self._chat_task is not None and not self._chat_task.done():
            self._chat_task.cancel()
            try:
                await self._chat_task
            except asyncio.CancelledError:
                pass
            self._chat_task = None

        # Close any long-lived provider connections (WebsocketProvider etc.)
        if self._provider_registry is not None:
            for provider in list(self._provider_registry._providers.values()):  # type: ignore[attr-defined]
                try:
                    await provider.stop()
                except Exception as e:  # noqa: BLE001
                    logger.debug("provider.stop() failed: %s", e)

        # Clean up Neovim instance for this session
        if self._session_id is not None:
            manager = get_neovim_manager()
            await manager.kill(self._session_id)

        from backend.memory.tool_executor import unregister_write_broadcast
        unregister_write_broadcast(self._connection_id)

        if self._project is not None:
            release_project(self._project, self._project_listener)
            self._project = None

        if self._session is not None:
            self._session.connected_clients.discard(self._ws)
            self._session.release_client(self._connection_id)
            for session_key, sub in self._subscribers.items():
                terminal = self._session.get_terminal(session_key)
                if terminal is not None:
                    terminal.unsubscribe(sub)
            self._subscribers.clear()
            if self._session_id:
                registry = get_registry()
                await registry.detach(self._session_id, self._ws)
            else:
                # Unregistered session: nothing else will reap the reader.
                for terminal in self._session.terminals.values():
                    if terminal.output_task is not None:
                        terminal.output_task.cancel()
                await self._session.pty.close()
            self._session = None

    async def _send(self, message: dict) -> None:
        """Send a message to the client."""
        if not self._closed:
            try:
                await self._ws.send_json(message)
            except Exception:
                pass

    async def _send_error(self, code: str, message: str) -> None:
        """Send an error message to the client."""
        await self._send({
            "type": MessageType.ERROR,
            "code": code,
            "message": message,
        })

    @staticmethod
    def _is_manual_session_key(session_key: str) -> bool:
        """Check if a session key represents a manual shell terminal."""
        return (
            session_key == SessionKey.MANUAL
            or session_key.endswith("-manual")
        )

    async def _create_manual_terminal(self, session_key: str = SessionKey.MANUAL) -> None:
        """Create a manual terminal for this session.

        Supports both the primary manual terminal ("manual") and
        per-agent manual terminals ("agent-tests-manual").
        """
        if self._session is None or self._session_id is None:
            return

        if self._session.has_terminal(session_key):
            return

        size = self._terminal_sizes.get(session_key, TerminalSize(cols=80, rows=24))

        # Create the PTY directly on the session
        # A session recreated after the backend stopped gives its terminals
        # back the folder they were in and what they showed.
        saved_cwd = self._session.saved_cwds.get(session_key)
        pty = PTYManager()
        await pty.spawn(
            self._config.shell_command,
            Path(saved_cwd) if saved_cwd and Path(saved_cwd).is_dir() else self._session.project_path,
            size,
        )
        terminal = self._session.add_terminal(session_key, pty)
        if self._session.restore_scrollback:
            get_registry().replay_saved_output(self._session, session_key)
        terminal.ensure_reader()
        await self._attach_terminal(session_key)
        logger.info("Created manual terminal '%s' for session: %s", session_key, self._session_id)

    async def _send_connected(self) -> None:
        """Send connected message with working directory, session state, and user config."""
        session_restored = not self._is_new_session
        idle_seconds = 0

        if session_restored and self._session is not None:
            # Calculate idle time before updating last_activity
            idle_seconds = int(time.time() - self._session.last_activity)

        if self._session is not None:
            for session_key in list(self._session.terminals):
                await self._attach_terminal(session_key)

        # Perform WSL health check for restored sessions
        wsl_healthy = True
        if session_restored and not self._config.dummy_mode:
            health_check_timeout = self._user_config.behavior.splash.health_check_timeout
            from backend.wsl.health import check_wsl_health
            wsl_healthy, _ = check_wsl_health(timeout=float(health_check_timeout))

        from backend.terminal.cli_agent_adapters import adapter_from_descriptor

        adapter = adapter_from_descriptor(self._cli_agent)

        message: dict = {
            "type": MessageType.CONNECTED,
            "workingDir": str(self._working_dir),
            "config": self._user_config.to_dict(),
            "sessionRestored": session_restored,
            # The session was just recreated with its agent relaunched on the
            # conversation it had, so the tab's name still describes it.
            "reopened": self._is_new_session and self._resume_plan is not None,
            "idleSeconds": idle_seconds,
            "wslHealthy": wsl_healthy,
            "connectionId": self._connection_id,
            "cliAgent": {
                "id": adapter.id,
                "displayName": adapter.display_name,
                "capabilities": {
                    "mcp": adapter.capabilities.mcp,
                    "hooks": adapter.capabilities.hooks,
                    "permissions": adapter.capabilities.permissions,
                    "sessionResolution": adapter.capabilities.session_resolution,
                    "handoffResume": adapter.capabilities.handoff_resume,
                },
            },
        }

        # The page moves its tab to the group named here. A connection that
        # named no session is on a shell of its own, which has no group to
        # report; that is not "no group", and sending null would pull the tab
        # out of its workspace.
        if self._session is not None and self._session_id:
            message["group"] = self._session.group

        # A change in these between connects tells a tab the backend
        # upgraded itself and may now serve a newer page than the tab runs.
        # Only a client that asked gets them: one whose page the backend
        # does not serve would gain nothing from reloading.
        if self._reload_on_upgrade:
            message["buildVersion"] = build_id()
            # Lets the page tell an upgrade that replaced its own code from
            # one that only changed the backend, which it can ignore.
            frontend = frontend_id()
            if frontend:
                message["frontendVersion"] = frontend

        # Frontend-visible subset of the project-local launch preset.
        # (The provider block was consumed in _setup and registered on the
        # handler's provider registry — the frontend doesn't need to see it.)
        frontend_preset = extract_frontend_preset(self._launch_yaml)
        dashboard_chrome = extract_dashboard_chrome(
            self._working_dir, getattr(self, "_dashboard_filename", None),
        )
        frontend_preset.update(dashboard_chrome)
        if frontend_preset:
            message["launchPreset"] = frontend_preset

        # Include provider information
        if self._provider_registry is not None:
            providers = self._provider_registry.list_providers()
            if providers:
                message["providers"] = providers
                default = self._provider_registry.get_default()
                if default:
                    message["defaultProvider"] = default.name
                    if hasattr(default, "mode"):
                        message["chatMode"] = default.mode

        session = load_session(
            self._working_dir, getattr(self, "_dashboard_filename", None)
        )
        if session is not None:
            message["session"] = session

        message["slashCommands"] = build_slash_commands()
        message["modes"] = {
            name: {"label": cfg.label, "color": cfg.color}
            for name, cfg in MODES.items()
        }

        # Include MCP auth status. The plug-icon flyout uses serverUrl to
        # initiate OAuth via /api/mcp/oauth/start when the user clicks
        # "authenticate" — CADE runs its own OAuth flow now (Clerk-style
        # discovery + DCR + PKCE) and writes tokens to ~/.claude/.credentials.json.
        try:
            from core.backend.providers.http_mcp_tools import get_mcp_oauth_status
            from backend.mcp_servers import KNOWN_SERVERS
            message["mcpStatus"] = [
                {
                    "name": name,
                    "serverUrl": url,
                    "authenticated": get_mcp_oauth_status(name)["authenticated"],
                    "reason": get_mcp_oauth_status(name).get("reason", ""),
                }
                for name, url in KNOWN_SERVERS.items()
            ]
        except Exception:
            pass

        await self._send(message)

        # Replay chat history on reconnect
        if session_restored and self._session_id:
            chat_session = get_chat_registry().get(self._session_id)
            if chat_session is not None:
                history = chat_session.get_history_for_replay()
                if history:
                    self._chat_session = chat_session
                    await self._send({
                        "type": MessageType.CHAT_HISTORY,
                        "messages": history,
                    })

        # Auto-send dashboard config if one exists
        if self._dashboard:
            await self._dashboard.load_and_send_config()
            if self._dashboard.has_config:
                self._extra_roots = self._dashboard.get_allowed_extra_roots()
                await self._dashboard.load_and_send_data()

        # Bootstrap a fresh chat session by running the provider's
        # initial_command (if any) so the enhanced view shows the opening
        # scene before the player types anything. Mirrors the padarax-cli
        # REPL, which prints the scene description on startup.
        await self._maybe_stream_initial_scene()

        # Start the WebsocketProvider (if any) so its long-lived connection
        # is up and unsolicited server-pushed frames (initial scene, idle
        # ambient beats) land in chat without waiting for user input.
        await self._maybe_start_websocket_provider()

    async def _emit_nkrdn_graph(self) -> None:
        """Build and send the nkrdn-graph message for the current project."""
        try:
            from backend.memory.api import build_graph_message
            payload = await asyncio.to_thread(build_graph_message, self._working_dir)
            await self._send(payload)
        except Exception as exc:
            logger.debug("nkrdn-graph emit skipped: %s", exc)

    async def _maybe_stream_initial_scene(self) -> None:
        """If the default provider declares an initial_command and this
        session has no chat history yet, stream the command's response
        into chat as an assistant-only message."""
        if self._provider_registry is None:
            return
        provider = self._provider_registry.get_default()
        if not isinstance(provider, SubprocessProvider):
            return
        command = provider.initial_command
        if not command:
            return

        session_key = str(self._session_id or id(self))
        chat_registry = get_chat_registry()
        chat_session = chat_registry.get(session_key)
        if chat_session is not None and chat_session.has_messages():
            # Session already has content — either history was replayed
            # above, or the player has already interacted.
            return
        if chat_session is None:
            chat_session = chat_registry.get_or_create(
                session_key, provider_name=provider.name
            )
        self._chat_session = chat_session

        self._chat_task = asyncio.create_task(
            self._stream_initial_scene(provider, command)
        )

    async def _maybe_start_websocket_provider(self) -> None:
        """Open the WebsocketProvider's long-lived connection and register
        the unsolicited-event handler. Idempotent — start() is safe to call
        more than once."""
        if self._provider_registry is None:
            return
        provider = self._provider_registry.get_default()
        if not isinstance(provider, WebsocketProvider):
            return

        session_key = str(self._session_id or id(self))
        chat_registry = get_chat_registry()
        if self._chat_session is None:
            self._chat_session = chat_registry.get_or_create(
                session_key, provider_name=provider.name
            )

        # Hand the server our session_id so it can key chat_messages and
        # replay the transcript on reconnect. Stable across CADE backend
        # restarts since self._session_id is persisted by the browser.
        provider.set_session_id(session_key)
        if self._google_token:
            provider.set_auth_token(self._google_token)
        provider.set_event_handler(self._on_unsolicited_provider_event)
        try:
            await provider.start()
        except ProviderAuthError:
            logger.info("WebsocketProvider auth rejected — sending auth-required to frontend")
            auth_config = extract_auth_config(self._launch_yaml)
            await self._send({
                "type": "auth-required",
                "provider": "google",
                "client_id": auth_config["client_id"] if auth_config else "",
            })
            await self._ws.close(code=1008, reason="google_auth_required")
        except Exception as e:  # noqa: BLE001
            logger.warning("WebsocketProvider failed to start: %s", e)
            await self._send({
                "type": MessageType.CHAT_STREAM,
                "event": "error",
                "message": f"Game server unreachable: {e}",
            })

    async def _on_unsolicited_provider_event(
        self, event_type: str, payload: dict,
    ) -> None:
        """Callback for server-pushed frames with no paired user message.

        `scene_update` — opening scene on fresh connect, idle-tick ambient
        beats, NPC chatter. Rendered as an assistant-only chat message.

        `chat_history` — transcript replay on resume. Rehydrates the
        in-memory chat session and emits a single CHAT_HISTORY frame so
        the frontend paints the full conversation."""
        if self._closed:
            return
        if self._chat_session is None:
            return

        if event_type == "scene_update":
            content = payload.get("content") or ""
            if not content:
                return
            await self._send({
                "type": MessageType.CHAT_STREAM,
                "event": "text-delta",
                "content": content,
            })
            await self._send({
                "type": MessageType.CHAT_STREAM,
                "event": "done",
                "usage": None,
                "cost": None,
            })
            self._chat_session.add_assistant_message(content)
            return

        if event_type == "dashboard_focus":
            view_id = payload.get("view_id") or ""
            if view_id:
                await self._send({
                    "type": MessageType.DASHBOARD_FOCUS_VIEW,
                    "view_id": view_id,
                })
            return

        if event_type == "dashboard_hide_view":
            view_id = payload.get("view_id") or ""
            if view_id:
                await self._send({
                    "type": MessageType.DASHBOARD_HIDE_VIEW,
                    "view_id": view_id,
                })
            return

        if event_type == "dashboard_data":
            sources = payload.get("sources")
            if sources:
                await self._send({
                    "type": MessageType.DASHBOARD_DATA,
                    "sources": sources,
                })
            return

        if event_type == "chat_history":
            messages = payload.get("messages") or []
            if not messages:
                return
            # Rehydrate the in-memory session so future turns replay
            # correctly and the frontend's CHAT_HISTORY render matches
            # what's in the DB.
            for m in messages:
                role = m.get("role")
                content = m.get("content") or ""
                if not content:
                    continue
                if role == "user":
                    self._chat_session.add_user_message(content)
                else:
                    self._chat_session.add_assistant_message(content)
            await self._send({
                "type": MessageType.CHAT_HISTORY,
                "messages": [
                    {"role": m.get("role"), "content": m.get("content") or ""}
                    for m in messages
                ],
            })
            return

        logger.debug("unsolicited event ignored: %s", event_type)

    async def _stream_initial_scene(self, provider, command: str) -> None:
        """Stream `command` through the provider and append the response
        as an assistant-only message. The command itself is NOT recorded
        as a user message — it's a system-initiated bootstrap."""
        if self._chat_session is None:
            return

        self._chat_session.start_response()
        try:
            messages = [ChatMessage(role="user", content=command)]
            async for event in provider.stream_chat(messages):
                if self._closed:
                    break
                if isinstance(event, TextDelta):
                    self._chat_session.append_response_chunk(event.content)
                    await self._send({
                        "type": MessageType.CHAT_STREAM,
                        "event": "text-delta",
                        "content": event.content,
                    })
                elif isinstance(event, ChatDone):
                    await self._send(_done_frame(event))
                elif isinstance(event, ChatError):
                    await self._send({
                        "type": MessageType.CHAT_STREAM,
                        "event": "error",
                        "message": event.message,
                    })
        except asyncio.CancelledError:
            logger.debug("Initial-scene stream cancelled")
        except Exception as e:  # noqa: BLE001
            logger.exception("Initial-scene stream error: %s", e)
            await self._send({
                "type": MessageType.CHAT_STREAM,
                "event": "error",
                "message": str(e),
            })
        finally:
            self._chat_session.finish_response()

    async def _receive_loop(self) -> None:
        """Receive and handle messages from the client."""
        while not self._closed:
            try:
                data = await self._ws.receive_json()
                await self._handle_message(data)
            except WebSocketDisconnect:
                break
            except RuntimeError as e:
                # WebSocket closed unexpectedly
                if "not connected" in str(e).lower():
                    break
                logger.exception("Runtime error in receive loop: %s", e)
                break
            except json.JSONDecodeError:
                await self._send_error(ErrorCode.INVALID_MESSAGE, "Invalid JSON")
            except Exception as e:
                logger.exception("Error handling message: %s", e)

    async def _handle_message(self, data: dict) -> None:
        """Route incoming message to appropriate handler."""
        msg_type = data.get("type")

        try:
            if msg_type == MessageType.INPUT:
                await self._handle_input(data)
            elif msg_type == MessageType.RESIZE:
                await self._handle_resize(data)
            elif msg_type == MessageType.SET_LABEL:
                self._handle_set_label(data)
            elif msg_type == MessageType.SET_GROUP:
                await self._handle_set_group(data)
            elif msg_type == MessageType.CLOSE_SESSION:
                await self._handle_close_session()
            elif msg_type == MessageType.SET_PROJECT:
                await self._handle_late_set_project()
            elif msg_type == MessageType.PING:
                await self._send({"type": MessageType.PONG, "t": data.get("t")})
            elif msg_type == MessageType.REPAINT:
                await self._handle_repaint(data)
            elif msg_type == MessageType.LIST_SESSIONS:
                await self._send_session_list()
            elif msg_type == MessageType.LIST_FILES:
                await self._handle_list_files(data)
            elif msg_type == MessageType.GET_FILE_DIFF:
                await self._handle_get_file_diff(data)
            elif msg_type == MessageType.GET_TREE:
                await self._handle_get_tree(data)
            elif msg_type == MessageType.CLIENT_DIAGNOSTIC:
                logger.warning(
                    "Client diagnostic [%s] from %s: %s",
                    data.get("kind"), self._working_dir, data.get("detail"),
                )
            elif msg_type == MessageType.GET_FILE:
                await self._handle_get_file(data)
            elif msg_type == MessageType.WRITE_FILE:
                await self._handle_write_file(data)
            elif msg_type == MessageType.CREATE_FILE:
                await self._handle_create_file(data)
            elif msg_type == MessageType.SAVE_SESSION:
                await self._handle_save_session(data)
            elif msg_type == MessageType.GET_CHILDREN:
                await self._handle_get_children(data)
            elif msg_type == MessageType.BROWSE_CHILDREN:
                await self._handle_browse_children(data)
            elif msg_type == MessageType.GET_LATEST_PLAN:
                await self._handle_get_latest_plan()
            elif msg_type == MessageType.GET_PLANS_LIST:
                await self._handle_get_plans_list(data)
            elif msg_type == MessageType.CHAT_MESSAGE:
                await self._handle_chat_message(data)
            elif msg_type == MessageType.CHAT_CANCEL:
                await self._handle_chat_cancel()
            elif msg_type == MessageType.PROVIDER_SWITCH:
                await self._handle_provider_switch(data)
            elif msg_type == MessageType.NEOVIM_SPAWN:
                await self._handle_neovim_spawn(data)
            elif msg_type == MessageType.NEOVIM_KILL:
                await self._handle_neovim_kill()
            elif msg_type == MessageType.NEOVIM_INPUT:
                await self._handle_neovim_input(data)
            elif msg_type == MessageType.NEOVIM_RESIZE:
                await self._handle_neovim_resize(data)
            elif msg_type == MessageType.NEOVIM_OPEN_DIFF:
                await self._handle_neovim_open_diff(data)
            elif msg_type == MessageType.COMPACT_PREVIEW_RESOLVED:
                approved = bool(data.get("approved", False))
                if self._compact_preview_future and not self._compact_preview_future.done():
                    self._compact_preview_future.set_result(approved)
            elif msg_type == MessageType.CHAT_CLEAR:
                await self._do_clear()
            elif msg_type == MessageType.AGENT_APPROVE:
                await self._handle_agent_approve(data)
            elif msg_type == MessageType.AGENT_REJECT:
                await self._handle_agent_reject(data)
            elif msg_type == MessageType.AGENT_APPROVE_REPORT:
                await self._handle_agent_approve_report(data)
            elif msg_type == MessageType.AGENT_REJECT_REPORT:
                await self._handle_agent_reject_report(data)
            elif msg_type == MessageType.AGENT_MESSAGE:
                from backend.orchestrator.manager import get_orchestrator_manager
                await get_orchestrator_manager().send_message_to_agent(
                    data.get("agentId", ""),
                    data.get("content", ""),
                )
            elif msg_type == MessageType.DASHBOARD_GET_CONFIG:
                if self._dashboard:
                    await self._dashboard.load_and_send_config()
                    await self._dashboard.load_and_send_data()
            elif msg_type == MessageType.DASHBOARD_GET_DATA:
                if self._dashboard:
                    await self._dashboard.load_and_send_data()
            elif msg_type == MessageType.DASHBOARD_ACTION:
                if self._dashboard:
                    await self._dashboard.handle_action(data)
            elif msg_type == MessageType.PERMISSION_APPROVE:
                from backend.permissions.manager import get_permission_manager
                await get_permission_manager().approve(
                    data.get("requestId", ""),
                    approve_for_session=bool(data.get("approveForSession", False)),
                )
            elif msg_type == MessageType.PERMISSION_DENY:
                from backend.permissions.manager import get_permission_manager
                await get_permission_manager().deny(data.get("requestId", ""))
            else:
                raise ProtocolError.invalid_message(f"Unknown message type: {msg_type}")

        except CADEError as e:
            await self._send(e.to_message())
        except Exception as e:
            logger.exception("Error handling message type %s: %s", msg_type, e)
            await self._send_error(ErrorCode.INTERNAL_ERROR, str(e))

    async def _handle_input(self, data: dict) -> None:
        """Handle terminal input."""
        if self._kiosk_mode or self._session is None:
            return

        session_key = data.get("sessionKey", SessionKey.CLAUDE)
        input_data = data.get("data", "")

        if not input_data:
            return

        # Lazily create manual terminals on first input
        if self._is_manual_session_key(session_key) and not self._session.has_terminal(session_key):
            await self._create_manual_terminal(session_key)

        terminal = self._session.get_terminal(session_key)
        if terminal:
            # Typing takes control of the terminal; the PTY adopts this
            # device's size so the TUI repaints for whoever is driving. A
            # one-tap answer from the phone's queue is not driving, and must
            # not shrink the desktop to the phone's width. Nor is what the
            # terminal emulator sends by itself: both agents ask for focus
            # events, so a tap on a phone's terminal would resize the agent
            # under the desktop and redraw it at the phone's width.
            from backend.terminal.attention import is_user_typing

            driving = not data.get("keepSize") and is_user_typing(input_data)
            if driving and await self._session.claim_control(
                session_key, self._connection_id, self._terminal_sizes.get(session_key)
            ):
                await self._broadcast_pty_size(session_key)
            terminal.input_trace.record(self._input_source(), input_data)
            await terminal.pty.write(input_data)
            # The user is dealing with whatever the agent was waiting on.
            if self._session.attention is not None:
                from backend.terminal.attention import (
                    apply_attention,
                    attention_after_keystroke,
                    broadcast_attention,
                    is_user_typing,
                )

                if not is_user_typing(input_data):
                    return
                after = attention_after_keystroke(self._session.attention)
                if apply_attention(self._session, after, self._session.attention_message if after else None):
                    await broadcast_attention(self._session)

    def _input_source(self) -> str:
        """This connection, as the input trace names it."""
        from backend.terminal.input_trace import client_kind

        return f"{client_kind(self._ws.headers.get('user-agent'))} tab {self._connection_id[:8]}"

    def _handle_set_label(self, data: dict) -> None:
        """The tab was renamed; listings and push notifications use the label."""
        label = data.get("label")
        cleaned = label.strip() if isinstance(label, str) else ""
        self._session_label = cleaned or None
        self._session_label_custom = data.get("labelCustom")
        if self._session is not None and not cleaned:
            self._session.label = None
            self._session.label_custom = False
        self._apply_label()

    def _apply_label(self) -> None:
        """Give the session the name this client reports for its tab.

        A name the user typed replaces whatever the session had. An agent's
        title read by a client never replaces a typed name: every device
        with a tab on the session reports the title it last saw, and a phone
        that has just attached has seen none.
        """
        session = self._session
        if session is None or not self._session_label:
            return
        if self._session_label_custom is True:
            session.label = self._session_label
            session.label_custom = True
        elif not session.label_custom:
            session.label = self._session_label

    async def _handle_close_session(self) -> None:
        """The user closed this tab, so its shell and agent end with it.

        A session outlives a dropped connection on purpose: a reload, an
        upgrade or a sleeping laptop must not kill the agent. A closed tab is
        different, it is the user saying they are done, and leaving the
        session up would keep an agent running where nothing shows it. The
        one exception is another device still attached, which keeps it.
        """
        session = self._session
        if self._kiosk_mode or session is None or not self._session_id:
            return
        if session.connected_clients - {self._ws}:
            return
        logger.info("Tab closed; ending session %s", session.id)
        await get_registry().remove(session.id)

    async def _handle_late_set_project(self) -> None:
        """The project was named after this connection had been set up.

        The handshake is read once, before setup, and cannot be applied to a
        connection already wired to another folder and to no session. Left
        alone the page would believe its tab is attached. Closing makes the
        client reconnect, and a reconnect sends the handshake first.
        """
        logger.warning(
            "SET_PROJECT arrived after setup on %s; closing so the client handshakes again",
            self._working_dir,
        )
        self._closed = True
        await self._ws.close(code=HANDSHAKE_MISSED_CLOSE_CODE, reason="handshake arrived late")

    def _assign_initial_group(self) -> None:
        """Put a new session in the group the tab asked for, else by folder.

        An existing session keeps its group: a stale copy in one browser's
        storage must not undo a move made on another device.
        """
        if self._session is None or not self._is_new_session:
            return
        self._session.group = self._requested_group or (
            get_tab_group_store().group_for_path(self._working_dir)
        )

    async def _handle_set_group(self, data: dict) -> None:
        """The tab was moved to a tab group, or out of one."""
        if self._kiosk_mode or self._session is None:
            return
        group = clean_group_name(data.get("group"))
        if self._session.group == group:
            return
        self._session.group = group
        await broadcast_group(self._session, exclude=self._ws)

    async def _handle_resize(self, data: dict) -> None:
        """Handle terminal resize under the one-size policy."""
        if self._kiosk_mode or self._session is None:
            return

        session_key = data.get("sessionKey", SessionKey.CLAUDE)
        cols = data.get("cols", 80)
        rows = data.get("rows", 24)
        size = TerminalSize(cols=cols, rows=rows)

        # Store size for lazy terminal creation
        self._terminal_sizes[session_key] = size

        # Lazily create manual terminals on first resize
        if self._is_manual_session_key(session_key) and not self._session.has_terminal(session_key):
            await self._create_manual_terminal(session_key)

        if not self._session.has_terminal(session_key):
            return
        applied = await self._session.request_size(session_key, self._connection_id, size)
        if applied:
            await self._broadcast_pty_size(session_key, exclude_self=True)
        else:
            await self._send_pty_size(session_key)

    async def _handle_repaint(self, data: dict) -> None:
        if self._kiosk_mode or self._session is None:
            return
        session_key = data.get("sessionKey", SessionKey.CLAUDE)
        await self._session.nudge_repaint(session_key)

    def _pty_size_message(self, session_key: str) -> dict | None:
        if self._session is None:
            return None
        terminal = self._session.get_terminal(session_key)
        if terminal is None or terminal.size is None:
            return None
        return {
            "type": MessageType.PTY_SIZE,
            "sessionKey": session_key,
            "cols": terminal.size.cols,
            "rows": terminal.size.rows,
            "controller": terminal.controller,
        }

    async def _send_pty_size(self, session_key: str) -> None:
        message = self._pty_size_message(session_key)
        if message is not None:
            await self._send(message)

    async def _broadcast_pty_size(self, session_key: str, exclude_self: bool = False) -> None:
        """Tell every client attached to this session what size the PTY has."""
        message = self._pty_size_message(session_key)
        if message is None or self._session is None:
            return
        for ws in list(self._session.connected_clients):
            if exclude_self and ws is self._ws:
                continue
            try:
                await ws.send_json(message)
            except Exception:  # noqa: BLE001 — a dying peer is its own handler's problem
                pass

    async def _send_session_list(self) -> None:
        from backend.terminal.session_listing import describe_sessions

        await self._send({
            "type": MessageType.SESSION_LIST,
            "sessions": describe_sessions(get_registry(), self._config.cli_agent.adapter_id),
        })

    def _resolve_root(self, root_name: str | None) -> Path:
        """Return the root path for a tree/file request.

        ``root_name`` must be None (project root) or a key in ``_extra_roots``
        populated from dashboard config — arbitrary paths are rejected.
        """
        if root_name and root_name in self._extra_roots:
            return self._extra_roots[root_name]
        return self._working_dir

    async def _handle_get_tree(self, data: dict | None = None) -> None:
        """Handle file tree request."""
        self._note_tree_request(data)
        # Use client override if provided, otherwise use config
        if data and "showIgnored" in data:
            show_ignored = data["showIgnored"]
        else:
            show_ignored = self._user_config.behavior.file_tree.show_ignored if self._user_config else True

        root = self._resolve_root(data.get("root") if data else None)

        # Run in thread pool to avoid blocking the async event loop —
        # scanning large directories (e.g. /home/user with datasets)
        # can take minutes synchronously
        tree = await asyncio.to_thread(
            build_file_tree_cached, root, max_depth=2, respect_gitignore=not show_ignored
        )
        await self._send({
            "type": MessageType.FILE_TREE,
            "data": [node.to_dict() for node in tree],
        })

    # A frontend once re-requested its tree hundreds of times a second while
    # the backend served every one from cache, so the only symptom was CPU and
    # log churn. Warn per burst so the connection and root at fault are named.
    _TREE_STORM_THRESHOLD = 20

    def _note_tree_request(self, data: dict | None) -> None:
        now = time.monotonic()
        if now - self._tree_request_window_start > 1.0:
            if self._tree_request_count > self._TREE_STORM_THRESHOLD:
                logger.warning(
                    "get-tree storm: %d requests in 1s from connection %s "
                    "(working dir %s, request %s)",
                    self._tree_request_count, self._connection_id,
                    self._working_dir, data,
                )
            self._tree_request_window_start = now
            self._tree_request_count = 0
        self._tree_request_count += 1

    async def _handle_get_children(self, data: dict) -> None:
        """Handle lazy-load request for directory children."""
        path = data.get("path", "")
        if data and "showIgnored" in data:
            show_ignored = data["showIgnored"]
        else:
            show_ignored = self._user_config.behavior.file_tree.show_ignored if self._user_config else True

        root = self._resolve_root(data.get("root"))

        children = await asyncio.to_thread(
            build_directory_children,
            root,
            path,
            max_depth=2,
            respect_gitignore=not show_ignored,
        )
        await self._send({
            "type": MessageType.FILE_CHILDREN,
            "path": path,
            "children": [n.to_dict() for n in children],
        })

    async def _handle_browse_children(self, data: dict) -> None:
        """Handle filesystem browse request for project directory selection.

        Unlike get-children, this resolves absolute paths and expands ~,
        allowing navigation anywhere on the filesystem. Used by the
        remote project selector's browse screen.
        """
        raw_path = data.get("path", "~")
        target = Path(raw_path).expanduser().resolve()

        if not target.is_dir():
            await self._send({
                "type": MessageType.BROWSE_CHILDREN,
                "path": raw_path,
                "children": [],
            })
            return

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

        await self._send({
            "type": MessageType.BROWSE_CHILDREN,
            "path": str(target),
            "children": entries,
        })

    async def _handle_get_file(self, data: dict) -> None:
        """Handle file content request."""
        path = data.get("path", "")
        if not path:
            raise ProtocolError.invalid_message("Missing path")

        root = self._resolve_root(data.get("root"))
        payload = read_file_payload(root, path)

        await self._send({"type": MessageType.FILE_CONTENT, **payload})

    async def _handle_list_files(self, data: dict) -> None:
        """Flat file list for fuzzy search; walked off the event loop."""
        from backend.files.listing import list_project_files

        root_name = data.get("root") if data else None
        root = self._resolve_root(root_name)
        files, truncated = await asyncio.get_event_loop().run_in_executor(
            None, list_project_files, root,
        )
        await self._send({
            "type": MessageType.FILE_LIST,
            "root": root_name,
            "files": files,
            "truncated": truncated,
        })

    async def _handle_get_file_diff(self, data: dict) -> None:
        from backend.files.diff import file_diff

        path = data.get("path", "")
        if not path:
            raise ProtocolError.invalid_message("Missing path")
        root = self._resolve_root(data.get("root"))
        result = await file_diff(root, path)
        await self._send({"type": MessageType.FILE_DIFF, **result})

    async def _handle_write_file(self, data: dict) -> None:
        """Handle file write request."""
        path = data.get("path", "")
        content = data.get("content")

        if not path:
            raise ProtocolError.invalid_message("Missing path")

        if content is None:
            raise ProtocolError.invalid_message("Missing content")

        write_file_content(self._working_dir, path, content)

        await self._send({
            "type": MessageType.FILE_WRITTEN,
            "path": path,
        })

    async def _handle_create_file(self, data: dict) -> None:
        """Handle file creation request."""
        path = data.get("path", "")
        content = data.get("content", "")

        if not path:
            raise ProtocolError.invalid_message("Missing path")

        create_file(self._working_dir, path, content)

        await self._send({
            "type": MessageType.FILE_CREATED,
            "path": path,
        })

    async def _handle_save_session(self, data: dict) -> None:
        """Handle session save request."""
        state = data.get("state", {})
        save_session(
            self._working_dir, state, getattr(self, "_dashboard_filename", None),
        )

    async def _handle_get_plans_list(self, data: dict | None = None) -> None:
        """List active plan and handoff docs for the current project.

        Plans live in ``docs/plans/*.md`` and handoffs in
        ``docs/plans/handoff/*.md`` (where ``/compact`` writes them). Both are
        scanned relative to the project root so the Plans & Handoffs pane can
        show what's in flight and let the user open or resume any of them.
        """
        root = self._resolve_root(data.get("root") if data else None)

        def _entry(path: Path) -> dict:
            try:
                mtime = path.stat().st_mtime
            except OSError:
                mtime = 0.0
            return {
                "name": path.name,
                "relPath": str(path.relative_to(root)),
                "modified": mtime,
                "title": doc_title(path),
            }

        plans_dir = root / "docs" / "plans"
        handoff_dir = plans_dir / "handoff"

        # docs/plans/*.md (top level only) — README indexes aren't work items
        plans = [
            _entry(p)
            for p in plans_dir.glob("*.md")
            if p.is_file() and p.name.lower() != "readme.md"
        ] if plans_dir.is_dir() else []

        handoffs = [
            _entry(p) for p in handoff_dir.glob("*.md") if p.is_file()
        ] if handoff_dir.is_dir() else []

        plans.sort(key=lambda e: e["modified"], reverse=True)
        handoffs.sort(key=lambda e: e["modified"], reverse=True)

        # The most recently written handoff is the live one to resume from.
        if handoffs:
            handoffs[0]["isLatest"] = True

        await self._send({
            "type": MessageType.PLANS_LIST,
            "root": str(root),
            "plans": plans,
            "handoffs": handoffs,
        })

    async def _handle_get_latest_plan(self) -> None:
        """Handle request for plan file associated with current project.

        Finds the Claude Code session for this project and opens its specific
        plan file. Returns nothing if no plan is found for the current project.
        """
        import asyncio
        import sys
        from backend.wsl.paths import get_wsl_home_as_windows_path
        from backend.cc_session_resolver import resolve_project_to_slug
        from backend.claude_profiles import claude_dir_for

        # On Windows, look in WSL home directory
        if sys.platform == "win32":
            # Run subprocess in thread to avoid blocking event loop
            wsl_home = await asyncio.to_thread(get_wsl_home_as_windows_path)
            if wsl_home:
                plans_dir = Path(wsl_home) / ".claude" / "plans"
            else:
                plans_dir = Path.home() / ".claude" / "plans"
        else:
            # A project under a Claude profile writes its plans into that profile
            plans_dir = claude_dir_for(self._working_dir) / "plans"

        if not plans_dir.exists():
            logger.debug("Plans directory does not exist: %s", plans_dir)
            return

        # Try to find the plan file for this specific project's CC session
        plan_file = None
        slug = await asyncio.to_thread(resolve_project_to_slug, self._working_dir)
        logger.debug(
            "Plan lookup: working_dir=%s, resolved_slug=%s",
            self._working_dir,
            slug,
        )
        if slug:
            session_plan = plans_dir / f"{slug}.md"
            if session_plan.exists():
                plan_file = session_plan
                logger.info("Found session-specific plan file: %s", plan_file)
                # Associate this CC session slug with this connection for targeted routing
                get_connection_registry().set_cc_session_slug(self._ws, slug)

        # No fallback - only show the plan for this specific project
        if plan_file is None:
            logger.info("No plan found for project: %s (slug=%s)", self._working_dir, slug)
            return

        try:
            content = plan_file.read_text(encoding="utf-8")
        except Exception as e:
            logger.exception("Failed to read plan file: %s", e)
            return

        file_type = get_file_type(str(plan_file))

        await self._send({
            "type": MessageType.VIEW_FILE,
            "path": str(plan_file),
            "content": content,
            "fileType": file_type,
            "isPlan": True,
        })

    # --- Chat handlers ---

    async def _handle_chat_cancel(self) -> None:
        """Cancel the in-progress chat stream."""
        if self._chat_task is not None and not self._chat_task.done():
            self._chat_task.cancel()
            try:
                await self._chat_task
            except asyncio.CancelledError:
                pass
            self._chat_task = None
            await self._send({
                "type": MessageType.CHAT_STREAM,
                "event": "done",
                "cancelled": True,
            })

    async def _handle_agent_approve(self, data: dict) -> None:
        """Approve a pending agent to start execution."""
        agent_id = data.get("agentId", "")
        if not agent_id:
            return
        from backend.orchestrator.manager import get_orchestrator_manager
        await get_orchestrator_manager().approve_agent(agent_id)

    async def _handle_agent_reject(self, data: dict) -> None:
        """Reject a pending agent."""
        agent_id = data.get("agentId", "")
        if not agent_id:
            return
        from backend.orchestrator.manager import get_orchestrator_manager
        await get_orchestrator_manager().reject_agent(agent_id)

    async def _handle_agent_approve_report(self, data: dict) -> None:
        """Approve an agent's report."""
        agent_id = data.get("agentId", "")
        if not agent_id:
            return
        from backend.orchestrator.manager import get_orchestrator_manager
        await get_orchestrator_manager().approve_report(agent_id)

    async def _handle_agent_reject_report(self, data: dict) -> None:
        """Reject an agent's report."""
        agent_id = data.get("agentId", "")
        if not agent_id:
            return
        from backend.orchestrator.manager import get_orchestrator_manager
        await get_orchestrator_manager().reject_report(agent_id)

    CADE_MODE_COMMANDS = MODE_SLASH_MAP

    def _try_load_skill(self, content: str) -> tuple[str, str]:
        """Check if content starts with /<skillname> and load the skill.

        Returns (remaining_message, skill_content) if skill found, else (original, "").
        The remaining_message is the part after the /<skillname> prefix (stripped of leading space).
        Checks bundled skills first, then user skills.
        """
        if not content.startswith("/"):
            return ("", "")

        # Extract skill name: /handoff → "handoff", /handoff arg → "handoff"
        parts = content[1:].split(maxsplit=1)
        skill_name = parts[0].lower()
        remaining = parts[1] if len(parts) > 1 else ""

        # Check bundled first, then user (bundled takes precedence)
        skill_path = BUNDLED_SKILLS_DIR / skill_name / "SKILL.md"
        if not skill_path.exists():
            skill_path = Path.home() / ".claude" / "skills" / skill_name / "SKILL.md"
            if not skill_path.exists():
                return (remaining, "")

        try:
            skill_text = skill_path.read_text()
            # Strip frontmatter (--- ... ---) if present
            import re
            fm_match = re.match(r"^---\n.*?\n---\n", skill_text, re.DOTALL)
            if fm_match:
                skill_text = skill_text[fm_match.end():]
            return (remaining, skill_text.strip())
        except Exception:
            return ("", "")

    async def _handle_mode_switch(self, mode: str) -> None:
        """Switch the active provider's mode and notify the client."""
        self._current_mode = mode
        from backend.permissions.manager import get_permission_manager
        get_permission_manager().set_mode(mode, connection_id=self._connection_id)

        provider = None
        if self._provider_registry is not None:
            provider = self._provider_registry.get_default()

        if provider is not None and hasattr(provider, "set_mode"):
            provider.set_mode(mode)

        await self._send({
            "type": MessageType.CHAT_MODE_CHANGE,
            "mode": mode,
            "orchestrator": self._orchestrator_on,
        })

    async def _handle_orchestrator_toggle(self) -> None:
        """Toggle orchestrator overlay on/off without changing the current mode."""
        from backend.orchestrator.mcp_config import orchestrator_available

        if not self._orchestrator_on and not orchestrator_available():
            await self._send({
                "type": MessageType.CHAT_STREAM,
                "event": "error",
                "message": (
                    "Orchestrator mode needs spawn_agent, which is turned off in "
                    "~/.cade/providers.toml ([tools] disabled)."
                ),
            })
            return
        self._orchestrator_on = not self._orchestrator_on
        from backend.permissions.manager import get_permission_manager
        get_permission_manager().set_orchestrator(self._orchestrator_on, connection_id=self._connection_id)

        provider = None
        if self._provider_registry is not None:
            provider = self._provider_registry.get_default()

        # Notify the provider so its tool set reflects the new orchestrator state
        if provider is not None and hasattr(provider, "set_orchestrator"):
            provider.set_orchestrator(self._orchestrator_on)

        # Turning off: kill any worker agents this connection owns
        if not self._orchestrator_on:
            from backend.orchestrator.manager import get_orchestrator_manager
            await get_orchestrator_manager().kill_connection_agents(self._connection_id)

        await self._send({
            "type": MessageType.CHAT_MODE_CHANGE,
            "mode": self._current_mode,
            "orchestrator": self._orchestrator_on,
        })

    async def _handle_chat_message(self, data: dict) -> None:
        """Handle a chat message from the client."""
        content = data.get("content", "").strip()
        if not content:
            return

        # Intercept CADE-native mode commands before forwarding to provider
        # Orchestrator toggle — works in any mode
        if content in ("/orch", "/orchestrator"):
            await self._handle_orchestrator_toggle()
            return

        if content in self.CADE_MODE_COMMANDS:
            await self._handle_mode_switch(self.CADE_MODE_COMMANDS[content])
            return

        # /clear: wipe session immediately, no handoff
        if content == "/clear":
            await self._do_clear()
            return

        # /compact: generate handoff summary then reset session
        if content == "/compact":
            _, skill_content = self._try_load_skill("/handoff")
            content = skill_content if skill_content else "Summarise this session concisely as a handoff so another agent can continue."
            self._compact_pending = True

        # Intercept skill invocations: /<skillname> anywhere in the message
        # Supports both "/skill-name args" at the start and inline "use /skill-name to ..."
        elif "/" in content:
            import re
            if content.startswith("/"):
                remaining, skill_content = self._try_load_skill(content)
                if skill_content:
                    content = skill_content + ("\n\n" + remaining if remaining else "")
            else:
                # Inline invocation: extract the first /word pattern that matches a skill
                m = re.search(r"(?<!\S)/(\w[\w-]*)", content)
                if m:
                    candidate = "/" + m.group(1)
                    surrounding = (content[:m.start()] + " " + content[m.end():]).strip()
                    _, skill_content = self._try_load_skill(candidate)
                    if skill_content:
                        content = skill_content + ("\n\n" + surrounding if surrounding else "")
            # Unknown slash command — pass through as-is (LLM handles it)

        provider_id = data.get("providerId")

        # Get or create chat session
        session_key = self._session_id or id(self)
        chat_registry = get_chat_registry()
        if self._chat_session is None:
            self._chat_session = chat_registry.get_or_create(
                str(session_key),
                provider_name=provider_id or "",
            )

        # Cancel any in-progress stream
        if self._chat_task is not None and not self._chat_task.done():
            self._chat_task.cancel()
            try:
                await self._chat_task
            except asyncio.CancelledError:
                pass

        # Resolve provider
        provider = None
        if self._provider_registry is not None:
            if provider_id:
                provider = self._provider_registry.get(provider_id)
            if provider is None:
                provider = self._provider_registry.get_default()

        if provider is None:
            await self._send({
                "type": MessageType.CHAT_STREAM,
                "event": "error",
                "message": "No provider configured. Add providers to ~/.cade/providers.toml",
            })
            return

        self._chat_session.add_user_message(content)

        # Launch streaming task
        self._chat_task = asyncio.create_task(
            self._stream_chat_response(provider)
        )

    async def _stream_chat_response(self, provider) -> None:
        """Stream a chat response from the provider to the client."""
        if self._chat_session is None:
            return

        self._chat_session.start_response()

        try:
            messages = self._chat_session.get_messages()
            system_prompt = compose_prompt(self._current_mode, self._working_dir, orchestrator=self._orchestrator_on)
            async for event in provider.stream_chat(messages, system_prompt):
                if self._closed:
                    break

                if isinstance(event, SystemInfo):
                    # CADE owns the slash-command list (rules + native + bundled
                    # + ~/.claude/skills/). The provider's own list is ignored so
                    # LiteLLM and Claude Code paths show the same options.
                    await self._send({
                        "type": MessageType.CHAT_STREAM,
                        "event": "system-info",
                        "model": event.model,
                        "sessionId": event.session_id,
                        "tools": event.tools,
                        "slashCommands": build_slash_commands(),
                        "version": event.version,
                        "modes": {
                            name: {"label": cfg.label, "color": cfg.color}
                            for name, cfg in MODES.items()
                        },
                        "contextBudget": _resolve_context_budget(provider, event.model),
                    })
                elif isinstance(event, TextDelta):
                    self._chat_session.append_response_chunk(event.content)
                    await self._send({
                        "type": MessageType.CHAT_STREAM,
                        "event": "text-delta",
                        "content": event.content,
                    })
                elif isinstance(event, ThinkingDelta):
                    await self._send({
                        "type": MessageType.CHAT_STREAM,
                        "event": "thinking-delta",
                        "content": event.content,
                    })
                elif isinstance(event, ToolUseStart):
                    await self._send({
                        "type": MessageType.CHAT_STREAM,
                        "event": "tool-use-start",
                        "toolId": event.tool_id,
                        "toolName": event.tool_name,
                        "toolInput": event.tool_input,
                    })
                elif isinstance(event, ToolResult):
                    await self._send({
                        "type": MessageType.CHAT_STREAM,
                        "event": "tool-result",
                        "toolId": event.tool_id,
                        "toolName": event.tool_name,
                        "status": event.status,
                        "content": event.content[:2000] if event.content else "",
                    })
                elif isinstance(event, ChatDone):
                    await self._send(_done_frame(event))
                elif isinstance(event, ChatError):
                    await self._send({
                        "type": MessageType.CHAT_STREAM,
                        "event": "error",
                        "message": event.message,
                    })

        except asyncio.CancelledError:
            logger.debug("Chat stream cancelled")
            self._compact_pending = False
            if provider is not None:
                await provider.cancel()
        except Exception as e:
            logger.exception("Chat stream error: %s", e)
            self._compact_pending = False
            await self._send({
                "type": MessageType.CHAT_STREAM,
                "event": "error",
                "message": str(e),
            })
        finally:
            self._chat_session.finish_response()
            if self._compact_pending:
                self._compact_pending = False
                self._compact_task = asyncio.create_task(self._do_compact())

    async def _do_compact(self) -> None:
        """Write handoff to file, show preview for approval, then reset session."""
        if self._chat_session is None:
            return

        # Pull the just-generated handoff text from the last assistant turn
        handoff_text = ""
        for msg in reversed(self._chat_session.get_messages()):
            if msg.role == "assistant":
                handoff_text = msg.content
                break

        # Write handoff file
        file_path: Path | None = None
        rel_path: str | None = None
        if self._working_dir and handoff_text:
            import datetime
            slug = datetime.datetime.now().strftime("compact-%Y-%m-%d-%H%M")
            handoff_dir = Path(self._working_dir) / "docs" / "plans" / "handoff"
            handoff_dir.mkdir(parents=True, exist_ok=True)
            file_path = handoff_dir / f"{slug}.md"
            file_path.write_text(handoff_text)
            rel_path = str(file_path.relative_to(self._working_dir))
            # Refresh the Plans & Handoffs pane so the new handoff shows up live.
            await self._handle_get_plans_list({})

        # Send preview and wait for user approval
        self._compact_preview_future = asyncio.get_event_loop().create_future()
        await self._send({
            "type": MessageType.COMPACT_PREVIEW,
            "filePath": rel_path,
            "content": handoff_text,
        })

        try:
            approved = await self._compact_preview_future
        except asyncio.CancelledError:
            return
        finally:
            self._compact_preview_future = None

        if not approved:
            return

        # Reset session, seed new one with opening message
        registry = get_chat_registry()
        session_key = str(self._session_id or id(self))
        provider_name = self._chat_session.provider_name
        registry.remove(session_key)
        new_session = registry.get_or_create(session_key, provider_name=provider_name)

        if handoff_text:
            new_session.add_assistant_message(handoff_text)

        opening = (
            f"Here's the handoff from the last session — `{rel_path}`. "
            "Review it, let me know if anything's unclear, and tell me what to tackle first."
            if rel_path else
            "Here's the handoff from the last session. Review it, let me know if anything's unclear, and tell me what to tackle first."
        )
        self._chat_session = new_session

        await self._send({
            "type": MessageType.CHAT_COMPACT,
            "context": opening,
            "filePath": rel_path,
        })

    async def _do_clear(self) -> None:
        """Wipe the current session immediately with no handoff."""
        registry = get_chat_registry()
        session_key = str(self._session_id or id(self))
        provider_name = self._chat_session.provider_name if self._chat_session else ""
        registry.remove(session_key)
        self._chat_session = registry.get_or_create(session_key, provider_name=provider_name)
        await self._send({
            "type": MessageType.CHAT_COMPACT,
            "context": "",
            "filePath": None,
        })

    async def _handle_provider_switch(self, data: dict) -> None:
        """Handle provider switch request."""
        provider_id = data.get("providerId", "")
        if not provider_id:
            return

        if self._provider_registry is not None:
            provider = self._provider_registry.get(provider_id)
            if provider is not None:
                if self._chat_session is not None:
                    self._chat_session.provider_name = provider_id
                logger.info("Switched to provider: %s", provider_id)
            else:
                await self._send_error(
                    ErrorCode.INTERNAL_ERROR,
                    f"Unknown provider: {provider_id}",
                )

    # --- Neovim handlers ---

    async def _handle_neovim_spawn(self, data: dict) -> None:
        """Spawn a Neovim instance for this session."""
        if self._kiosk_mode:
            return
        if self._session_id is None:
            await self._send_error(ErrorCode.INTERNAL_ERROR, "No session ID")
            return

        file_path = data.get("filePath")

        manager = get_neovim_manager()
        try:
            # Kill existing instance when opening a specific file so we get
            # a fresh Neovim with that file instead of reusing the old one
            if file_path:
                await manager.kill(self._session_id)

            cols = data.get("cols", 80)
            rows = data.get("rows", 24)
            instance = await manager.spawn(
                self._session_id,
                self._working_dir,
                TerminalSize(cols=cols, rows=rows),
                file_path=file_path,
            )

            # Wire send callback so manager can push diff notifications
            instance.send_callback = self._send

            # Start forwarding Neovim PTY output to the client
            task = asyncio.create_task(
                self._neovim_output_loop(self._session_id)
            )
            instance.output_task = task

            await self._send({
                "type": MessageType.NEOVIM_READY,
                "pid": instance.pty.pid,
            })

        except FileNotFoundError:
            logger.warning("Neovim not found on PATH")
            await self._send_error(
                ErrorCode.NEOVIM_NOT_FOUND,
                "Neovim (nvim) is not installed or not on PATH",
            )
        except Exception as e:
            logger.exception("Failed to spawn Neovim: %s", e)
            await self._send_error(
                ErrorCode.NEOVIM_SPAWN_FAILED,
                f"Failed to spawn Neovim: {e}",
            )

    async def _handle_neovim_open_diff(self, data: dict) -> None:
        """Open a diff split in Neovim for the given file path."""
        if self._session_id is None:
            return
        file_path = data.get("filePath")
        if not file_path:
            return
        manager = get_neovim_manager()
        await manager.open_diff(self._working_dir, Path(file_path))

    async def _handle_neovim_kill(self) -> None:
        """Kill the Neovim instance for this session."""
        if self._session_id is None:
            return
        manager = get_neovim_manager()
        await manager.kill(self._session_id)

    async def _handle_neovim_input(self, data: dict) -> None:
        """Forward terminal input to Neovim."""
        if self._session_id is None:
            return
        manager = get_neovim_manager()
        instance = manager.get(self._session_id)
        if instance is not None and instance.is_alive():
            input_data = data.get("data", "")
            if input_data:
                await instance.pty.write(input_data)

    async def _handle_neovim_resize(self, data: dict) -> None:
        """Resize the Neovim terminal."""
        if self._session_id is None:
            return
        manager = get_neovim_manager()
        instance = manager.get(self._session_id)
        if instance is not None and instance.is_alive():
            cols = data.get("cols", 80)
            rows = data.get("rows", 24)
            await instance.pty.resize(cols, rows)

    async def _neovim_output_loop(self, session_id: str) -> None:
        """Read Neovim PTY output and send to client."""
        manager = get_neovim_manager()
        instance = manager.get(session_id)
        if instance is None:
            return

        try:
            async for data in instance.pty.read():
                if self._closed:
                    break
                await self._send({
                    "type": MessageType.NEOVIM_OUTPUT,
                    "data": data,
                })
        except Exception as e:
            if not self._closed:
                logger.exception("Neovim output error: %s", e)

        # Neovim process exited
        if not self._closed:
            await self._send({
                "type": MessageType.NEOVIM_EXITED,
                "exitCode": -1,
            })

    async def _suppress_timeout(self, timeout: float) -> None:
        """Force-end output suppression after timeout, independent of PTY output.

        Without this, the suppression timeout in _deliver_chunk only triggers
        when new data arrives — if the shell goes quiet after its initial prompt,
        the check never runs and the frontend never receives output.
        """
        try:
            await asyncio.sleep(timeout)
            if not self._suppress_output or self._closed:
                return

            logger.info("Output suppression timed out after %.1fs, flushing buffer", timeout)
            self._suppress_output = False

            if self._suppress_buffer:
                buffered = "".join(self._suppress_buffer)
                self._suppress_buffer.clear()
                await self._send({
                    "type": MessageType.OUTPUT,
                    "data": buffered,
                    "sessionKey": SessionKey.CLAUDE,
                })
        except asyncio.CancelledError:
            pass

    def _cancel_suppress_timeout(self) -> None:
        """Cancel the suppression timeout task if still running."""
        if self._suppress_timeout_task is not None:
            self._suppress_timeout_task.cancel()
            self._suppress_timeout_task = None

    async def _attach_terminal(self, session_key: str) -> None:
        """Subscribe this client to a terminal's output and catch it up.

        Warm attach (the client told us the last seq it saw and the buffer
        still holds everything after it): replay just the missed chunks as
        ordinary output frames. Cold attach: send the whole sanitized
        scrollback as SESSION_RESTORED so the client resets and redraws. A
        brand-new session's buffered startup output goes through the normal
        chunk path instead, so startup suppression still applies to it.
        """
        if self._session is None or session_key in self._subscribers:
            return
        terminal = self._session.get_terminal(session_key)
        if terminal is None:
            return
        terminal.ensure_reader()

        sub, replay = terminal.subscribe(self._client_seqs.get(session_key))
        self._subscribers[session_key] = sub
        delivered_seq = self._client_seqs.get(session_key, 0)

        if replay is None and self._is_new_session:
            replay = list(terminal.scrollback)
            delivered_seq = 0
        if replay is None:
            scrollback = terminal.get_scrollback()
            if scrollback:
                restored: dict = {
                    "type": MessageType.SESSION_RESTORED,
                    "sessionId": self._session_id,
                    "scrollback": scrollback,
                    "sessionKey": session_key,
                    "seq": terminal.last_seq,
                }
                # The size the scrollback was drawn for. A client replaying it
                # at any other width gets a scrambled screen, and a tab that
                # is hidden when it reconnects has no size of its own yet.
                if terminal.size is not None:
                    restored["cols"] = terminal.size.cols
                    restored["rows"] = terminal.size.rows
                await self._send(restored)
            delivered_seq = terminal.last_seq
            # The buffer no longer starts at the beginning, so the replayed
            # stream may have been drawn for a different screen: ask the
            # TUI for a clean frame.
            if terminal.first_seq > 1 and terminal.controller in (None, self._connection_id):
                await self._session.nudge_repaint(session_key)
        else:
            for seq, chunk in replay:
                await self._deliver_chunk(session_key, seq, chunk)
                delivered_seq = seq

        await self._send_pty_size(session_key)
        if self._session.attention is not None:
            from backend.terminal.attention import attention_message, ensure_working_watch

            await self._send(attention_message(self._session))
            ensure_working_watch(self._session)
        if self._session.pull_request is not None:
            from backend.pull_requests import pr_message

            await self._send(pr_message(self._session))
        # A tab knows which handoff it was opened on and says so each time it
        # connects. The session takes it once: after a backend restart the
        # tab's word is all there is, and a later choice is not overwritten.
        if self._session.handoff is None and self._requested_handoff:
            self._session.handoff = self._requested_handoff
        # Read now, not at the next poll: a tab that has just attached is
        # being looked at, and what it had may predate a long absence.
        from backend.session_context import context_message, get_session_context_monitor

        if self._session.context is not None:
            await self._send(context_message(self._session))
        get_session_context_monitor().refresh_soon(self._session)

        task = asyncio.create_task(self._drain_output(session_key, sub, delivered_seq))
        self._output_tasks[session_key] = task

    async def _drain_output(
        self, session_key: str, sub: OutputSubscriber, delivered_seq: int
    ) -> None:
        """Forward a terminal's live output to this client until it ends."""
        if self._session is None:
            return
        terminal = self._session.get_terminal(session_key)
        if terminal is None:
            return

        try:
            async for item in sub:
                if self._closed:
                    break
                if item is None:
                    break
                seq, data = item
                # Chunks published between subscribe() and the end of replay
                # arrive on the queue as well; skip what was already sent.
                if seq <= delivered_seq:
                    continue
                # A TUI redraw lands as a burst of small PTY reads. Everything
                # already queued goes out as one frame: fewer JSON messages
                # and fewer xterm writes for the same bytes.
                parts = [data]
                while not sub.queue.empty():
                    nxt = sub.queue.get_nowait()
                    if nxt is None:
                        sub.queue.put_nowait(None)
                        break
                    seq, more = nxt
                    parts.append(more)
                delivered_seq = seq
                await self._deliver_chunk(session_key, seq, "".join(parts))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            if not self._closed:
                logger.exception("PTY output error for %s: %s", session_key, e)
            return

        if self._closed:
            return
        self._subscribers.pop(session_key, None)

        if sub.dropped:
            # Fell too far behind: resync from the full scrollback.
            logger.warning("Client lagged on %s; cold reattach", session_key)
            self._client_seqs.pop(session_key, None)
            self._output_tasks.pop(session_key, None)
            await self._attach_terminal(session_key)
            return

        # PTY reached EOF — notify client if process died without producing output
        if terminal.last_seq == 0:
            logger.error(
                "PTY for %s exited without producing any output", session_key,
            )
            error_msg = "Terminal process exited without producing output. The shell may have failed to start."
            # Write visible red error text to the terminal so the user sees it
            ansi_error = (
                "\r\n\x1b[1;31m"
                f"Error: {error_msg}"
                "\x1b[0m\r\n"
            )
            await self._send({
                "type": MessageType.OUTPUT,
                "data": ansi_error,
                "sessionKey": session_key,
            })
            await self._send({
                "type": MessageType.PTY_EXITED,
                "code": ErrorCode.PTY_EXITED,
                "message": error_msg,
                "sessionKey": session_key,
            })

    async def _deliver_chunk(self, session_key: str, seq: int, data: str) -> None:
        """Send one output chunk, honouring startup suppression on the agent terminal."""
        if session_key == SessionKey.CLAUDE and self._suppress_output:
            # Detect Claude startup via:
            # - Alternate screen buffer: \x1b[?1049h or \x1b[?47h
            # - Clear screen: \x1b[2J (often with \x1b[H cursor home)
            # - Claude logo start (the block characters)
            claude_detected = (
                "\x1b[?1049h" in data
                or "\x1b[?47h" in data
                or "\x1b[2J" in data
                or "▐▛███▜▌" in data
            )

            # Detect if Claude command failed (not installed)
            command_not_found = (
                "command not found" in data
                or "not found" in data.lower()
            )

            timed_out = (
                self._suppress_start_time
                and time.monotonic() - self._suppress_start_time > 4.0
            )

            if claude_detected or timed_out or command_not_found:
                self._suppress_output = False
                self._cancel_suppress_timeout()
                # Flush buffered output so error messages are visible
                if self._suppress_buffer:
                    buffered = "".join(self._suppress_buffer)
                    self._suppress_buffer.clear()
                    if not claude_detected:
                        # Send buffered shell output on timeout or error
                        await self._send({
                            "type": MessageType.OUTPUT,
                            "data": buffered,
                            "sessionKey": session_key,
                        })

                # If Claude isn't installed, show helpful message
                if command_not_found:
                    help_message = (
                        "\r\n\x1b[33m"
                        "Claude Code is not installed or not in PATH.\r\n"
                        "To install: npm install -g @anthropics/claude-code\r\n"
                        "Or disable auto-start: export CADE_AUTO_START_CLAUDE=false\r\n"
                        "\x1b[0m"
                    )
                    await self._send({
                        "type": MessageType.OUTPUT,
                        "data": help_message,
                        "sessionKey": session_key,
                    })

                # Fall through to send this chunk
            else:
                self._suppress_buffer.append(data)
                return  # Keep suppressing

        await self._send({
            "type": MessageType.OUTPUT,
            "data": data,
            "sessionKey": session_key,
            "seq": seq,
        })

    async def _deferred_claude_start(self) -> None:
        """Run WSL network check in background and start Claude when ready.

        Keeps the WebSocket responsive while waiting for WSL networking.
        """
        try:
            await self._send_status("Checking WSL network...")

            from backend.wsl.health import wait_for_wsl_network
            network_timeout = (
                self._user_config.behavior.session.network_timeout
                if self._user_config
                else 15.0
            )
            ready, msg = await asyncio.get_event_loop().run_in_executor(
                None,
                wait_for_wsl_network,
                network_timeout,
                1.0,
            )

            if ready:
                logger.info("WSL network ready, starting Claude Code")
            else:
                logger.warning(
                    "WSL network not ready after %.1fs, starting Claude Code anyway: %s",
                    network_timeout, msg,
                )

            if self._closed or self._session is None:
                return

            from backend.terminal.agent_launch import build_launch_command

            mcp_path = self._cli_pty_env.get("CADE_CLI_MCP_CONFIG")
            cmd = build_launch_command(
                None if self._resume_plan else self._initial_prompt,
                self._cli_agent,
                mcp_path,
                resume_on_exit=self._auto_resume_handoff,
                resume_conversation=self._resume_conversation or self._session.cursor_chat_id,
            )
            await self._session.pty.write(cmd + "\n")
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.exception("Deferred Claude start failed: %s", e)

    def _queue_file_changes(self, batch: list[FileChangeEvent]) -> None:
        if not self._closed:
            self._file_changes.put_nowait(batch)

    async def _forward_file_changes(self) -> None:
        """Send this connection's share of the project's file changes.

        Runs per connection, apart from the shared watch loop, so a slow or
        dead socket holds up only its own tab.
        """
        try:
            while not self._closed:
                # Bursts that queued up while the previous send was in flight
                # go out together, so a backed-up socket catches up in one frame.
                events = await self._file_changes.get()
                while not self._file_changes.empty():
                    events = events + self._file_changes.get_nowait()
                if self._dashboard is not None:
                    for event in events:
                        try:
                            self._dashboard.on_data_source_file_change(event)
                        except Exception:
                            logger.exception("Dashboard file-change hook failed")
                await self._send({
                    "type": MessageType.FILE_CHANGES,
                    "changes": [event.to_dict() for event in events],
                })
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.warning("Stopped forwarding file changes: %s", e)


async def websocket_handler(websocket: WebSocket, config: "Config") -> None:
    """Handle a WebSocket connection."""
    handler = ConnectionHandler(websocket, config)
    await handler.handle()
