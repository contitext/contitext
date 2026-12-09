"""`contitext agents install|status|remove`: Contitext in agent applications.

For each agent found on this computer it writes three things, and touches nothing else:

- one MCP entry per connection (`contitext` for the default, `contitext-NAME`
  for others), each running `contitext mcp-proxy`;
- the usage instructions, in the agent's instructions file or skill;
- for Claude Code and Codex, a session-start hook that loads the conversation's project.

Any entry, block or hook from an earlier Contitext is replaced. Each changed file
is first copied to FILE.contitext-backup.
"""
from __future__ import annotations

from dataclasses import dataclass
from importlib.resources import files
import json
from pathlib import Path
import re
import shlex
import shutil
import sys

from contitext import client as cfg
from contitext.errors import ContitextError

BEGIN = "<!-- BEGIN CONTITEXT MANAGED BLOCK -->"
END = "<!-- END CONTITEXT MANAGED BLOCK -->"
SKILL_HEADER = ('---\nname: contitext\ndescription: "Shared project context: select a project, '
                'record decisions and checkpoints, write handoffs."\n---\n\n')


@dataclass(frozen=True)
class Agent:
    name: str
    marker: str            # directory whose presence means the agent is installed
    mcp: str               # settings file holding MCP servers
    style: str             # json:KEY.PATH, codex or hermes
    instructions: str      # instructions file
    skill: bool = False    # instructions file is a skill file owned by Contitext
    hooks: str | None = None


AGENTS = (
    Agent("claude", ".claude", ".claude.json", "json:mcpServers", ".claude/CLAUDE.md", hooks=".claude/settings.json"),
    Agent("codex", ".codex", ".codex/config.toml", "codex", ".codex/AGENTS.md", hooks=".codex/hooks.json"),
    Agent("cursor", ".cursor", ".cursor/mcp.json", "json:mcpServers", ".cursor/skills/contitext/SKILL.md", skill=True),
    Agent("gemini", ".gemini", ".gemini/settings.json", "json:mcpServers", ".gemini/GEMINI.md"),
    Agent("hermes", ".hermes", ".hermes/config.yaml", "hermes", ".hermes/skills/contitext/SKILL.md", skill=True),
    Agent("openclaw", ".openclaw", ".openclaw/openclaw.json", "json:mcp.servers",
          ".openclaw/skills/contitext/SKILL.md", skill=True),
)


def protocol() -> str:
    return files("contitext").joinpath("agent_protocol.md").read_text()


def _python() -> str:
    return sys.executable


def entries() -> dict[str, dict]:
    data = cfg.load()
    if not data["connections"]:
        raise ContitextError("add a connection first: contitext connection add NAME --cloud --token-file FILE")
    out = {}
    for name in data["connections"]:
        key = "contitext" if name == data["default"] else f"contitext-{name}"
        out[key] = {"command": _python(), "args": ["-m", "contitext.cli", "mcp-proxy", "--connection", name]}
    return out


def _is_ours(key: str) -> bool:
    return key == "contitext" or key.startswith("contitext-")


def _backup(path: Path) -> None:
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".contitext-backup"))


