"""Refresh existing managed instructions, never native MCP configuration or routes."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

BEGIN = '<!-- BEGIN CONTITEXT MANAGED BLOCK -->'
END = '<!-- END CONTITEXT MANAGED BLOCK -->'
PATHS = {
    'codex': '.codex/AGENTS.md', 'claude': '.claude/CLAUDE.md',
    'zed': '.config/zed/AGENTS.md', 'hermes': '.hermes/skills/contitext/SKILL.md',
    'openclaw': '.openclaw/skills/contitext/SKILL.md',
    'copilot': '.copilot/copilot-instructions.md', 'cursor': '.cursor/skills/contitext/SKILL.md',
    'opencode': '.config/opencode/AGENTS.md', 'gemini': '.gemini/GEMINI.md',
}


def protocol():
    packaged = Path(__file__).with_name('agent_protocol.md')
    if packaged.is_file():
        return packaged.read_text()
    # Editable source installs have the single canonical source, not a second copy.
    return (Path(__file__).resolve().parents[2] / 'integrations/PROJECT-CONTEXT-PROTOCOL.md').read_text()


def helpers(python):
    return {name + '_helper': [python, '-I', '-m', 'contitext.cli', name, '--json']
            for name in ('version', 'upgrade')}


def safe_path(path, home):
    """Reject links and writable-by-others ancestors below the user's home."""
    relative = path.relative_to(home)
    current = home
    for part in relative.parts:
        current = current / part
        info = current.lstat()
        if info.st_uid != os.getuid() or stat.S_ISLNK(info.st_mode) or info.st_mode & 0o022:
            raise ValueError('instruction path is not owned and protected')
        if current != path and not stat.S_ISDIR(info.st_mode):
            raise ValueError('instruction parent is not a directory')
    if not stat.S_ISREG(info.st_mode) or info.st_size > 1024 * 1024:
        raise ValueError('instruction file is not a bounded regular file')


def replacement(text, accepted, python):
    if BEGIN not in text and END not in text:
        return None
    if text.count(BEGIN) != 1 or text.count(END) != 1:
        raise ValueError('ambiguous managed instruction markers')
    start, end = text.index(BEGIN), text.index(END)
    block = text[start:end]
    title = '# Contitext Agent Protocol'
    installed = '## Installed version command'
    if block.count(title) != 1 or block.count(installed) != 1:
        raise ValueError('managed instructions need adapter reinstallation')
    split = block.index(installed)
    match = re.search(r'```json\n(.*?)\n```', block[split:], re.S)
    if match is None:
        raise ValueError('installed version helper is missing')
    config = json.loads(match[1])
    helper = config.get('version_helper')
    if not isinstance(helper, list) or len(helper) != 6 or helper[1:] != ['-I', '-m', 'contitext.cli', 'version', '--json']:
        raise ValueError('installed version helper is invalid')
    if helper[0] not in accepted:
        return None  # Another installation; never infer an executable from this file.
    config.update(helpers(python))
    suffix = block[split:]
    suffix = suffix[:match.start(1)] + json.dumps(config, indent=2) + suffix[match.end(1):]
    routing_title = '## Installed named connection configuration'
    if routing_title in suffix:
        if suffix.count(routing_title) != 1:
            raise ValueError('ambiguous installed routing configuration')
        offset = suffix.index(routing_title)
        route_match = re.search(r'```json\n(.*?)\n```', suffix[offset:], re.S)
        if route_match is None:
            raise ValueError('installed route helper is missing')
        routing = json.loads(route_match[1])
        vector = routing.get('route_helper')
        if not isinstance(vector, list) or not all(isinstance(item, str) for item in vector):
            raise ValueError('installed route helper is invalid')
        tail = vector[4:]
        if tail[:1] == ['--json']:
            tail = tail[1:]
        if (vector[:4] != [helper[0], '-I', '-m', 'contitext.cli'] or len(tail) != 2
                or tail[0] != '--connections-file' or not Path(tail[1]).is_absolute()):
            raise ValueError('installed route helper needs adapter reinstallation')
        routing['route_helper'] = [python, '-I', '-m', 'contitext.cli', '--json', *tail]
        suffix = suffix[:offset+route_match.start(1)] + json.dumps(routing, indent=2) + suffix[offset+route_match.end(1):]
    return text[:start] + block[:block.index(title)] + protocol().lstrip().rstrip() + '\n\n' + suffix + text[end:]


def refresh(*, home, accepted, python, backup, dry_run=False):
    result = {'updated': [], 'current': [], 'skipped': [], 'errors': []}
    for client, relative in PATHS.items():
        path = home / relative
        present = False
        try:
            safe_path(path, home)
            present = True
            before = path.read_bytes()
            after = replacement(before.decode(), accepted, python)
            if after is None:
                result['skipped'].append(client)
                continue
            if after.encode() == before:
                result['current'].append(client)
                continue
            if not dry_run:
                # The caller supplies a newly-created private operation directory.
                saved = backup / (client + '.md')
                fd = os.open(saved, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(before)
                fd, temporary = tempfile.mkstemp(prefix='.contitext-', dir=path.parent)
                try:
                    with os.fdopen(fd, 'wb') as stream:
                        os.fchmod(stream.fileno(), stat.S_IMODE(path.stat().st_mode))
                        stream.write(after.encode())
                        stream.flush()
                        os.fsync(stream.fileno())
                    safe_path(path, home)
                    if path.read_bytes() != before:
                        raise ValueError('instructions changed concurrently; retry')
                    os.replace(temporary, path)
                finally:
                    if os.path.exists(temporary):
                        os.unlink(temporary)
            result['updated'].append(client)
        except FileNotFoundError:
            result['errors' if present else 'skipped'].append(client)
        except (OSError, ValueError, TypeError, AttributeError):
            result['errors'].append(client)
    return result


if __name__ == '__main__':
    # Internal fresh-interpreter entry point. stdin is data, never executable text.
    request = json.load(sys.stdin)
    print(json.dumps(refresh(home=Path.home(), accepted=request['accepted'],
        python=request['python'], backup=Path(request['backup']))))
