"""`contitext agents install|status|remove`: Contitext in agent applications.

`install` writes the MCP entries, launchers and instructions for every agent
connection (from PR #80's installer). `status` reads them back and compares with
this computer's connections. `remove` takes out only what Contitext wrote, with
a backup, and checks that every other setting is unchanged.
"""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import datetime
import io
import json
from pathlib import Path
import re
import stat
import tempfile
import tomllib

from contitext.agent_jsonc import InstallError, document_value, member, parse_jsonc
from contitext.install_agent_adapters import (BEGIN, END, JSON_SECTIONS, SANDBOX_TARGETS, SKILL_TARGETS, TARGETS, atomic,
                                              config_files, instruction_files, launcher, safe_path, yaml_document)

LAUNCHER_PREFIX = b"#!/bin/sh\nset -eu\nexec "


def arguments(commands):
    group = commands.add_parser(
        "agents", help="Connect agent applications (Claude Code, Codex, …) to your connections.",
        description="Install, check or remove Contitext in agent applications. Each agent gets one MCP entry "
                    "per connection on this computer, plus the Contitext instructions.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=("examples:\n"
                "  contitext agents install --target claude --target codex\n"
                "  contitext agents install            (refresh agents that already have it)\n"
                "  contitext agents status\n"
                "  contitext agents remove --target codex\n"
                "\n"
                "Agents: " + ", ".join(TARGETS)))
    actions = group.add_subparsers(dest="agents_action", required=True, metavar="ACTION", title="agents commands")
    install = actions.add_parser("install", help="Install or refresh agents; keeps chat routes and other settings.")
    install.add_argument("--target", choices=TARGETS, action="append", metavar="AGENT",
                         help="An agent to install; repeat for several. Default: refresh every agent that "
                              "already has Contitext.")
    install.add_argument("--dry-run", action="store_true", help="Only show which files would change.")
    install.add_argument("--home", type=Path, help=argparse.SUPPRESS)
    install.add_argument("--config", type=Path, help=argparse.SUPPRESS)  # Legacy client-config JSON.
    install.add_argument("--replace-server", action="append", default=[], help=argparse.SUPPRESS)
    install.add_argument("--yaml-python", help="Hermes only: a Python interpreter with PyYAML.")
    install.add_argument("--opencode-major", choices=[1, 2], type=int, default=2, help=argparse.SUPPRESS)

    status = actions.add_parser("status", help="Which agents have Contitext, and whether they need a refresh.")
    status.add_argument("--home", type=Path, help=argparse.SUPPRESS)
    status.add_argument("--yaml-python", help=argparse.SUPPRESS)

    remove = actions.add_parser("remove", help="Remove Contitext from agents; other settings stay as they are.")
    remove.add_argument("--target", choices=TARGETS, action="append", required=True, metavar="AGENT",
                        help="An agent to remove Contitext from; repeat for several.")
    remove.add_argument("--dry-run", action="store_true", help="Only show which files would change.")
    remove.add_argument("--home", type=Path, help=argparse.SUPPRESS)
    remove.add_argument("--yaml-python", help="Hermes only: a Python interpreter with PyYAML.")


def agent_home(explicit=None):
    """(home, sandboxed): a candidate (CONTITEXT_HOME) never touches the real agents."""
    from contitext.user_paths import root
    if explicit is not None:
        return explicit.expanduser().absolute(), False
    base = root()
    if base is not None:
        return base / "agents", True
    return Path.home(), False


def launch_commands(home):
    """How to start a sandboxed agent session."""
    return {"claude": f"CLAUDE_CONFIG_DIR={home / '.claude'} claude", "codex": f"CODEX_HOME={home / '.codex'} codex"}


def run(args):
    action = args.agents_action
    home, sandbox = agent_home(args.home)
    if action == "install":
        return install(args, home, sandbox)
    if action == "status":
        return status(home, args.connections_file, yaml_python=args.yaml_python, sandbox=sandbox)
    return remove(home, list(dict.fromkeys(args.target)), dry_run=args.dry_run, yaml_python=args.yaml_python,
                  sandbox=sandbox)


