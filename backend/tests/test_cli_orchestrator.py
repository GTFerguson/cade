"""Tests for Claude Code CLI orchestrator wiring."""

from __future__ import annotations

import json
from pathlib import Path
from textwrap import dedent
from unittest.mock import patch

import pytest

from backend.orchestrator.mcp_config import (
    cli_orchestrator_enabled,
    mcp_config_path,
    prepare_cli_orchestrator_env,
    write_mcp_config,
)
from core.backend.providers.config import (
    ProviderConfig,
    ProvidersConfig,
    load_providers_config,
    resolve_worker_provider,
)


def test_resolve_worker_provider_prefers_worker_provider(tmp_path: Path):
    config_file = tmp_path / "providers.toml"
    config_file.write_text(dedent("""\
        default = "mistral"
        worker_provider = "minimax"

        [provider.mistral]
        type = "api"
        model = "mistral/large"

        [provider.minimax]
        type = "api"
        model = "minimax/MiniMax-M2.7"
    """))

    cfg = load_providers_config(config_file)
    worker = resolve_worker_provider(cfg)
    assert worker is not None
    assert worker.name == "minimax"


def test_cli_orchestrator_disabled_when_no_api_provider(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("CADE_CLI_ORCHESTRATOR", raising=False)
    config_file = tmp_path / "providers.toml"
    config_file.write_text("default = \"shell\"\n\n[provider.shell]\ntype = \"cli\"\n")

    cfg = load_providers_config(config_file)
    with patch("core.backend.providers.config.get_providers_config", return_value=cfg):
        assert cli_orchestrator_enabled() is False


def test_cli_orchestrator_enabled_with_worker(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("CADE_CLI_ORCHESTRATOR", raising=False)
    config_file = tmp_path / "providers.toml"
    config_file.write_text(dedent("""\
        default = "minimax"

        [provider.minimax]
        type = "api"
        model = "minimax/MiniMax-M2.7"
    """))

    cfg = load_providers_config(config_file)
    with patch("core.backend.providers.config.get_providers_config", return_value=cfg):
        assert cli_orchestrator_enabled() is True


def test_write_mcp_config_uses_session_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "backend.orchestrator.mcp_config.mcp_config_dir",
        lambda: tmp_path,
    )

    path = write_mcp_config(
        "conn-abc",
        backend_port=3000,
        session_id="tab-123",
    )
    assert path == tmp_path / "session-tab-123.json"
    data = json.loads(path.read_text())
    assert "cade-orchestrator" in data["mcpServers"]
    assert data["mcpServers"]["cade-orchestrator"]["env"]["CADE_CONNECTION_ID"] == "conn-abc"


def test_prepare_cli_orchestrator_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "backend.orchestrator.mcp_config.mcp_config_dir",
        lambda: tmp_path,
    )

    env = prepare_cli_orchestrator_env(
        "conn-xyz",
        backend_port=3000,
        session_id="sess-1",
    )
    assert "CADE_CLI_MCP_CONFIG" in env
    assert env["CADE_CLI_MCP_CONFIG"] == str(mcp_config_path("sess-1", "conn-xyz"))


def test_a_codex_tab_gets_its_notify_and_no_servers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Codex takes no servers, and still needs its turn-complete notify.

    The notify is written by the same adapter call that used to write the
    servers, so that call must be made for an agent without MCP too.
    """
    from backend.config import CliAgent

    codex_config = tmp_path / "codex" / "config.toml"
    monkeypatch.setattr("backend.orchestrator.mcp_config.mcp_config_dir", lambda: tmp_path)
    monkeypatch.setattr(
        "backend.terminal.cli_agent_adapters._codex_config_path", lambda: codex_config
    )

    prepare_cli_orchestrator_env(
        "conn-xyz",
        backend_port=3000,
        session_id="sess-1",
        agent=CliAgent(command="codex", adapter_id="codex"),
    )

    written = codex_config.read_text()
    assert "attention.py" in written
    assert "mcp_servers" not in written


def test_a_claude_tab_also_restores_the_codex_notify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A tab launched as Claude Code may have Codex started in it by hand,
    and the tab's agent never says so; the notify must be there anyway."""
    from backend.config import CliAgent

    codex_config = tmp_path / "codex" / "config.toml"
    codex_config.parent.mkdir()
    monkeypatch.setattr("backend.orchestrator.mcp_config.mcp_config_dir", lambda: tmp_path)
    monkeypatch.setattr(
        "backend.terminal.cli_agent_adapters._codex_config_path", lambda: codex_config
    )

    prepare_cli_orchestrator_env(
        "conn-xyz",
        backend_port=3000,
        session_id="sess-1",
        agent=CliAgent(command="claude", adapter_id="claude-code"),
    )

    assert "attention.py" in codex_config.read_text()


def test_write_mcp_config_offers_only_the_orchestrator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Nothing starts Claude Code with --permission-prompt-tool, so the
    permission server would be a process nobody calls."""
    monkeypatch.setattr("backend.orchestrator.mcp_config.mcp_config_dir", lambda: tmp_path)

    path = write_mcp_config("conn-abc", backend_port=3000, session_id="tab-1")

    assert set(json.loads(path.read_text())["mcpServers"]) == {"cade-orchestrator"}
