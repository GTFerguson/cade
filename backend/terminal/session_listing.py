"""Describe the live PTY sessions on this backend.

Tabs are owned by whichever browser created them, so a second device has no
way to find the sessions already running here. This listing is what a phone
(or a desktop after clearing its storage) uses to adopt them.
"""

from __future__ import annotations

from backend.terminal.attention import current_title
from backend.terminal.sessions import PTYSession, SessionRegistry


def describe_session(session: PTYSession, agent_id: str) -> dict:
    terminals = {}
    for key, terminal in session.terminals.items():
        terminals[key] = {
            "alive": terminal.pty.is_alive(),
            "exited": terminal.exited,
            "cols": terminal.size.cols if terminal.size else None,
            "rows": terminal.size.rows if terminal.size else None,
            "lastSeq": terminal.last_seq,
            "controller": terminal.controller,
        }
    return {
        "id": session.id,
        "label": session.label,
        "labelCustom": session.label_custom,
        # The agent's own name for the session, read from its terminal here
        # rather than by a client: a client only sees the titles set while
        # it is attached.
        "title": current_title(session),
        "group": session.group,
        "projectPath": str(session.project_path),
        "agent": session.agent or agent_id,
        "createdAt": session.created_at,
        "lastActivity": session.last_activity,
        "alive": session.is_alive(),
        "clients": len(session.connected_clients),
        "attention": session.attention,
        "attentionMessage": session.attention_message,
        "attentionKind": session.attention_kind,
        "attentionAt": session.attention_at,
        "pullRequest": session.pull_request,
        "terminals": terminals,
    }


def describe_sessions(registry: SessionRegistry, agent_id: str) -> list[dict]:
    sessions = [describe_session(s, agent_id) for s in registry.sessions()]
    sessions.sort(key=lambda s: s["lastActivity"], reverse=True)
    return sessions


def describe_saved(registry: SessionRegistry) -> list[dict]:
    """Sessions that were running when the backend last stopped and have not
    been reopened: each has an agent and a conversation to come back to.

    A session returns when the tab that owned it reconnects. One whose tab
    is on a device that has not come back (a session started from the phone,
    looked for at the desk) would otherwise stay gone, with nothing to show
    that it can be had back.
    """
    from pathlib import Path

    import time

    from backend.terminal.session_store import OFFER_SECONDS, get_session_store, resume_plan

    saved = []
    oldest = time.time() - OFFER_SECONDS
    for record in get_session_store().records():
        live = registry.get(record.id)
        if live is not None and live.is_alive():
            continue
        if record.updated_at < oldest:
            continue
        plan = resume_plan(record, Path(record.project_path))
        if plan is None:
            continue
        saved.append({
            "id": record.id,
            "label": record.label,
            "labelCustom": record.label_custom,
            "title": record.agent_title,
            "group": record.group,
            "projectPath": record.project_path,
            "agent": plan.agent,
            "savedAt": record.updated_at,
        })
    saved.sort(key=lambda s: s["savedAt"], reverse=True)
    return saved
