"""Pointing Tailscale Serve at the backend's port when the phone setting is on."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from backend.config import load_user_config
from backend.tailscale_serve import ensure_served, served_target, serve_if_enabled

# As `tailscale serve status --json` printed it on 30 Nov 2026.
STATUS = {
    "TCP": {"443": {"HTTPS": True}},
    "Web": {
        "box.tailnet.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:35447"}}},
    },
}


def fake_run(status: dict | None, serve_code: int = 0, serve_err: str = ""):
    calls: list[list[str]] = []

    def run(args, **kwargs):
        calls.append(args)
        if args[:3] == ["tailscale", "serve", "status"]:
            out = json.dumps(status) if status is not None else ""
            return subprocess.CompletedProcess(args, 0 if status is not None else 1, out, "")
        return subprocess.CompletedProcess(args, serve_code, "", serve_err)

    return run, calls


class TestServedTarget:
    def test_reads_the_root_proxy_of_the_https_site(self):
        assert served_target(STATUS) == "http://127.0.0.1:35447"

    def test_none_without_a_site(self):
        assert served_target({}) is None
        assert served_target({"Web": {"box:443": {"Handlers": {"/api": {"Proxy": "x"}}}}}) is None


@patch("backend.tailscale_serve.shutil.which", return_value="/usr/bin/tailscale")
class TestEnsureServed:
    def test_leaves_serve_alone_when_it_already_points_here(self, _which):
        run, calls = fake_run(STATUS)
        assert ensure_served(35447, run) == "already"
        assert calls == [["tailscale", "serve", "status", "--json"]]

    def test_repoints_serve_at_a_new_port(self, _which):
        run, calls = fake_run(STATUS)
        assert ensure_served(40001, run) == "served"
        assert calls[-1] == ["tailscale", "serve", "--bg", "40001"]

    def test_serves_when_nothing_is_served_yet(self, _which):
        run, calls = fake_run(None)
        assert ensure_served(40001, run) == "served"
        assert calls[-1] == ["tailscale", "serve", "--bg", "40001"]

    def test_reports_a_refusal_instead_of_raising(self, _which):
        run, _ = fake_run(None, serve_code=1, serve_err="Access denied: serve config denied\n")
        assert ensure_served(40001, run) == "failed: Access denied: serve config denied"

    def test_reports_a_cli_that_hangs(self, _which):
        def run(args, **kwargs):
            raise subprocess.TimeoutExpired(args, 10)

        assert ensure_served(40001, run).startswith("failed:")


def test_unavailable_without_the_cli():
    with patch("backend.tailscale_serve.shutil.which", return_value=None):
        assert ensure_served(40001) == "unavailable"


def test_does_nothing_when_the_setting_is_off():
    with patch("backend.tailscale_serve.ensure_served") as ensure:
        serve_if_enabled(40001, enabled=False)
    ensure.assert_not_called()


class TestSetting:
    def test_off_unless_the_user_turns_it_on(self, tmp_path: Path):
        with patch("backend.config.get_user_config_paths", return_value=[tmp_path]):
            assert load_user_config().behavior.phone.tailscale_serve is False

    def test_read_from_behavior_toml(self, tmp_path: Path):
        (tmp_path / "behavior.toml").write_text("[phone]\ntailscale-serve = true\n")
        with patch("backend.config.get_user_config_paths", return_value=[tmp_path]):
            assert load_user_config().behavior.phone.tailscale_serve is True