def install(args, home=None, sandbox=False):
    from contitext.connections import client_config
    from contitext.install_agent_adapters import main as installer
    from contitext.runtime_paths import integration_python
    with tempfile.TemporaryDirectory(prefix="contitext-adapters-") as directory:
        config = args.config
        if config is None:
            document = client_config(args.connections_file)
            if not document["mcpServers"]:
                raise ValueError("no agent connections on this computer yet; add one first: contitext connection add --help")
            config = Path(directory) / "client.json"
            config.write_text(json.dumps(document))
            config.chmod(0o600)
        if home is None:
            home, sandbox = agent_home(args.home)
        if not args.target:
            installed = status(home, args.connections_file, yaml_python=args.yaml_python, sandbox=sandbox)["agents"]
            args.target = [agent["agent"] for agent in installed]
            if not args.target:
                program = "contitext-next" if sandbox else "contitext"
                raise ValueError(f"no agent has Contitext yet; choose one: {program} agents install --target claude")
        if sandbox and set(args.target) - set(SANDBOX_TARGETS):
            raise ValueError("this candidate installation (CONTITEXT_HOME is set) installs only claude and codex, "
                             "in its own sandbox; your real agent settings are never changed")
        argv = ["--config", str(config), "--home", str(home),
                "--connections-file", str(args.connections_file.absolute()),
                "--version-python", integration_python(), "--opencode-major", str(args.opencode_major)]
        for target in args.target:
            argv.extend(["--target", target])
        for name in args.replace_server:
            argv.extend(["--replace-server", name])
        if args.yaml_python:
            argv.extend(["--yaml-python", args.yaml_python])
        if args.dry_run:
            argv.append("--dry-run")
        if sandbox:
            argv.append("--sandbox")
        output = io.StringIO()
        with redirect_stdout(output):
            installer(argv, raise_errors=True)
        result = json.loads(output.getvalue())
    if sandbox:
        commands = launch_commands(home)
        result["sandbox"] = str(home)
        result["next_steps"] = ["This candidate's agents are separate from your real ones. Start a test session with:",
                                *(f"  {commands[t]}" for t in dict.fromkeys(args.target)),
                                "Check afterwards with: contitext-next agents status"]
        return result
    result["next_steps"] = [
        "Reload MCP in each agent, or start a new agent session.",
        "Chats keep the projects they use; there is no need to select them again.",
        "Check afterwards with: contitext agents status",
    ]
    return result


# Reading what is installed.

def _config_path(home, target, sandbox=False):
    path = config_files(home, sandbox)[target]
    if target == "opencode" and not path.exists() and path.with_suffix(".jsonc").exists():
        return path.with_suffix(".jsonc")
    return path


def _sections(target, document):
    """The MCP server mapping inside a parsed configuration, or {}."""
    if target == "codex" or target == "hermes":
        servers = document.get("mcp_servers") or {}
    elif target == "opencode":
        mcp = document.get("mcp") or {}
        servers = mcp.get("servers", mcp) if isinstance(mcp, dict) else {}
    else:
        servers = document
        for key in JSON_SECTIONS[target]:
            servers = servers.get(key) or {} if isinstance(servers, dict) else {}
    return servers if isinstance(servers, dict) else {}


def _parse(target, text, yaml_python):
    if not text.strip():
        return {}
    if target == "codex":
        return tomllib.loads(text)
    if target == "hermes":
        return yaml_document(text, yaml_python)
    return document_value(parse_jsonc(text)[0])


def _command(entry):
    command = entry.get("command") if isinstance(entry, dict) else None
    if isinstance(command, list) and len(command) == 1:
        command = command[0]
    return command if isinstance(command, str) else None


def _ours(home, target, name, entry):
    """An entry Contitext wrote: a contitext name whose command is its own launcher."""
    if name != "contitext" and not name.startswith("contitext-"):
        return False
    return _command(entry) == str(launcher(home, target, name))


def _block(text):
    match = re.search(re.escape(BEGIN) + r".*?" + re.escape(END), text, flags=re.S)
    return match.group(0) if match else None


def _installed_connections(block):
    match = re.search(r"## Installed named connection configuration.*?```json\n(.*?)\n```", block, flags=re.S)
    if not match:
        return None
    try:
        return [c["name"] for c in json.loads(match.group(1))["connections"]]
    except (ValueError, KeyError, TypeError):
        return None


def _helper_python(block):
    match = re.search(r'"version_helper": \[\s*"([^"]+)"', block)
    return match.group(1) if match else None


def _yaml_python(home, explicit):
    if explicit:
        return explicit
    import sys
    candidate = home / ".hermes/hermes-agent/venv/bin/python"
    return str(candidate) if candidate.is_file() else sys.executable


