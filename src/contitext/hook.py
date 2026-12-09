"""`contitext hook AGENT`: an agent's session-start hook.

It tells the agent this conversation's id and, if the conversation already
selected a project, that project's context. It never blocks the agent: any
failure prints nothing and exits 0."""
from __future__ import annotations

import json
import sys

from contitext.client import Client

LIMIT = 6000


def _context(status: dict) -> str:
    lines = [f"Contitext project: {status['project']} ({status['display_name']}), {status['events']} entries."]
    handoff = status.get("latest_handoff")
    if handoff:
        p = handoff["payload"]
        lines.append(f"Latest handoff ({handoff['created_at'][:16]}, {handoff['author']}): {p.get('summary', '')}")
        lines.append(f"Next action: {p.get('next_action', '')}")
        if p.get("blockers"):
            lines.append("Blockers: " + "; ".join(p["blockers"]))
    for event in status.get("since_handoff", [])[-10:]:
        text = event["payload"].get("text") or json.dumps(event["payload"], ensure_ascii=False)
        lines.append(f"- {event['kind']}: {text[:300]}")
    return "\n".join(lines)


def run(agent: str, connection: str | None) -> int:
    try:
        event = json.load(sys.stdin)
        session = event.get("session_id")
        if not session:
            return 0
        conversation = f"{agent}:{session}"
        text = (f"Contitext: this conversation's id is {conversation}. Pass it as conversation_id "
                "to Contitext tools.")
        try:
            with Client(connection, timeout=5) as client:
                status = client.get(f"/v1/conversations/{conversation}")
            if status.get("bound"):
                text += "\n" + _context(status)
        except Exception:
            pass
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                 "additionalContext": text[:LIMIT]}}))
    except Exception:
        pass
    return 0