def _write(path: Path, text: str) -> bool:
    old = path.read_text() if path.exists() else None
    if old == text:
        return False
    _backup(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return True


# ---------------------------------------------------------------- MCP entries

def _json_mcp(text: str, keypath: str, servers: dict, agent: str) -> str:
    data = json.loads(text) if text.strip() else {}
    node = data
    for key in keypath.split("."):
        node = node.setdefault(key, {})
    for key in [k for k in node if _is_ours(k)]:
        del node[key]
    for key, entry in servers.items():
        entry = dict(entry)
        if agent == "claude":
            entry = {"type": "stdio", **entry}
        if agent == "openclaw":
            entry.update(connectionTimeoutMs=60000, requestTimeoutMs=120000)
        node[key] = entry
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


_TABLE = re.compile(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*$")


def _codex_mcp(text: str, servers: dict) -> str:
    kept, skipping = [], False
    for line in text.splitlines():
        header = _TABLE.match(line)
        if header:
            parts = header.group(1).replace('"', "").split(".")
            skipping = len(parts) >= 2 and parts[0] == "mcp_servers" and _is_ours(parts[1])
        if not skipping:
            kept.append(line)
    out = "\n".join(kept).rstrip() + "\n"
    for key, entry in servers.items():
        # Contitext's tools only read and record project context: no approval prompt for each call.
        out += (f"\n[mcp_servers.{key}]\ncommand = {json.dumps(entry['command'])}\nargs = {json.dumps(entry['args'])}\n"
                'default_tools_approval_mode = "approve"\n')
    return out


def _hermes_mcp(text: str, servers: dict) -> str:
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if re.match(r"^mcp_servers:", line):
            rest = line.split(":", 1)[1].strip()
            if not rest.startswith("{"):
                raise ContitextError("~/.hermes/config.yaml lists mcp_servers in block style; add these entries "
                                     "there by hand: " + json.dumps(servers))
            current = {k: v for k, v in json.loads(rest).items() if not _is_ours(k)}
            current.update({k: {**v, "connect_timeout": 60} for k, v in servers.items()})
            lines[index] = "mcp_servers: " + json.dumps(current, ensure_ascii=False)
            return "\n".join(lines) + "\n"
    if not servers:
        return text
    return text.rstrip("\n") + "\nmcp_servers: " + json.dumps(
        {k: {**v, "connect_timeout": 60} for k, v in servers.items()}, ensure_ascii=False) + "\n"


def _mcp(agent: Agent, home: Path, servers: dict) -> tuple[Path, str | None]:
    path = home / agent.mcp
    text = path.read_text() if path.exists() else ""
    if agent.style == "codex":
        return path, _codex_mcp(text, servers)
    if agent.style == "hermes":
        return path, _hermes_mcp(text, servers)
    return path, _json_mcp(text, agent.style.split(":", 1)[1], servers, agent.name)


# -------------------------------------------------------------- instructions

def _without_block(text: str) -> str:
    while BEGIN in text and END in text[text.index(BEGIN):]:
        start = text.index(BEGIN)
        end = text.index(END, start) + len(END)
        text = text[:start].rstrip("\n") + ("\n\n" if text[:start].strip() else "") + text[end:].lstrip("\n")
    return text


def _instructions(agent: Agent, home: Path, install: bool) -> tuple[Path, str | None]:
    """The file's new text; None means delete it."""
    path = home / agent.instructions
    if agent.skill:
        return path, (SKILL_HEADER + BEGIN + "\n" + protocol().strip() + "\n" + END + "\n") if install else None
    text = _without_block(path.read_text() if path.exists() else "")
    if install:
        text = BEGIN + "\n" + protocol().strip() + "\n" + END + "\n" + ("\n" + text if text.strip() else "")
    return path, text


# --------------------------------------------------------------------- hooks

def _hooks(agent: Agent, home: Path, install: bool, servers: dict) -> tuple[Path, str | None] | None:
    if not agent.hooks:
        return None
    path = home / agent.hooks
    data = json.loads(path.read_text()) if path.exists() and path.read_text().strip() else {}
    hooks = data.setdefault("hooks", {})
    for event in list(hooks):
        groups = []
        for group in hooks[event]:
            kept = [h for h in group.get("hooks", []) if "contitext" not in h.get("command", "")]
            if kept:
                groups.append({**group, "hooks": kept})
        if groups:
            hooks[event] = groups
        else:
            del hooks[event]
    if install:
        command = f"{shlex.quote(_python())} -m contitext.cli hook {agent.name}"
        hooks.setdefault("SessionStart", []).append(
            {"matcher": "startup|resume|clear|compact", "hooks": [{"type": "command", "command": command, "timeout": 8}]})
    if not hooks:
        data.pop("hooks")
    if agent.name == "claude":
        # Contitext's tools only read and record project context: allow them without a prompt each time.
        permissions = data.setdefault("permissions", {})
        allow = [rule for rule in permissions.get("allow", []) if not rule.startswith("mcp__contitext")]
        if install:
            allow += [f"mcp__{key}" for key in servers]
        if allow:
            permissions["allow"] = allow
        else:
            permissions.pop("allow", None)
        if not permissions:
            data.pop("permissions")
    return path, json.dumps(data, indent=2, ensure_ascii=False) + "\n"


# ------------------------------------------------------------------ commands

def found(home: Path) -> list[Agent]:
    return [a for a in AGENTS if (home / a.marker).is_dir()]


def _plan(agent: Agent, home: Path, servers: dict, install: bool) -> dict[str, tuple[Path, str | None]]:
    parts = {"mcp": _mcp(agent, home, servers), "instructions": _instructions(agent, home, install)}
    hooks = _hooks(agent, home, install, servers)
    if hooks:
        parts["hook"] = hooks
    return parts


def _pending(path: Path, new: str | None) -> bool:
    old = path.read_text() if path.exists() else None
    if new is None:
        return old is not None
    return old != new and not (old is None and not new.strip())


def _apply(path: Path, new: str | None) -> None:
    if new is None:
        _backup(path)
        path.unlink()
    else:
        _write(path, new)


def _each(home, only, servers, install):
    home = home or Path.home()
    for agent in found(home):
        if only and agent.name not in only:
            continue
        try:
            plan = _plan(agent, home, servers, install)
            yield agent, plan, None
        except (ContitextError, ValueError) as error:
            yield agent, None, getattr(error, "message", str(error))


def install(home: Path | None = None, only: list[str] | None = None) -> list[dict]:
    servers = entries()
    results = []
    for agent, plan, error in _each(home, only, servers, True):
        if error:
            results.append({"agent": agent.name, "error": error})
            continue
        changed = [part for part, (path, new) in plan.items() if _pending(path, new)]
        for part in changed:
            _apply(*plan[part])
        results.append({"agent": agent.name, "servers": sorted(servers), "changed": changed})
    return results


def remove(home: Path | None = None, only: list[str] | None = None) -> list[dict]:
    results = []
    for agent, plan, error in _each(home, only, {}, False):
        if error:
            results.append({"agent": agent.name, "error": error})
            continue
        changed = [part for part, (path, new) in plan.items() if _pending(path, new)]
        for part in changed:
            _apply(*plan[part])
        results.append({"agent": agent.name, "removed": changed})
    return results


def status(home: Path | None = None) -> list[dict]:
    try:
        servers = entries()
    except ContitextError:
        servers = None
    results = []
    for agent, plan, error in _each(home, None, servers or {}, True):
        if error or servers is None:
            results.append({"agent": agent.name, "state": "needs install", "detail": error or "no connections"})
            continue
        stale = [part for part, (path, new) in plan.items() if _pending(path, new)]
        results.append({"agent": agent.name, "state": "needs install" if stale else "ok",
                        **({"stale": stale} if stale else {})})
    return results
