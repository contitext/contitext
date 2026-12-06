"""Install or refresh agent adapters from the installed package."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile

from contitext.install_agent_adapters import TARGETS, main as install


def arguments(commands):
    group = commands.add_parser('agents', help='Install or refresh MCP connections and instructions in agent applications.')
    actions = group.add_subparsers(dest='agents_action', required=True)
    parser = actions.add_parser('install', help='Install or refresh selected agents; preserve routes and unrelated settings.')
    parser.add_argument('--target', choices=TARGETS, action='append', required=True)
    parser.add_argument('--config', type=Path, help='Advanced: explicit legacy client-config JSON instead of named connections.')
    parser.add_argument('--home', type=Path, default=Path.home(), help='Agent configuration home.')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--replace-server', action='append', default=[], help='Explicitly replace a named legacy entry.')
    parser.add_argument('--yaml-python', help='Hermes interpreter with PyYAML.')
    parser.add_argument('--opencode-major', choices=[1, 2], type=int, default=2)


def run(args):
    from contitext.connections import client_config
    from contitext.runtime_paths import integration_python
    with tempfile.TemporaryDirectory(prefix='contitext-adapters-') as directory:
        config = args.config
        if config is None:
            document = client_config(args.connections_file)
            if not document['mcpServers']:
                raise ValueError('No agent connections. Start with contitext connection add --help.')
            config = Path(directory) / 'client.json'
            config.write_text(json.dumps(document))
            config.chmod(0o600)
        argv = ['--config', str(config), '--home', str(args.home),
                '--connections-file', str(args.connections_file.absolute()),
                '--version-python', integration_python(), '--opencode-major', str(args.opencode_major)]
        for target in args.target:
            argv.extend(['--target', target])
        for name in args.replace_server:
            argv.extend(['--replace-server', name])
        if args.yaml_python:
            argv.extend(['--yaml-python', args.yaml_python])
        if args.dry_run:
            argv.append('--dry-run')
        output = io.StringIO()
        with redirect_stdout(output):
            install(argv, raise_errors=True)
        result = json.loads(output.getvalue())
    result['next_steps'] = [
        'Reload MCP in each selected agent, or restart that agent session using its supported method.',
        'Existing conversation routes are preserved. Do not select a project again just to reload.',
        'Installation does not prove a running connector has reloaded; check its version after reload.',
    ]
    return result
