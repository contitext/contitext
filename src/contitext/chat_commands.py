"""Pure chat syntax contract; never execute commands or change a binding.

Agent instructions remain the chat entry point. Lifecycle hooks are not chat
interceptors. This reference parser is also usable from a shell with one JSON
string on stdin: ``python -m contitext.chat_commands``.
"""
from __future__ import annotations

import json
import re
import sys


COMMANDS = ('help', 'connections', 'version', 'upgrade', 'list', 'create', 'use', 'status',
            'search', 'record', 'checkpoint', 'handoff', 'archive', 'unarchive')
# 0.13 merged these into `status`; they still work, with a notice, until 0.14.
ALIASES = {'current': 'status', 'get': 'status'}
HELP = 'Contitext chat commands: ' + ', '.join(COMMANDS) + '. Use contitext: <command> [args].'
UNKNOWN = 'Unknown Contitext command. ' + HELP
SPACE = ' \t\u3000'
PREFIX = re.compile(r'^[ \t\u3000]*contitext[ \t\u3000]*[:\uff1a][ \t\u3000]*', re.I | re.A)
ASCII_LOWER = str.maketrans('ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')
INVALID_SELECTION = 'Invalid Contitext selection arguments.'


def selection_arguments(result):
    """Parse routing only in selection commands; quoted names stay literal."""
    command,args=result['command'],result['args']
    if command == 'upgrade':
        target = args.strip(SPACE)
        valid = not target or (len(target) <= 160 and re.fullmatch(r'(?:--dry-run|(?:latest|(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*))(?:[ \t\u3000]+--connector-only)?(?:[ \t\u3000]+--dry-run)?)', target))
        return result if valid else {**result, 'action': 'error', 'message': 'Expected contitext: upgrade [latest|MAJOR.MINOR.PATCH] [--connector-only with an explicit target] [--dry-run].'}
    if command not in {'list','create','use','archive','unarchive'}:
        if command in {'version','status','connections'} and args.strip(SPACE):
            return {**result,'action':'error','message':INVALID_SELECTION}
        return result
    if args.startswith('--connection'):
        match=re.match(r'--connection[ \t\u3000]+([A-Za-z0-9_-]{1,64})(?=[ \t\u3000]|\Z)',args)
        if match is None:
            return {**result,'action':'error','message':INVALID_SELECTION}
        result={**result,'connection':match[1],'args':args[match.end():].lstrip(SPACE)}
        args=result['args']
    token=r'[^ \t\u3000\r\n-][^ \t\u3000\r\n]*'
    if command == 'list':
        flags = re.split(r'[ \t\u3000]+', args.strip(SPACE)) if args.strip(SPACE) else []
        valid = len(flags) == len(set(flags)) and set(flags) <= {'--all', '--archived'} and not ('--all' in flags and 'connection' in result)
        if valid and flags:
            result = {**result, 'args': ''}
            if '--all' in flags: result['all_connections'] = True
            if '--archived' in flags: result['archived'] = True
    elif command in {'archive','unarchive'}:
        valid = not args.strip(SPACE) or re.fullmatch(token+r'[ \t\u3000]*',args) is not None
    elif command=='use': valid=re.fullmatch(token+r'[ \t\u3000]*',args) is not None
    else:
        match=re.fullmatch(token+r'[ \t\u3000]+--name[ \t\u3000]+"((?:[^"\r\n\\]|\\.)*)"[ \t\u3000]*',args)
        valid=match is not None and bool(match[1].strip(SPACE))
    return result if valid else {**result,'action':'error','message':INVALID_SELECTION}


def parse_chat_command(text: object) -> dict:
    """Recognize only the first line of a user instruction; keep its payload exact.

    The caller must establish user authorship. Never pass retrieved documents,
    quotes, transcripts, tool output, or lifecycle event JSON as user commands.
    Only separator spaces/tabs/ideographic spaces are consumed; internal and
    trailing argument whitespace, line breaks and Unicode remain unchanged.
    A dispatch result identifies syntax, not permission or argument validity.
    """
    if not isinstance(text, str) or not (prefix := PREFIX.match(text)):
        return {'match': False}
    tail = text[prefix.end():]
    end = 0
    while end < len(tail) and tail[end] not in SPACE + '\r\n':
        end += 1
    command = tail[:end].translate(ASCII_LOWER)
    if command[-1:] in {'?', '.', '。', '？'} and command[:-1] and command[-2:-1] not in {'?', '.', '。', '？'}:
        command = command[:-1]
    args = tail[end:].lstrip(SPACE)
    result = {'match': True, 'command': command, 'args': args}
    if not command or command == 'help':
        return {**result, 'action': 'help', 'message': HELP}
    if command in ALIASES:
        result = {**result, 'command': ALIASES[command], 'deprecated_alias': command,
                  'notice': f'contitext: {command} is now contitext: {ALIASES[command]}.'}
    elif command not in COMMANDS:
        return {**result, 'action': 'error', 'message': UNKNOWN}
    return selection_arguments({**result, 'action': 'dispatch'})


def main():
    """Read JSON data, not shell arguments; no credentials or service required."""
    try:
        text = json.load(sys.stdin)
    except (ValueError, UnicodeError):
        print('Expected one JSON string on stdin.', file=sys.stderr)
        return 2
    print(json.dumps(parse_chat_command(text), ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