def status(home, registry, *, yaml_python=None, sandbox=False) -> dict:
    from contitext.connections import load_registry
    entries = load_registry(registry)["connections"]
    expected = sorted(name for name, entry in entries.items() if entry.get("purpose", "context") == "context")
    agents, absent = [], []
    for target in (SANDBOX_TARGETS if sandbox else TARGETS):
        instructions = instruction_files(home)[target]
        config = _config_path(home, target, sandbox)
        text = instructions.read_text() if instructions.is_file() else ""
        block = _block(text)
        problems, servers = [], {}
        try:
            raw = config.read_text() if config.is_file() else ""
            servers = {k: v for k, v in _sections(target, _parse(target, raw, _yaml_python(home, yaml_python))).items()
                       if k == "contitext" or k.startswith("contitext-")}
        except (OSError, ValueError, InstallError, tomllib.TOMLDecodeError):
            problems.append(f"cannot read {config}")
        if not block and not servers:
            absent.append(target)
            continue
        installed = sorted(k[len("contitext-"):] for k in servers if k.startswith("contitext-"))
        if "contitext" in servers:
            problems.append("uses the old single `contitext` entry")
        for name, entry in servers.items():
            if not _ours(home, target, name, entry):
                problems.append(f"{name} was not written by Contitext; left as it is")
            elif not launcher(home, target, name).is_file():
                problems.append(f"the launcher for {name} is missing")
        if not block:
            problems.append("the Contitext instructions are missing")
        else:
            listed = _installed_connections(block)
            if listed is not None and sorted(listed) != installed:
                problems.append("the instructions list other connections than the MCP entries")
            helper = _helper_python(block)
            if helper and not Path(helper).exists():
                problems.append("the instructions point to a Contitext that is no longer installed")
        missing = [n for n in expected if n not in installed]
        stale = [n for n in installed if n not in expected]
        if missing:
            problems.append("not connected to: " + ", ".join(missing))
        if stale:
            problems.append("still lists removed connections: " + ", ".join(stale))
        agents.append({"agent": target, "state": "refresh" if problems else "ok", "connections": installed,
                       "problems": problems, "instructions": str(instructions), "config": str(config)})
    refresh = [a["agent"] for a in agents if a["state"] != "ok"]
    result = {"agents": agents, "not_installed": absent, "connections": expected}
    if sandbox:
        result["sandbox"] = str(home)
    program = "contitext-next" if sandbox else "contitext"
    if refresh:
        result["next_steps"] = [f"Refresh: {program} agents install " + " ".join(f"--target {t}" for t in refresh)]
    elif not agents:
        result["next_steps"] = [f"Install: {program} agents install --target claude" +
                                ("   (or codex)" if sandbox else "   (or codex, cursor, …)")]
    return result


# Removing what Contitext wrote.

def _remove_member(text, node, key):
    members = node.members
    index = next(i for i, (k, _, _) in enumerate(members) if k == key)
    _, value, start = members[index]
    if index + 1 < len(members):
        return text[:start] + text[members[index + 1][2]:]
    if index > 0:
        return text[:members[index - 1][1].end] + text[value.end:]
    around = text[node.start:start] + text[value.end:node.end]
    if "/" not in around:  # No comments to keep: leave a tidy empty object.
        return text[:node.start] + "{}" + text[node.end:]
    end = value.end
    comma = re.match(r"\s*,", text[end:])
    if comma:
        end += comma.end()
    return text[:start] + text[end:].lstrip(" \t")


def _json_path(target, root):
    if target != "opencode":
        return JSON_SECTIONS[target]
    mcp = member(root, "mcp")
    return ["mcp", "servers"] if mcp is not None and mcp.kind == "object" and member(mcp, "servers") is not None else ["mcp"]


def _json_without(target, text, names):
    root, _ = parse_jsonc(text)
    path = _json_path(target, root)
    before = document_value(root)
    result = text
    for name in names:
        result = _remove_member(result, parse_section(result, path), name)
    after = document_value(parse_jsonc(result)[0])
    expected = json.loads(json.dumps(before))
    section = expected
    for key in path:
        section = section[key]
    for name in names:
        section.pop(name)
    if after != expected:
        raise InstallError(f"removing Contitext from {target} would change other settings; nothing was changed")
    return result


def parse_section(text, path):
    node = parse_jsonc(text)[0]
    for key in path:
        node = member(node, key)
    return node


def _toml_without(text, names):
    document = tomllib.loads(text)
    lines, out, skip = text.splitlines(keepends=True), [], False
    for line in lines:
        if line.lstrip().startswith("["):
            try:
                header = tomllib.loads(line + "\n__contitext_probe__ = true\n")
                skip = any(name in header.get("mcp_servers", {}) for name in names)
            except tomllib.TOMLDecodeError:
                if skip:
                    raise InstallError("unsupported multiline MCP table header in Codex config") from None
                skip = False
        if not skip:
            out.append(line)
    result = re.sub(r"\n{3,}", "\n\n", "".join(out)).rstrip() + "\n"
    expected = json.loads(json.dumps(document))
    for name in names:
        expected["mcp_servers"].pop(name)
    if not expected.get("mcp_servers"):
        expected.pop("mcp_servers", None)
    after = tomllib.loads(result)
    if not after.get("mcp_servers"):
        after.pop("mcp_servers", None)
    if after != expected:
        raise InstallError("removing Contitext from codex would change other settings; nothing was changed")
    return result


