"""Exercise the real hooks and review gate against a local origin and fake GitHub."""

import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def run(*cmd, check=True, stdin=None):
    return subprocess.run(cmd, capture_output=True, text=True, check=check, input=stdin)


def git(*args):
    return run("git", *args).stdout.strip()


@pytest.fixture
def branch(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    git("commit", "--allow-empty", "-m", "chore: seed")
    git("remote", "add", "origin", "git@github.com:GTFerguson/cade.git")
    git("config", f"url.{tmp_path}/.git.insteadOf", "git@github.com:GTFerguson/cade.git")
    git("config", "core.hooksPath", str(SCRIPTS / "git-hooks"))
    git("switch", "-c", "feat/example")
    Path("one").write_text("first")
    git("add", "one")
    git("commit", "-m", "feat: first")
    return git("rev-parse", "HEAD")


def test_guards(branch):
    assert run("git", "commit", "--allow-empty", "-m", "bad", check=False).returncode
    hook = SCRIPTS / "git-hooks/pre-push"
    assert run(hook, stdin="x x refs/heads/topic x\n").returncode == 0
    assert run(hook, stdin="x x refs/heads/main x\n", check=False).returncode
    git("switch", "main")
    result = run("git", "commit", "--allow-empty", "-m", "fix: direct", check=False)
    assert result.returncode and "on main" in result.stderr


@pytest.fixture
def github(branch, tmp_path, monkeypatch):
    cli = tmp_path / "gh"
    cli.write_text("""#!/usr/bin/env bash
set -eu
case "$*" in
  "pr view "*) cat pr ;;
  *"/comments?"*) cat comments ;;
  *"/reviews?"*) cat reviews ;;
  "api -X PUT "*) echo "$*" > merged; git rev-parse HEAD ;;
  "pr create "*) echo "$*" > opened ;;
  *) exit 2 ;;
esac
""")
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    Path("reviews").write_text("")
    Path("comments").write_text("")
    return dict(state="OPEN", baseRefName="main", headRefOid=branch,
                labels=[], isDraft=False, url="example", title="feat: first")


def post(sha, verdict="clean round", user="GTFerguson", time=1):
    return json.dumps({"created_at": str(time), "user": {"login": user},
                       "body": f"## Review round 1 at `{sha}`: {verdict}"}) + "\n"


def merge(pr, reviewed, allowed=False):
    Path("pr").write_text(json.dumps(pr))
    result = run(SCRIPTS / "merge-pr.sh", "1", reviewed, check=False)
    assert (result.returncode == 0) == allowed, result.stderr
    assert Path("merged").exists() == allowed
    if allowed:
        assert "sha=" + pr["headRefOid"] in Path("merged").read_text()


def test_review_required_and_later_finding_blocks(github, branch):
    merge(github, branch)
    Path("comments").write_text(post(branch, user="stranger"))
    merge(github, branch)
    Path("comments").write_text(post(branch))
    Path("reviews").write_text(post(branch, "changes needed", time=2))
    merge(github, branch)
    Path("comments").write_text(post(branch, time=3))
    merge(github, branch, allowed=True)


@pytest.mark.parametrize("changes", [
    {"labels": [{"name": "hold"}]}, {"state": "CLOSED"}, {"baseRefName": "other"},
    {"isDraft": True}, {"title": "wrong title"},
])
def test_ineligible_pr(github, branch, changes):
    Path("comments").write_text(post(branch))
    merge(github | changes, branch)


def test_edit_after_review(github, branch):
    Path("comments").write_text(post(branch))
    Path("one").write_text("second")
    git("commit", "-am", "fix: edit")
    merge(github | {"headRefOid": git("rev-parse", "HEAD")}, branch)


def test_clean_merge_of_new_main(github, branch):
    Path("comments").write_text(post(branch))
    git("config", "core.hooksPath", str(SCRIPTS / "git-hooks"))
    git("switch", "-c", "feat/other", "main")
    Path("two").write_text("second")
    git("add", "two")
    git("commit", "-m", "feat: other")
    git("branch", "-f", "main", "HEAD")
    git("switch", "feat/example")
    merge(github, branch)
    git("merge", "--no-edit", "main")
    merge(github | {"headRefOid": git("rev-parse", "HEAD")}, branch, allowed=True)


def test_open_checks_branch_and_subject(github):
    Path("body").write_text("Summary")
    script = SCRIPTS / "open-pr.sh"
    assert run(script, "bad", "body", check=False).returncode
    assert not Path("opened").exists()
    run(script, "feat: first", "body")
    assert "--base main --head feat/example" in Path("opened").read_text()


def test_same_named_tag_does_not_hide_main(branch):
    git("tag", "main")
    git("switch", "main")
    result = run("git", "commit", "--allow-empty", "-m", "fix: direct", check=False)
    assert result.returncode and "on main" in result.stderr


def test_patch_subject_is_checked(branch):
    patch = git("format-patch", "-1", "--stdout").replace("[PATCH] feat: first", "[PATCH] bad")
    git("switch", "-c", "feat/patch", "main")
    result = run("git", "am", check=False, stdin=patch + "\n")
    assert result.returncode and "conventional" in result.stderr


def test_abbreviated_clean_heading_is_insufficient(github, branch):
    Path("comments").write_text(post(branch[:7]))
    merge(github, branch)


@pytest.mark.parametrize("prefix", ["**Review round", "_Review  round", "##  REVIEW   ROUND"])
def test_later_blocking_round_with_markdown_formatting(github, branch, prefix):
    Path("comments").write_text(post(branch))
    later = post(branch, "changes needed**", time=2).replace("## Review round", prefix)
    Path("reviews").write_text(later)
    merge(github, branch)


@pytest.mark.parametrize("subject, allowed", [
    ("legacy change", False),
    ("feat: original\n\nCo-Authored-By: Example <test@example.invalid>", False),
    ("feat: original", True),
])
def test_cherry_pick_checks_incoming_message(branch, subject, allowed):
    # The imported commit comes from another repository with its own rules.
    source = git("commit-tree", "HEAD^{tree}", "-p", "main", "-m", subject)
    git("switch", "-c", "feat/import", "main")
    git("commit", "--allow-empty", "-m", "chore: diverge")
    before = git("rev-parse", "HEAD")
    result = run("git", "cherry-pick", source, check=False)
    assert (result.returncode == 0) == allowed, result.stderr
    if not allowed:
        assert git("rev-parse", "HEAD") == before
        git("commit", "-m", "feat: import upstream change")
