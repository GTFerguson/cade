"""Shared pytest fixtures for CADE backend tests."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Generator

import pytest


@pytest.fixture(autouse=True)
def _isolate_global_state(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Reset process-wide singletons and opt out of CLI orchestrator wiring.

    Without this, any test that drives a connection's ``_setup`` would read the
    developer's real ``~/.cade/providers.toml`` (which may declare a Minimax
    worker), flip on autonomous permissions, and write a real MCP config under
    ``~/.cade`` — coupling unrelated tests to local machine state and leaking
    permission flags into later tests. Tests that exercise the wiring re-enable
    it by clearing ``CADE_CLI_ORCHESTRATOR`` themselves.
    """
    monkeypatch.setenv("CADE_CLI_ORCHESTRATOR", "false")

    # A developer with a real tracker key in ~/.cade/.env must not have tests
    # send queries to their tracker. Tests of the reader pass their own fake.
    import backend.linear as linear_mod

    monkeypatch.setattr(linear_mod, "api_key", lambda: None)

    # A developer running tests from a profiled Claude session, or with a real
    # ~/.config/cade/claude.toml, must not change which Claude directory tests see.
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    import backend.claude_profiles as profiles_mod

    monkeypatch.setattr(profiles_mod, "_profiles_file", lambda: None)

    # Session setup writes Codex's notify into the user-level Codex config;
    # tests point it at a folder that does not exist, so nothing is written.
    # Tests of that write patch it again with their own path.
    import backend.terminal.cli_agent_adapters as adapters_mod

    no_codex = Path(tempfile.gettempdir()) / "cade-tests-no-codex" / ".codex" / "config.toml"
    monkeypatch.setattr(adapters_mod, "_codex_config_path", lambda: no_codex)

    # A stopping registry saves its sessions for reopening; tests must not
    # write theirs into the developer's real ~/.cade/sessions.json.
    import backend.terminal.session_store as store_mod

    monkeypatch.setattr(
        store_mod,
        "_store",
        store_mod.SessionStore(Path(tempfile.mkdtemp(prefix="cade-tests-sessions-"))),
    )

    import backend.orchestrator.manager as orch_mod
    import backend.permissions.manager as perm_mod
    import core.backend.providers.config as providers_mod

    for mod, attr in (
        (perm_mod, "_manager"),
        (orch_mod, "_instance"),
        (providers_mod, "_providers_config"),
    ):
        setattr(mod, attr, None)
    try:
        yield
    finally:
        for mod, attr in (
            (perm_mod, "_manager"),
            (orch_mod, "_instance"),
            (providers_mod, "_providers_config"),
        ):
            setattr(mod, attr, None)

        # Tests that drive a connection's ``_setup`` without ``_cleanup`` leave
        # its directory registered; stop those watchers so they don't fan
        # events into later tests.
        import backend.project_services as project_services_mod

        for services in list(project_services_mod._projects.values()):
            services._stop()
        project_services_mod._projects.clear()


@pytest.fixture
def temp_dir() -> Generator[Path, None, None]:
    """Create a temporary directory for test files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def mock_wsl_path() -> Path:
    """Return a mock WSL-mounted Windows path."""
    return Path("/mnt/c/Users/testuser/Documents/project")


@pytest.fixture
def mock_native_path() -> Path:
    """Return a mock native Linux path."""
    return Path("/home/testuser/project")


@pytest.fixture
def api_client(temp_dir: Path):
    """The HTTP app on a fresh session registry: (TestClient, registry)."""
    from unittest.mock import AsyncMock, patch

    from fastapi.testclient import TestClient

    from backend.config import Config, set_config
    from backend.main import create_app
    from backend.push import PushService, set_push_service
    from backend.terminal.sessions import SessionRegistry, set_registry

    config = Config(
        port=0, host="127.0.0.1", working_dir=temp_dir, shell_command="bash",
        auto_start_claude=False, auto_open_browser=False, dummy_mode=True,
    )
    set_config(config)
    registry = SessionRegistry()
    set_registry(registry)
    set_push_service(PushService(temp_dir / "push"))
    with patch("backend.main.unify_sessions"), patch(
        "backend.main._check_wsl_health_async", new_callable=AsyncMock
    ):
        app = create_app(config)
        yield TestClient(app), registry
    set_registry(SessionRegistry())
    set_push_service(None)
