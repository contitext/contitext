// Pure reference contract for JavaScript/TypeScript consumers, not a chat hook.
// The caller establishes user authorship; never parse history or retrieved data.
export const commands = Object.freeze(['help', 'connections', 'version', 'upgrade', 'list', 'create', 'use',
  'status', 'search', 'record', 'checkpoint', 'handoff', 'archive', 'unarchive']);
// 0.13 merged these into `status`; they still work, with a notice, until 0.14.
export const aliases = Object.freeze({current: 'status', get: 'status'});
export const help = `Contitext chat commands: ${commands.join(', ')}. Use contitext: <command> [args].`;
const prefix = /^[ \t\u3000]*contitext[ \t\u3000]*[:\uff1a][ \t\u3000]*/i;

function selectionArguments(result) {
  const invalid = value => ({...value, action: 'error', message: 'Invalid Contitext selection arguments.'});
  const command = result.command;
  let args = result.args;
  if (command === 'upgrade') {
    const target = args.replace(/^[ \t\u3000]+|[ \t\u3000]+$/g, '');
    const valid = !target || (target.length <= 160 && /^(?:--dry-run|(?:latest|(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*))(?:[ \t\u3000]+--connector-only)?(?:[ \t\u3000]+--dry-run)?)$(?![\s\S])/.test(target));
    return valid ? result : {...result, action: 'error', message: 'Expected contitext: upgrade [latest|MAJOR.MINOR.PATCH] [--connector-only with an explicit target] [--dry-run].'};
  }
  if (!['list', 'create', 'use', 'archive', 'unarchive'].includes(command)) {
    return ['version', 'status', 'connections'].includes(command) && args.replace(/[ \t\u3000]/g, '') ? invalid(result) : result;
  }
  if (args.startsWith('--connection')) {
    const match = /^--connection[ \t\u3000]+([A-Za-z0-9_-]{1,64})(?=[ \t\u3000]|$(?![\s\S]))/.exec(args);
    if (!match) return invalid(result);
    args = args.slice(match[0].length).replace(/^[ \t\u3000]+/, '');
    result = {...result, connection: match[1], args};
  }
  const creation = /^[^ \t\u3000\r\n-][^ \t\u3000\r\n]*[ \t\u3000]+--name[ \t\u3000]+"((?:[^"\r\n\\]|\\.)*)"[ \t\u3000]*$(?![\s\S])/.exec(args);
  let valid;
  if (command === 'list') {
    const trimmed = args.replace(/^[ \t\u3000]+|[ \t\u3000]+$/g, '');
    const flags = trimmed ? trimmed.split(/[ \t\u3000]+/) : [];
    valid = flags.length === new Set(flags).size && flags.every(f => ['--all','--archived'].includes(f)) && !(flags.includes('--all') && result.connection);
    if (valid && flags.length) {
      result = {...result, args: ''};
      if (flags.includes('--all')) result.all_connections = true;
      if (flags.includes('--archived')) result.archived = true;
    }
  } else if (['use', 'archive', 'unarchive'].includes(command)) {
    valid = (command !== 'use' && !args.replace(/[ \t\u3000]/g, '')) || /^[^ \t\u3000\r\n-][^ \t\u3000\r\n]*[ \t\u3000]*$(?![\s\S])/.test(args);
  } else valid = creation && Boolean(creation[1].replace(/^[ \t\u3000]+|[ \t\u3000]+$/g, ''));
  return valid ? result : invalid(result);
}

export function parseChatCommand(text) {
  if (typeof text !== 'string') return {match: false};
  const match = prefix.exec(text);
  if (!match) return {match: false};
  const tail = text.slice(match[0].length);
  const boundary = tail.search(/[ \t\u3000\r\n]/);
  const end = boundary < 0 ? tail.length : boundary;
  let command = tail.slice(0, end).replace(/[A-Z]/g, c => c.toLowerCase());
  if (/[?.。？]$/.test(command) && command.length > 1 && !/[?.。？]/.test(command.slice(-2,-1))) command = command.slice(0,-1);
  const args = tail.slice(end).replace(/^[ \t\u3000]+/, '');
  let result = {match: true, command, args};
  if (!command || command === 'help') return {...result, action: 'help', message: help};
  if (Object.hasOwn(aliases, command)) {
    result = {...result, command: aliases[command], deprecated_alias: command,
      notice: `contitext: ${command} is now contitext: ${aliases[command]}.`};
  } else if (!commands.includes(command)) return {...result, action: 'error', message: `Unknown Contitext command. ${help}`};
  return selectionArguments({...result, action: 'dispatch'});
}
