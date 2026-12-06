"""Read version information without credentials, or probe one explicit MCP profile."""
import asyncio
import json
import sys
from pathlib import Path

from contitext.versioning import RUNTIME_KEY, CONNECTOR_KEY, public_version, upgrade_guidance, CompatibilityError


def arguments(commands):
    parser = commands.add_parser('version', help='Show this process build, protocols, and manual upgrade instructions.')
    parser.add_argument('--json', action='store_true', help='Emit only a JSON document.')
    remote = parser.add_mutually_exclusive_group()
    remote.add_argument('--connection', help='Probe this enrolled connection; never select or change a route.')
    remote.add_argument('--profile', type=Path, help='Probe this explicit MCP launch profile without binding a project.')
    parser.add_argument('--timeout', type=float, default=5)
    update = commands.add_parser('update-check', help='Check public stable releases using the shared 24-hour cache; never install.')
    update.add_argument('--json', action='store_true', help='Emit only a JSON document.')


async def probe(args):
    from contitext.resolution import load_connection, ResolutionError
    from contitext.session_client import connect
    if not .1 <= args.timeout <= 30:
        raise ResolutionError('timeout must be between 0.1 and 30 seconds')
    if args.profile:
        profile = load_connection(args.profile)
    else:
        from contitext.connections import entry_for
        _, _, profile = entry_for(args.connections_file, args.connection)
    async with asyncio.timeout(args.timeout):
        async with connect(profile, startup_timeout=args.timeout) as client:
            while True:
                catalog = await client.list_tools()
                metadata = catalog.meta or {}
                if CONNECTOR_KEY not in metadata or metadata.get('io.contitext/connection_state') not in {'connection_starting','connection_unavailable'}:
                    break
                await asyncio.sleep(.05)
            state = metadata.get('io.contitext/connection_state', 'connected')
            return {'core': metadata.get(RUNTIME_KEY), 'connector': metadata.get(CONNECTOR_KEY),
                'status': state if state != 'connected' else 'reported' if RUNTIME_KEY in metadata else 'version_not_reported',
                'core_version_status': metadata.get('io.contitext/core_version_status', 'connected'),
                'error': metadata.get('io.contitext/connection_error'),
                'note': 'This probe opens a new connection. It cannot report the version loaded by another already-open host session.'}


def run(args):
    from contitext import updates
    if args.command == 'update-check':
        value = updates.check()
        if args.json:
            print(json.dumps(value, sort_keys=True))
        elif value.get('error'):
            print(value['error'], file=sys.stderr)
        elif value['status'] == 'update_available':
            # Explicit checks also share the daily notice budget.
            message = updates.notice()
            print(message or 'Update information is cached; the daily notice has already been shown. Use --json for details.')
        else:
            print('Contitext update check: ' + value['status'].replace('_', ' ') + '.')
        return
    value = local_report()
    if args.connection or args.profile:
        try:
            value['remote'] = asyncio.run(probe(args))
        except Exception as error:
            from contitext.connector import failures
            from contitext.resolution import ResolutionError
            incompatible = next((e for e in failures(error) if isinstance(e, CompatibilityError)), None)
            if incompatible:
                raise incompatible from None
            if isinstance(error, ResolutionError):
                raise
            # Transport errors can include private command arguments or token-bearing URLs.
            raise ResolutionError('version probe unavailable; check the connection with doctor') from None
    if args.json:
        print(json.dumps(value, sort_keys=True))
        return
    local = value['local']
    print(f"Contitext {local['version']} (commit {local['commit'] or 'unknown'}, built {local['built_at'] or 'unknown'})")
    if local['dirty']:
        print('Build source contains uncommitted changes.')
    print('Protocols: connection v1; management v1; MCP ' + ', '.join(local['protocols']['mcp']))
    guide = value['installation']
    print('Installation: ' + guide['install_method'])
    print('Upgrade: ' + (guide['local_upgrade_command'] or guide['command'] or guide['documentation']))
    print(guide['instructions'])
    print(value['update'].get('error') or 'Update check: ' + value['update']['status'].replace('_', ' ') + '.')
    if 'remote' in value:
        print('Connection: ' + value['remote']['status'])
        for component in ('connector', 'core'):
            build = value['remote'][component]
            print(component.capitalize() + ': ' + (str(build.get('version', 'unknown')) if isinstance(build, dict) else 'not reported'))
        print(value['remote']['note'])
        if value['remote']['error']:
            print(value['remote']['error']['message'])
    updates.interactive_notice()


def local_report():
    """The same local data for version, doctor and the installed chat version helper."""
    from contitext import updates
    return {'local': public_version(), 'installation': upgrade_guidance(), 'update': updates.cached()}
