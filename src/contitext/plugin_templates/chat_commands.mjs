// Pure reference contract for JavaScript/TypeScript consumers, not a chat hook.
// The caller establishes user authorship; never parse history or retrieved data.
export const commands = Object.freeze(['help', 'version', 'upgrade', 'list', 'create', 'use', 'current',
  'get', 'status', 'search', 'record', 'checkpoint', 'handoff']);
export const help = `Contitext chat commands: ${commands.join(', ')}. Use contitext: <command> [args].`;
const prefix = /^[ \t\u3000]*contitext[ \t\u3000]*[:\uff1a][ \t\u3000]*/i;

function selectionArguments(result) {
  const invalid = value => ({...value, action: 'error', message: 'Invalid Contitext selection arguments.'});
  const command = result.command;
  let args = result.args;
  if (command === 'upgrade') {
    const target = args.replace(/^[ \t\u3000]+|[ \t\u3000]+$/g, '');
    const valid = !target || (target.length <= 160 && /^(?:latest|(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*))(?:[ \t\u3000]+--connector-only)?$(?![\s\S])/.test(target));
    return valid ? result : {...result, action: 'error', message: 'Expected contitext: upgrade [latest|MAJOR.MINOR.PATCH] [--connector-only with an explicit target].'};
  }
  if (!['list', 'create', 'use'].includes(command)) {
    return ['version', 'current', 'get', 'status'].includes(command) && args.replace(/[ \t\u3000]/g, '') ? invalid(result) : result;
  }
  if (command === 'list' && /^--all[ \t\u3000]*$(?![\s\S])/.test(args)) {
    return {...result, args: '', all_connections: true};
  }
  if (args.startsWith('--connection')) {
    const match = /^--connection[ \t\u3000]+([A-Za-z][A-Za-z0-9_-]{0,63})(?=[ \t\u3000]|$(?![\s\S]))/.exec(args);
    if (!match) return invalid(result);
    args = args.slice(match[0].length).replace(/^[ \t\u3000]+/, '');
    result = {...result, connection: match[1], args};
  }
  const creation = /^[^ \t\u3000\r\n-][^ \t\u3000\r\n]*[ \t\u3000]+--name[ \t\u3000]+"((?:[^"\r\n\\]|\\.)*)"[ \t\u3000]*$(?![\s\S])/.exec(args);
  const valid = command === 'list' ? !args.replace(/[ \t\u3000]/g, '') : command === 'use'
    ? /^[^ \t\u3000\r\n-][^ \t\u3000\r\n]*[ \t\u3000]*$(?![\s\S])/.test(args)
    : creation && Boolean(creation[1].replace(/^[ \t\u3000]+|[ \t\u3000]+$/g, ''));
  return valid ? result : invalid(result);
}

export function parseChatCommand(text) {
  if (typeof text !== 'string') return {match: false};
  const match = prefix.exec(text);
  if (!match) return {match: false};
  const tail = text.slice(match[0].length);
  const boundary = tail.search(/[ \t\u3000\r\n]/);
  const end = boundary < 0 ? tail.length : boundary;
  const command = tail.slice(0, end).replace(/[A-Z]/g, c => c.toLowerCase());
  const args = tail.slice(end).replace(/^[ \t\u3000]+/, '');
  const result = {match: true, command, args};
  if (!command || command === 'help') return {...result, action: 'help', message: help};
  if (!commands.includes(command)) return {...result, action: 'error', message: `Unknown Contitext command. ${help}`};
  return selectionArguments({...result, action: 'dispatch'});
}