def _yaml_without(text, names, interpreter):
    document = yaml_document(text, interpreter)
    servers = {k: v for k, v in (document.get("mcp_servers") or {}).items() if k not in names}
    lines = text.splitlines(keepends=True)
    indices = [i for i, line in enumerate(lines) if re.match(r"^mcp_servers\s*:", line)]
    if len(indices) != 1:
        raise InstallError("cannot find one Hermes mcp_servers mapping; nothing was changed")
    start = end = indices[0]
    end += 1
    while end < len(lines) and (not lines[end].strip() or lines[end][0].isspace() or lines[end].lstrip().startswith("#")):
        end += 1
    block = "mcp_servers: " + json.dumps(servers, ensure_ascii=False) + "\n"
    result = "".join(lines[:start]) + block + "".join(lines[end:])
    parsed = yaml_document(result, interpreter)
    if {k: v for k, v in parsed.items() if k != "mcp_servers"} != {k: v for k, v in document.items() if k != "mcp_servers"} \
            or (parsed.get("mcp_servers") or {}) != servers:
        raise InstallError("removing Contitext from hermes would change other settings; nothing was changed")
    return result


def _instructions_without(target, text):
    block = _block(text)
    if block is None:
        return text
    if text.count(BEGIN) != 1 or text.count(END) != 1:
        raise InstallError(f"ambiguous Contitext instruction blocks for {target}; nothing was changed")
    rest = text.replace(block, "")
    if target in SKILL_TARGETS:
        body = re.sub(r"\A---\n.*?\n---\n", "", rest, count=1, flags=re.S)
        if not body.strip():
            return None  # The skill file was only Contitext's.
    rest = re.sub(r"\n{3,}", "\n\n", rest).strip()
    return rest + "\n" if rest else ""


def remove(home, targets, *, dry_run=False, yaml_python=None, sandbox=False) -> dict:
    plan, kept = {}, []
    for target in targets:
        instructions = instruction_files(home)[target]
        safe_path(instructions, home)
        if instructions.is_file():
            text = instructions.read_text()
            updated = _instructions_without(target, text)
            if updated != text:
                plan[instructions] = (text.encode(), None if updated is None else updated.encode())
        config = _config_path(home, target, sandbox)
        safe_path(config, home)
        if config.is_file():
            text = config.read_text()
            interpreter = _yaml_python(home, yaml_python)
            servers = _sections(target, _parse(target, text, interpreter))
            names = [k for k, v in servers.items() if _ours(home, target, k, v)]
            kept += [f"{target}: {k} (not written by Contitext)" for k, v in servers.items()
                     if (k == "contitext" or k.startswith("contitext-")) and k not in names]
            if names:
                updated = (_toml_without(text, names) if target == "codex" else
                           _yaml_without(text, names, interpreter) if target == "hermes" else
                           _json_without(target, text, names))
                plan[config] = (text.encode(), updated.encode())
        directory = home / ".local/bin"
        if directory.is_dir():
            for path in sorted(directory.glob(f"contitext-mcp-{target}*")):
                if path.name != f"contitext-mcp-{target}" and not path.name.startswith(f"contitext-mcp-{target}-"):
                    continue
                safe_path(path, home)
                data = path.read_bytes()
                if data.startswith(LAUNCHER_PREFIX):
                    plan[path] = (data, None)
    backup = None
    if plan and not dry_run:
        backup = home / ".local/state/contitext/adapter-backups" / (
            datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ") + "-remove")
        safe_path(backup / "manifest.json", home)
        backup.mkdir(parents=True, mode=0o700)
        for path, (original, _) in plan.items():
            if path.read_bytes() != original:
                raise InstallError("a file changed while removing; nothing was changed")
            atomic(backup / path.relative_to(home), original, 0o600)
        for path, (original, data) in plan.items():
            if path.read_bytes() != original:
                raise InstallError(f"{path} changed while removing; backups are in {backup}")
            if data is None:
                path.unlink()
            else:
                atomic(path, data, stat.S_IMODE(path.stat().st_mode))
    result = {"status": "dry-run" if dry_run else "removed", "targets": targets,
              "changed": [str(p) for p in plan], "backup": str(backup) if backup else None, "kept": kept}
    if plan and not dry_run:
        result["next_steps"] = ["Reload MCP in each agent, or start a new agent session."]
    return result
