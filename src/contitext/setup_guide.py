"""`contitext setup`: where this computer stands and the next command; offline and read-only."""
from __future__ import annotations

from pathlib import Path

CLOUD = "contitext connection add contitext-cloud --preset contitext-cloud --credential-file FILE"
SELF_HOSTED = "contitext connection add NAME --ssh SERVER_HOST --server-dir /path/to/deployment"


def document(registry, home: Path | None = None) -> dict:
    from contitext.connections import load_registry
    from contitext.resolution import ResolutionError
    try:
        entries = load_registry(registry)["connections"]
    except (ResolutionError, OSError, ValueError):
        entries = None
    connections = sorted(n for n, e in (entries or {}).items() if e.get("purpose", "context") == "context")
    agents, refresh = [], []
    from contitext.user_paths import root
    others = "codex" if home is None and root() is not None else "codex, cursor, gemini, …"
    if connections:
        try:
            from contitext.agents_cli import agent_home, status
            sandbox = False
            if home is None:
                home, sandbox = agent_home()
            report = status(home, registry, sandbox=sandbox)
            agents = [a["agent"] for a in report["agents"]]
            refresh = [a["agent"] for a in report["agents"] if a["state"] != "ok"]
        except Exception:  # A damaged agent file must not hide the guide.
            agents = []
    steps = [
        {"step": "Add a connection", "done": bool(connections),
         "detail": ", ".join(connections) if connections else "Contitext Cloud or your own server",
         "commands": [] if connections else [CLOUD + "   (Contitext Cloud)", SELF_HOSTED + "   (your own server)"]},
        {"step": "Connect your agents", "done": bool(agents) and not refresh,
         "detail": (", ".join(agents) + (f" (refresh: {', '.join(refresh)})" if refresh else "")) if agents else "",
         "commands": ["contitext agents install " + " ".join(f"--target {t}" for t in refresh)] if refresh else
                     [] if agents else [f"contitext agents install --target claude   (or {others})"]},
        {"step": "Choose a project in a chat", "done": None,
         "detail": "In the agent: `contitext: list`, then `contitext: use PROJECT`", "commands": []},
    ]
    if entries is None:
        steps[0].update(done=False, detail="the connections file cannot be read",
                        commands=["contitext connection check"])
    following = next((s for s in steps if s["done"] is False), None)
    return {"ok": True, "steps": steps,
            "next": following["commands"] if following else ["contitext project list"],
            "tasks": [
                {"task": "Run your own server", "command": "contitext server install --help   (on the server)"},
                {"task": "Upgrade this CLI", "command": "contitext upgrade"},
                {"task": "See your projects", "command": "contitext project list"},
                {"task": "Help for any command", "command": "contitext COMMAND --help"},
            ],
            "documentation": "https://github.com/contitext/contitext/blob/main/docs/installation.md"}


def render(value) -> list[str]:
    lines = ["Contitext setup", ""]
    width = max(len(step["step"]) for step in value["steps"])
    for index, step in enumerate(value["steps"], 1):
        mark = "    " if step["done"] is None else "[x] " if step["done"] else "[ ] "
        lines.append(f"  {mark}{index}. {step['step']:<{width}}  {step['detail']}".rstrip())
    lines += ["", "Next:", *("  " + c for c in value["next"]), "", "Other tasks:"]
    width = max(len(t["task"]) for t in value["tasks"])
    lines += [f"  {t['task']:<{width}}  {t['command']}" for t in value["tasks"]]
    return [*lines, "", value["documentation"]]
